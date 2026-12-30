import unittest

from scanner import VendorRiskScanner


class ScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scanner = VendorRiskScanner()

    def test_anthem_scores_critical_with_evidence(self):
        result = self.scanner.scan_vendor("  Anthem  ", "ehr")
        self.assertEqual(result["vendor_name"], "Anthem")
        self.assertEqual(result["vendor_type"], "ehr")
        self.assertEqual(result["vendor_type_label"], "EHR / EMR Software")
        self.assertEqual(result["risk_score"], 100)
        self.assertEqual(result["risk_level"], "CRITICAL")
        self.assertTrue(result["breach_history"]["vendor_found"])
        self.assertGreaterEqual(result["breach_history"]["breach_count"], 11)
        self.assertTrue(result["required_actions"])
        self.assertTrue(any("matching breach report" in item for item in result["risk_factors"]))
        self.assertIn("not a hipaa compliance", result["methodology"].lower())

    def test_no_breach_vendor_gets_category_based_screening_score(self):
        other = self.scanner.scan_vendor("FakeVendor123", "other")
        self.assertFalse(other["breach_history"]["vendor_found"])
        self.assertEqual(other["risk_score"], 20)
        self.assertEqual(other["risk_level"], "LOW")

        ehr = self.scanner.scan_vendor("FakeVendor123", "ehr")
        self.assertEqual(ehr["risk_score"], 40)
        self.assertEqual(ehr["risk_level"], "MEDIUM")
        self.assertTrue(any("No matching reports" in item for item in ehr["risk_factors"]))

    def test_does_not_make_unsupported_compliance_or_fine_claims(self):
        result = self.scanner.scan_vendor("Anthem", "ehr")
        self.assertNotIn("hipaa_compliant", result)
        self.assertNotIn("fine_exposure", result)
        self.assertNotIn("HIPAA Compliant", str(result))

    def test_unknown_vendor_type_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown vendor type"):
            self.scanner.scan_vendor("Anthem", "made-up")

    def test_vendor_name_validation(self):
        for name in ("", " ", "x", "a" * 121, None):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.scanner.scan_vendor(name, "other")


if __name__ == "__main__":
    unittest.main()
