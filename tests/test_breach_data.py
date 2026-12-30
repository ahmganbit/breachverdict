import csv
import io
import unittest
from pathlib import Path

from breach_data import (
    BreachDataError,
    HHSBreachData,
    normalize_name,
    parse_export,
)

from tests.support import TempDirMixin


class BreachDataTests(TempDirMixin, unittest.TestCase):
    def test_snapshot_contains_official_anthem_reports(self):
        data = HHSBreachData()
        metadata = data.get_metadata()
        self.assertGreaterEqual(metadata["reports_total"], 8000)
        self.assertGreaterEqual(metadata["latest_report_date"], "2024-01-01")
        self.assertEqual(
            metadata["reports_total"],
            metadata["under_investigation"] + metadata["archived"],
        )
        self.assertEqual(
            metadata["source"],
            "U.S. Department of Health and Human Services, Office for Civil Rights",
        )

        result = data.get_breach_data("Anthem")
        self.assertTrue(result["vendor_found"])
        self.assertGreaterEqual(result["breach_count"], 11)
        self.assertGreaterEqual(result["individuals_affected"], 78_000_000)
        self.assertGreaterEqual(result["risk_score"], 60)
        self.assertEqual(len(result["breaches"]), min(10, result["breach_count"]))
        self.assertTrue(
            all("Anthem" in breach["entity"] for breach in result["breaches"])
        )
        self.assertTrue(result["data_as_of"])

    def test_unknown_vendor_returns_clean_empty_result(self):
        result = HHSBreachData().get_breach_data("FakeVendor123")
        self.assertFalse(result["vendor_found"])
        self.assertEqual(result["breach_count"], 0)
        self.assertEqual(result["individuals_affected"], 0)
        self.assertEqual(result["breaches"], [])
        self.assertEqual(result["breach_types"], [])

    def test_normalization_handles_case_punctuation_and_ampersands(self):
        self.assertEqual(normalize_name("Acme & Co., Inc."), "acmeandcoinc")
        self.assertEqual(normalize_name("ACME AND CO INC"), "acmeandcoinc")
        self.assertEqual(normalize_name("  St. Mary's  "), "stmarys")
        self.assertEqual(normalize_name(""), "")

    def test_short_or_symbol_only_names_do_not_match_everything(self):
        data = HHSBreachData()
        for query in ("a", "!", "  "):
            with self.subTest(query=query):
                self.assertFalse(data.get_breach_data(query)["vendor_found"])

    def test_parse_export_handles_jsf_component_id_headers(self):
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "javax.faces.component.UIPanel@abc",
                "State",
                "Covered Entity Type",
                "Individuals Affected",
                "Breach Submission Date",
                "Type of Breach",
                "Location of Breached Information",
                "javax.faces.component.UIPanel@def",
                "Web Description",
            ]
        )
        writer.writerow(
            [
                "Example Health, Inc.",
                "CA",
                "Healthcare Provider",
                "1,234",
                "12/31/2025",
                "Hacking/IT Incident",
                "Network Server",
                "Yes",
                "A description, with a comma.",
            ]
        )
        records = parse_export(buffer.getvalue().encode("utf-8-sig"), "Archived")
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["covered_entity"], "Example Health, Inc.")
        self.assertEqual(record["individuals_affected"], 1234)
        self.assertEqual(record["breach_submission_date"], "2025-12-31")
        self.assertEqual(record["business_associate_present"], "Yes")
        self.assertEqual(record["status"], "Archived")
        self.assertEqual(record["web_description"], "A description, with a comma.")

    def test_parse_export_rejects_unrecognized_layout(self):
        with self.assertRaisesRegex(BreachDataError, "columns changed"):
            parse_export(b"Name,State\nExample,CA\n", "Archived")

    def test_missing_snapshot_reports_actionable_error(self):
        temp = self.make_temp_dir()
        data = HHSBreachData(
            data_file=temp / "missing.csv",
            metadata_file=temp / "metadata.json",
        )
        with self.assertRaisesRegex(BreachDataError, "python breach_data.py --refresh"):
            data.get_breach_data("Anthem")

    def test_replacement_snapshot_is_reloaded(self):
        temp = self.make_temp_dir()
        data_file = temp / "reports.csv"
        metadata_file = temp / "metadata.json"
        header = [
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

        def write(entity):
            with data_file.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(header)
                writer.writerow(
                    [entity, "CA", "Provider", "10", "2025-01-01", "Theft", "Email", "No", "", "Archived"]
                )

        write("Alpha Vendor")
        data = HHSBreachData(data_file=data_file, metadata_file=metadata_file)
        self.assertTrue(data.get_breach_data("Alpha Vendor")["vendor_found"])
        self.assertFalse(data.get_breach_data("Beta Vendor")["vendor_found"])

        write("Beta Vendor")
        # Make sure the mtime is observably different even on fast filesystems.
        import os
        stat = data_file.stat()
        os.utime(data_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        self.assertFalse(data.get_breach_data("Alpha Vendor")["vendor_found"])
        self.assertTrue(data.get_breach_data("Beta Vendor")["vendor_found"])


if __name__ == "__main__":
    unittest.main()
