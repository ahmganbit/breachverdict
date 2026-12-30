import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_LICENSE_FILE = BASE_DIR / "active_licenses.json"
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LicenseStoreError(RuntimeError):
    """Raised when the local license file is unreadable or invalid."""


class LicenseStore:
    """Small JSON-file license store for a single-process deployment.

    Writes are atomic. The file is intentionally simple for local use and an
    early-stage deployment; use a managed database before scaling to multiple
    processes or relying on this as durable subscription state.
    """

    backend = "json"

    def __init__(self, filepath=None):
        self.file = Path(
            filepath or os.environ.get("LICENSE_FILE") or DEFAULT_LICENSE_FILE
        )
        self._lock = threading.RLock()
        self._mtime_ns = None
        self.licenses = self._load()
        try:
            self._mtime_ns = self.file.stat().st_mtime_ns
        except OSError:
            self._mtime_ns = None

    @staticmethod
    def _normalize_email(email) -> str:
        return (email or "").strip().lower()

    def _load(self) -> dict:
        try:
            with self.file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise LicenseStoreError(
                f"License store at {self.file} could not be read: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise LicenseStoreError(
                f"License store at {self.file} must contain a JSON object."
            )
        return data

    def _save(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=self.file.parent,
            prefix=".licenses-",
            suffix=".json",
            delete=False,
        )
        try:
            with temp:
                json.dump(self.licenses, temp, indent=2, sort_keys=True)
                temp.write("\n")
            os.replace(temp.name, self.file)
            self._mtime_ns = self.file.stat().st_mtime_ns
        except Exception:
            Path(temp.name).unlink(missing_ok=True)
            raise

    def _refresh_from_disk(self) -> None:
        """Pick up changes made by a separate local CLI process or webhook worker."""
        try:
            mtime_ns = self.file.stat().st_mtime_ns
        except FileNotFoundError:
            if self._mtime_ns is not None:
                self.licenses = {}
                self._mtime_ns = None
            return
        if mtime_ns != self._mtime_ns:
            self.licenses = self._load()
            self._mtime_ns = mtime_ns

    def activate(self, email, license_key, product_key=None) -> bool:
        email = self._normalize_email(email)
        license_key = (license_key or "").strip()
        if not EMAIL_PATTERN.match(email) or not license_key:
            return False
        with self._lock:
            self._refresh_from_disk()
            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            existing = self.licenses.get(email, {})
            self.licenses[email] = {
                "license_key": license_key,
                "product_key": (product_key or "").strip() or None,
                "status": "active",
                "activated_at": existing.get("activated_at") or now,
                "updated_at": now,
                "cancelled_at": None,
            }
            self._save()
        return True

    def deactivate(self, email) -> bool:
        email = self._normalize_email(email)
        with self._lock:
            self._refresh_from_disk()
            license_record = self.licenses.get(email)
            if not license_record:
                return False
            license_record["status"] = "cancelled"
            license_record["cancelled_at"] = (
                datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            )
            license_record["updated_at"] = license_record["cancelled_at"]
            self._save()
        return True

    def is_active(self, email) -> bool:
        email = self._normalize_email(email)
        with self._lock:
            self._refresh_from_disk()
            license_record = self.licenses.get(email)
            return bool(license_record and license_record.get("status") == "active")

    def get_license(self, email) -> dict:
        email = self._normalize_email(email)
        with self._lock:
            self._refresh_from_disk()
            return dict(self.licenses.get(email, {}))

    def health(self) -> None:
        """Raise LicenseStoreError if the backing file cannot be read."""
        with self._lock:
            self._refresh_from_disk()


def create_license_store(database_url=None, filepath=None):
    """Use PostgreSQL when DATABASE_URL is set; otherwise use the local JSON file."""
    database_url = (database_url or "").strip()
    if database_url:
        from postgres_license_store import PostgresLicenseStore

        return PostgresLicenseStore(database_url)
    return LicenseStore(filepath)
