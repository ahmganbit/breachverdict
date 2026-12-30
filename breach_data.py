"""Official HHS OCR breach report data.

The scanner reads a local, cleaned snapshot so scans are fast and do not depend
on the HHS portal being reachable. Run ``python breach_data.py --refresh`` to
download a fresh copy from the official OCR Breach Portal.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_FILE = BASE_DIR / "data" / "hhs_breach_reports.csv"
DEFAULT_METADATA_FILE = BASE_DIR / "data" / "metadata.json"

FRONT_URL = "https://ocrportal.hhs.gov/ocr/breach/breach_frontpage.jsf"
REPORT_URL = "https://ocrportal.hhs.gov/ocr/breach/breach_report_hip.jsf"
SOURCE_URL = REPORT_URL
USER_AGENT = (
    "HIPAA-Vendor-Risk-Scanner/1.0 "
    "(public HHS OCR data refresh; https://github.com/ahmganbit/hipaa-guard-ai)"
)
logger = logging.getLogger(__name__)

CSV_FIELDS = [
    "covered_entity",
    "state",
    "covered_entity_type",
    "individuals_affected",
    "breach_submission_date",
    "breach_type",
    "location",
    "business_associate_present",
    "web_description",
    "status",
]

REQUIRED_RAW_COLUMNS = {
    "state",
    "covered entity type",
    "individuals affected",
    "breach submission date",
    "type of breach",
    "location of breached information",
    "web description",
}


class BreachDataError(RuntimeError):
    """Raised when the local snapshot or a live refresh is unusable."""


def normalize_name(name: str) -> str:
    """Normalize an entity name for forgiving but meaningful matching."""
    if not name:
        return ""
    name = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode("ascii")
    name = name.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", name)


def _clean_header(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip()).lower()


def _extract_jsf_field(onclick: str) -> str:
    match = re.search(r"\{\s*'([^']+)'\s*:\s*'[^']+'\s*\}", onclick or "")
    if not match:
        raise BreachDataError("Could not identify the report page control to follow.")
    return match.group(1)


def _parse_date(value: str) -> str:
    value = (value or "").strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _parse_affected(value: str) -> int:
    digits = re.sub(r"[^\d]", "", value or "")
    return int(digits) if digits else 0


def parse_export(content: bytes, status: str) -> list[dict]:
    """Turn one raw HHS portal CSV export into clean records."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BreachDataError("HHS export was not valid UTF-8 CSV.") from exc
    if not text.strip():
        raise BreachDataError("HHS returned an empty CSV export.")

    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        raise BreachDataError("HHS CSV export contained no breach records.")

    raw_header = rows[0]
    header = [_clean_header(cell) for cell in raw_header]
    if not REQUIRED_RAW_COLUMNS.issubset(header):
        raise BreachDataError(
            "HHS export columns changed; refusing to import an unrecognized file. "
            "Expected the official Breach Report CSV export."
        )

    def column(name: str, fallback: int) -> int:
        try:
            return header.index(name)
        except ValueError:
            return fallback

    name_index = column("name of covered entity", 0)
    ba_index = column("business associate present", 7)
    indexes = {
        "state": column("state", 1),
        "covered_entity_type": column("covered entity type", 2),
        "individuals_affected": column("individuals affected", 3),
        "breach_submission_date": column("breach submission date", 4),
        "breach_type": column("type of breach", 5),
        "location": column("location of breached information", 6),
        "web_description": column("web description", 8),
    }
    highest_index = max(name_index, ba_index, *indexes.values())

    records = []
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) <= highest_index:
            raise BreachDataError("HHS export contained an incomplete row.")
        entity = row[name_index].strip()
        if not entity:
            continue
        records.append(
            {
                "covered_entity": entity,
                "state": row[indexes["state"]].strip(),
                "covered_entity_type": row[indexes["covered_entity_type"]].strip(),
                "individuals_affected": _parse_affected(row[indexes["individuals_affected"]]),
                "breach_submission_date": _parse_date(row[indexes["breach_submission_date"]]),
                "breach_type": row[indexes["breach_type"]].strip(),
                "location": row[indexes["location"]].strip(),
                "business_associate_present": row[ba_index].strip(),
                "web_description": row[indexes["web_description"]].strip(),
                "status": status,
            }
        )
    if not records:
        raise BreachDataError(f"HHS export for '{status}' contained no usable records.")
    return records


class HHSBreachData:
    """Read the local HHS OCR snapshot and optionally refresh it from HHS."""

    def __init__(self, data_file=None, metadata_file=None, session=None):
        self.data_file = Path(
            data_file or os.environ.get("HHS_DATA_FILE") or DEFAULT_DATA_FILE
        )
        self.metadata_file = Path(
            metadata_file or os.environ.get("HHS_METADATA_FILE") or DEFAULT_METADATA_FILE
        )
        self._session = session
        self._reports: list[dict] | None = None
        self._mtime_ns: int | None = None
        self._metadata: dict | None = None
        self._lock = threading.RLock()
        self._refresh_start_lock = threading.Lock()
        self._refresh_state_lock = threading.Lock()
        self._refresh_state = {
            "in_progress": False,
            "last_attempt_at": None,
            "last_success_at": None,
            "last_error": None,
        }

    @staticmethod
    def normalize(name: str) -> str:
        return normalize_name(name)

    def _load_snapshot(self) -> list[dict]:
        if not self.data_file.exists():
            raise BreachDataError(
                f"Breach data snapshot not found at {self.data_file}. "
                "Run: python breach_data.py --refresh"
            )
        try:
            with self.data_file.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle)
                missing = set(CSV_FIELDS) - set(reader.fieldnames or [])
                if missing:
                    raise BreachDataError(
                        f"Snapshot is missing columns: {', '.join(sorted(missing))}. "
                        "Run: python breach_data.py --refresh"
                    )
                reports = []
                for row in reader:
                    entity = (row.get("covered_entity") or "").strip()
                    if not entity:
                        continue
                    reports.append(
                        {
                            **row,
                            "individuals_affected": _parse_affected(
                                row.get("individuals_affected", "")
                            ),
                            "_normalized": normalize_name(entity),
                        }
                    )
        except OSError as exc:
            raise BreachDataError(f"Could not read breach data snapshot: {exc}") from exc
        if not reports:
            raise BreachDataError(
                "Breach data snapshot contains no records. "
                "Run: python breach_data.py --refresh"
            )
        return reports

    def _ensure_loaded(self) -> list[dict]:
        with self._lock:
            try:
                mtime_ns = self.data_file.stat().st_mtime_ns
            except OSError as exc:
                raise BreachDataError(
                    f"Breach data snapshot not found at {self.data_file}. "
                    "Run: python breach_data.py --refresh"
                ) from exc
            if self._reports is None or self._mtime_ns != mtime_ns:
                self._reports = self._load_snapshot()
                self._mtime_ns = mtime_ns
                self._metadata = None
            return self._reports

    def get_metadata(self) -> dict:
        with self._lock:
            reports = self._ensure_loaded()
            if self._metadata is None:
                metadata = {}
                if self.metadata_file.exists():
                    try:
                        metadata = json.loads(self.metadata_file.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        metadata = {}
                statuses = [report.get("status", "") for report in reports]
                dates = [
                    report.get("breach_submission_date", "")
                    for report in reports
                    if report.get("breach_submission_date")
                ]
                metadata.setdefault("reports_total", len(reports))
                metadata.setdefault("under_investigation", statuses.count("Under Investigation"))
                metadata.setdefault("archived", statuses.count("Archived"))
                metadata.setdefault("latest_report_date", max(dates) if dates else None)
                metadata.setdefault("source_url", SOURCE_URL)
                metadata.setdefault(
                    "source",
                    "U.S. Department of Health and Human Services, Office for Civil Rights",
                )
                metadata.setdefault("retrieved_at", None)
                self._metadata = metadata
            return dict(self._metadata)

    def get_breach_data(self, vendor_name: str) -> dict:
        key = normalize_name(vendor_name)
        if len(key) < 2:
            return self._empty()

        reports = self._ensure_loaded()
        metadata = self.get_metadata()
        matches = [report for report in reports if key in report["_normalized"]]
        if not matches:
            return {
                **self._empty(),
                "data_as_of": metadata.get("retrieved_at"),
                "source_url": SOURCE_URL,
            }

        matches.sort(
            key=lambda report: (
                report.get("breach_submission_date") or "",
                report.get("covered_entity") or "",
            ),
            reverse=True,
        )
        total_affected = sum(int(report["individuals_affected"]) for report in matches)
        breach_types = sorted(
            {report.get("breach_type") or "Unknown" for report in matches}
        )
        return {
            "vendor_found": True,
            "breach_count": len(matches),
            "latest_breach": matches[0].get("breach_submission_date") or None,
            "individuals_affected": total_affected,
            "breach_types": breach_types,
            "risk_score": min(100, len(matches) * 20 + total_affected // 10000),
            "breaches": [
                {
                    "date": report.get("breach_submission_date"),
                    "entity": report.get("covered_entity"),
                    "affected": int(report["individuals_affected"]),
                    "type": report.get("breach_type"),
                    "location": report.get("location"),
                    "entity_type": report.get("covered_entity_type"),
                    "status": report.get("status"),
                }
                for report in matches[:10]
            ],
            "data_as_of": metadata.get("retrieved_at"),
            "latest_report_date": metadata.get("latest_report_date"),
            "source_url": SOURCE_URL,
        }

    @staticmethod
    def _empty() -> dict:
        return {
            "vendor_found": False,
            "breach_count": 0,
            "latest_breach": None,
            "individuals_affected": 0,
            "breach_types": [],
            "risk_score": 0,
            "breaches": [],
        }

    @staticmethod
    def _parse_retrieved_at(metadata: dict) -> datetime | None:
        raw = metadata.get("retrieved_at")
        if not raw:
            return None
        try:
            value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def is_stale(self, max_age_days: int, now: datetime | None = None) -> bool:
        if max_age_days <= 0:
            return False
        retrieved_at = self._parse_retrieved_at(self.get_metadata())
        if retrieved_at is None:
            return True
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc) - retrieved_at >= timedelta(days=max_age_days)

    def get_refresh_state(self) -> dict:
        with self._refresh_state_lock:
            return dict(self._refresh_state)

    def _update_refresh_state(self, **updates) -> None:
        with self._refresh_state_lock:
            self._refresh_state.update(updates)

    def _background_refresh(self) -> None:
        try:
            self.refresh()
        except Exception as exc:
            logger.exception(
                "Automatic HHS snapshot refresh failed; continuing with the existing snapshot."
            )
            self._update_refresh_state(in_progress=False, last_error=str(exc))
        else:
            self._update_refresh_state(
                in_progress=False,
                last_error=None,
                last_success_at=datetime.now(timezone.utc)
                .replace(microsecond=0)
                .isoformat(),
            )
        finally:
            self._refresh_start_lock.release()

    def refresh_in_background(
        self,
        max_age_days: int,
        *,
        retry_after_minutes: int = 60,
        now: datetime | None = None,
    ) -> bool:
        """Start one background refresh if the snapshot is stale and due.

        Returns True only when a new refresh worker was started. Scans keep
        serving the existing snapshot while the download runs, and a failed
        refresh never replaces the last good data.
        """
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        if not self.is_stale(max_age_days, now=now):
            return False
        if not self._refresh_start_lock.acquire(blocking=False):
            return False

        started = False
        try:
            # Another worker may have completed a refresh just before this
            # request acquired the lock.
            if not self.is_stale(max_age_days, now=now):
                return False
            state = self.get_refresh_state()
            last_attempt = state.get("last_attempt_at")
            if last_attempt:
                try:
                    last_attempt_at = datetime.fromisoformat(last_attempt)
                except (TypeError, ValueError):
                    last_attempt_at = None
                if (
                    last_attempt_at is not None
                    and retry_after_minutes > 0
                    and now - last_attempt_at < timedelta(minutes=retry_after_minutes)
                ):
                    return False
            self._update_refresh_state(
                in_progress=True,
                last_attempt_at=now.astimezone(timezone.utc)
                .replace(microsecond=0)
                .isoformat(),
            )
            worker = threading.Thread(
                target=self._background_refresh,
                name="hhs-snapshot-refresh",
                daemon=True,
            )
            worker.start()
            started = True
            return True
        except Exception as exc:
            logger.exception("Could not start the automatic HHS snapshot refresh.")
            self._update_refresh_state(in_progress=False, last_error=str(exc))
            return False
        finally:
            if not started:
                self._refresh_start_lock.release()

    def refresh(self) -> dict:
        """Download both official CSV exports and atomically replace the snapshot."""
        session = self._session or requests.Session()
        own_session = self._session is None
        session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        try:
            front = session.get(FRONT_URL, timeout=(10, 30))
            front.raise_for_status()
            front_soup = BeautifulSoup(front.text, "html.parser")
            form = front_soup.find("form", {"id": "ocrForm"})
            if form is None:
                raise BreachDataError("HHS portal front page layout changed (form missing).")
            view_state = form.find("input", {"name": "javax.faces.ViewState"})
            report_link = next(
                (
                    link
                    for link in front_soup.find_all("a")
                    if "View HIPAA Breach Reports" in link.get_text(" ", strip=True)
                ),
                None,
            )
            if view_state is None or report_link is None:
                raise BreachDataError("HHS portal front page layout changed.")
            report_field = _extract_jsf_field(report_link.get("onclick", ""))

            report = session.post(
                FRONT_URL,
                data={
                    "ocrForm": "ocrForm",
                    report_field: report_field,
                    "javax.faces.ViewState": view_state.get("value", ""),
                },
                timeout=(10, 45),
            )
            report.raise_for_status()
            report_soup = BeautifulSoup(report.text, "html.parser")
            report_form = report_soup.find("form", {"id": "ocrForm"}) or report_soup
            report_view_state = report_form.find(
                "input", {"name": "javax.faces.ViewState"}
            )
            active_tab = report_form.find(
                "input", {"type": "hidden", "name": re.compile(r"_activeIndex$")}
            )
            csv_image = next(
                (
                    image
                    for image in report_soup.find_all("img")
                    if "/csv" in (image.get("src") or "").lower()
                ),
                None,
            )
            if (
                report_view_state is None
                or active_tab is None
                or csv_image is None
                or csv_image.find_parent("a") is None
            ):
                raise BreachDataError(
                    "HHS portal report page layout changed; CSV export is unavailable."
                )

            tab_id = active_tab.get("name", "").rsplit("_activeIndex", 1)[0]
            csv_field = _extract_jsf_field(
                csv_image.find_parent("a").get("onclick", "")
            )
            view_state_value = report_view_state.get("value", "")

            def export(tab_index: int, status: str) -> list[dict]:
                response = session.post(
                    REPORT_URL,
                    files={
                        "ocrForm": (None, "ocrForm"),
                        csv_field: (None, csv_field),
                        f"{tab_id}_activeIndex": (None, str(tab_index)),
                        "javax.faces.ViewState": (None, view_state_value),
                    },
                    timeout=(10, 120),
                )
                response.raise_for_status()
                return parse_export(response.content, status)

            open_reports = export(0, "Under Investigation")
            switch = session.post(
                REPORT_URL,
                data={
                    "javax.faces.partial.ajax": "true",
                    "javax.faces.source": tab_id,
                    "javax.faces.partial.execute": tab_id,
                    "javax.faces.partial.render": "ocrForm:breachReports ocrForm:results",
                    "javax.faces.behavior.event": "tabChange",
                    "javax.faces.partial.event": "tabChange",
                    f"{tab_id}_newTab": f"{tab_id}:archiveTab",
                    f"{tab_id}_tabindex": "1",
                    "ocrForm": "ocrForm",
                    f"{tab_id}_activeIndex": "1",
                    "javax.faces.ViewState": view_state_value,
                },
                headers={"Faces-Request": "partial/ajax"},
                timeout=(10, 60),
            )
            switch.raise_for_status()
            if "archiveTab" not in switch.text and "partial-response" not in switch.text:
                raise BreachDataError("HHS portal archive tab could not be opened.")
            archived_reports = export(1, "Archived")
        except requests.RequestException as exc:
            raise BreachDataError(f"Could not download data from HHS: {exc}") from exc
        finally:
            if own_session:
                session.close()

        all_reports = open_reports + archived_reports
        all_reports.sort(
            key=lambda report: (
                report.get("breach_submission_date") or "",
                report.get("covered_entity") or "",
            ),
            reverse=True,
        )
        retrieved_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        dates = [
            report["breach_submission_date"]
            for report in all_reports
            if report["breach_submission_date"]
        ]

        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        self.metadata_file.parent.mkdir(parents=True, exist_ok=True)
        temp_csv = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="",
            dir=self.data_file.parent,
            prefix=".hhs-snapshot-",
            suffix=".csv",
            delete=False,
        )
        try:
            with temp_csv:
                writer = csv.DictWriter(
                    temp_csv, fieldnames=CSV_FIELDS, extrasaction="ignore"
                )
                writer.writeheader()
                writer.writerows(all_reports)
            temp_csv_bytes = Path(temp_csv.name).read_bytes()
            digest = hashlib.sha256(temp_csv_bytes).hexdigest()
            metadata = {
                "schema_version": 1,
                "source": "U.S. Department of Health and Human Services, Office for Civil Rights",
                "source_name": "HHS OCR Breach Portal",
                "source_url": SOURCE_URL,
                "retrieved_at": retrieved_at,
                "reports_total": len(all_reports),
                "under_investigation": len(open_reports),
                "archived": len(archived_reports),
                "latest_report_date": max(dates) if dates else None,
                "sha256": digest,
                "coverage": (
                    "Public breach reports affecting 500 or more individuals, "
                    "published by HHS OCR. Includes both Under Investigation and Archive tabs."
                ),
            }
            temp_meta = tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self.metadata_file.parent,
                prefix=".hhs-metadata-",
                suffix=".json",
                delete=False,
            )
            try:
                with temp_meta:
                    json.dump(metadata, temp_meta, indent=2, sort_keys=True)
                    temp_meta.write("\n")
                os.replace(temp_csv.name, self.data_file)
                os.replace(temp_meta.name, self.metadata_file)
            except Exception:
                Path(temp_meta.name).unlink(missing_ok=True)
                raise
        except Exception:
            Path(temp_csv.name).unlink(missing_ok=True)
            raise

        with self._lock:
            self._reports = None
            self._mtime_ns = None
            self._metadata = None
        self._ensure_loaded()
        return self.get_metadata()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage the HHS OCR breach snapshot")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="download the latest Under Investigation and Archive exports from HHS OCR",
    )
    args = parser.parse_args()
    source = HHSBreachData()
    if args.refresh:
        metadata = source.refresh()
        print(
            "Refreshed HHS snapshot: {reports_total} reports "
            "({under_investigation} open, {archived} archived); latest report {latest_report_date}; "
            "retrieved {retrieved_at}".format(**metadata)
        )
    else:
        metadata = source.get_metadata()
        print(json.dumps(metadata, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
