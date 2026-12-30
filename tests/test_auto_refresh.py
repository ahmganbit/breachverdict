import csv
import json
import logging
import threading
import time
import unittest
from datetime import datetime, timezone

from breach_data import HHSBreachData

from tests.support import TempDirMixin


class AutoRefreshTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self._refresh_logger = logging.getLogger("breach_data")
        self._previous_level = self._refresh_logger.level
        self._refresh_logger.setLevel(logging.CRITICAL)
        self.addCleanup(self._refresh_logger.setLevel, self._previous_level)
        self.temp = self.make_temp_dir()
        self.data_file = self.temp / "reports.csv"
        self.metadata_file = self.temp / "metadata.json"
        with self.data_file.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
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
            )
            writer.writerow(
                [
                    "Example Vendor",
                    "CA",
                    "Healthcare Provider",
                    "100",
                    "2020-01-01",
                    "Theft",
                    "Email",
                    "No",
                    "",
                    "Archived",
                ]
            )
        self.metadata_file.write_text(
            json.dumps(
                {
                    "reports_total": 1,
                    "under_investigation": 0,
                    "archived": 1,
                    "latest_report_date": "2020-01-01",
                    "retrieved_at": "2020-01-01T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
        self.data = HHSBreachData(
            data_file=self.data_file, metadata_file=self.metadata_file
        )

    @staticmethod
    def wait_until_idle(data, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not data.get_refresh_state()["in_progress"]:
                return
            time.sleep(0.01)
        raise AssertionError("Automatic refresh did not finish in time.")

    def test_staleness_uses_retrieved_timestamp(self):
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        self.assertTrue(self.data.is_stale(30, now=now))
        self.assertFalse(self.data.is_stale(0, now=now))
        self.data._metadata = {"retrieved_at": "2026-01-20T00:00:00+00:00"}
        self.assertFalse(self.data.is_stale(30, now=now))
        self.data._metadata = {"retrieved_at": "2025-12-01T00:00:00+00:00"}
        self.assertTrue(self.data.is_stale(30, now=now))

    def test_successful_background_refresh_is_not_started_again(self):
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        called = threading.Event()

        def fake_refresh():
            called.set()
            metadata = json.loads(self.metadata_file.read_text(encoding="utf-8"))
            metadata["retrieved_at"] = now.isoformat()
            self.metadata_file.write_text(json.dumps(metadata), encoding="utf-8")
            self.data._metadata = None

        self.data.refresh = fake_refresh
        self.assertTrue(self.data.refresh_in_background(30, now=now))
        self.assertTrue(called.wait(2))
        self.wait_until_idle(self.data)
        state = self.data.get_refresh_state()
        self.assertIsNone(state["last_error"])
        self.assertIsNotNone(state["last_attempt_at"])
        self.assertIsNotNone(state["last_success_at"])
        self.assertFalse(self.data.refresh_in_background(30, now=now))

    def test_failed_refresh_keeps_data_and_backs_off(self):
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        attempts = []

        def failing_refresh():
            attempts.append(1)
            raise RuntimeError("HHS is temporarily unavailable")

        self.data.refresh = failing_refresh
        self.assertTrue(self.data.refresh_in_background(30, now=now))
        self.wait_until_idle(self.data)
        self.assertEqual(len(attempts), 1)
        self.assertIn("temporarily unavailable", self.data.get_refresh_state()["last_error"])
        self.assertFalse(
            self.data.refresh_in_background(
                30, now=now.replace(minute=5), retry_after_minutes=60
            )
        )
        self.assertEqual(len(attempts), 1)
        self.assertTrue(self.data.get_breach_data("Example Vendor")["vendor_found"])

        later = datetime(2026, 2, 1, 1, 2, tzinfo=timezone.utc)
        self.assertTrue(
            self.data.refresh_in_background(30, now=later, retry_after_minutes=60)
        )
        self.wait_until_idle(self.data)
        self.assertEqual(len(attempts), 2)

    def test_concurrent_refresh_requests_start_only_one_worker(self):
        now = datetime(2026, 2, 1, tzinfo=timezone.utc)
        started = threading.Event()
        release = threading.Event()

        def slow_refresh():
            started.set()
            release.wait(2)

        self.data.refresh = slow_refresh
        self.assertTrue(self.data.refresh_in_background(30, now=now))
        self.assertTrue(started.wait(2))
        self.assertFalse(self.data.refresh_in_background(30, now=now))
        release.set()
        self.wait_until_idle(self.data)


if __name__ == "__main__":
    unittest.main()
