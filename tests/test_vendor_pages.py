import logging
import unittest
from urllib.parse import quote_plus

import app as app_module
import vendor_pages

from tests.support import TempDirMixin


class VendorPagesTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.temp = self.make_temp_dir()
        self.config = {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "LICENSE_FILE": str(self.temp / "licenses.json"),
            "REPORT_DIR": str(self.temp / "reports"),
            "BILLING_PROVIDER": "creem",
            "CREEM_API_KEY": "creem-test-key",
            "CREEM_WEBHOOK_SECRET": "creem-webhook-secret",
            "CREEM_PRODUCT_ID": "prod_test_unlimited",
            "CREEM_CURRENCY": "USD",
            "CREEM_TEST_MODE": True,
            "RESEND_API_KEY": "",
            "FROM_EMAIL": "",
            "SUPPORT_EMAIL": "support@clinic.test",
            "LEGAL_ENTITY_NAME": "Test Legal Entity",
            "BRAND_NAME": "Test Brand",
            "SITE_URL": "https://vendor.example",
            "MONTHLY_PRICE_USD": 79,
            "PUBLIC_PREVIEW_LIMIT": 3,
            "PREVIEW_EMAIL_LIMIT": 3,
            "HHS_AUTO_REFRESH_DAYS": 0,
            "HHS_REFRESH_RETRY_MINUTES": 60,
            "DATABASE_URL": "",
            "TRUST_PROXY": False,
        }
        self.app = app_module.create_app(self.config)
        self.app.logger.setLevel(logging.CRITICAL)
        self.client = self.app.test_client()

    def test_catalog_has_unique_positive_verified_matches(self):
        slugs = [item["slug"] for item in vendor_pages.VENDOR_PAGES]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertGreaterEqual(len(vendor_pages.VENDOR_PAGES), 20)
        scanner = self.app.extensions["scanner"]
        for entry in vendor_pages.VENDOR_PAGES:
            with self.subTest(vendor=entry["name"]):
                result = scanner.scan_vendor(entry["name"], entry["vendor_type"])
                self.assertTrue(result["breach_history"]["vendor_found"])
                self.assertGreater(result["breach_history"]["breach_count"], 0)

    def test_vendor_directory_lists_verified_pages_and_commercial_cta(self):
        response = self.client.get("/vendors")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("HHS breach-history checks for healthcare vendors.", html)
        self.assertIn("Name matching is broad.", html)
        self.assertIn("not a finding that the vendor caused a breach", html)
        self.assertIn("Check any vendor free", html)
        self.assertIn("Start unlimited screening — $79/month", html)
        self.assertIn('href="/vendors/change-healthcare"', html)
        self.assertIn('href="/vendors/cerner"', html)
        self.assertIn('href="/vendors/optum"', html)
        self.assertIn("matching public report", html)
        self.assertNotIn("http-equiv=\"refresh\"", html)

    def test_vendor_page_shows_evidence_caveats_and_prefilled_preview(self):
        response = self.client.get("/vendors/change-healthcare")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Change Healthcare HHS breach-history screening.", html)
        self.assertIn("80/100", html)
        self.assertIn("CRITICAL", html)
        self.assertIn("<strong>2</strong>", html)
        self.assertIn("Change Healthcare, Inc.", html)
        self.assertIn("Name matching is broad", html)
        self.assertIn("not a finding that Change Healthcare caused a breach", html)
        self.assertIn("HHS OCR reports whose covered-entity name contains", html)
        self.assertIn('href="/vendors"', html)
        self.assertIn('rel="canonical" href="https://vendor.example/vendors/change-healthcare"', html)
        self.assertIn("Check Change Healthcare free", html)
        self.assertIn(
            "?vendor=" + quote_plus("Change Healthcare") + "&amp;type=billing#free-preview",
            html,
        )
        self.assertIn("Start unlimited screening — $79/month", html)
        self.assertIn("How this screening score was calculated", html)
        self.assertIn("Suggested next actions", html)
        self.assertIn("not legal advice", html)

    def test_vendor_page_links_related_checks_and_uses_actual_category(self):
        response = self.client.get("/vendors/athenahealth")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("athenahealth HHS breach-history screening.", html)
        self.assertIn("EHR / EMR Software", html)
        self.assertIn("60/100", html)
        self.assertIn('href="/vendors/cerner"', html)
        self.assertIn("Browse all vendor checks", html)

    def test_unknown_vendor_returns_branded_404(self):
        response = self.client.get("/vendors/not-a-real-vendor-page")
        self.assertEqual(response.status_code, 404)
        html = response.get_data(as_text=True)
        self.assertIn("Page not found", html)
        self.assertIn("Browse vendor checks", html)
        self.assertNotIn("Traceback", html)

    def test_sitemap_lists_directory_and_vendor_pages(self):
        sitemap = self.client.get("/sitemap.xml").get_data(as_text=True)
        self.assertIn("https://vendor.example/vendors</loc>", sitemap)
        for entry in vendor_pages.VENDOR_PAGES:
            with self.subTest(vendor=entry["slug"]):
                self.assertIn(
                    f"https://vendor.example/vendors/{entry['slug']}</loc>",
                    sitemap,
                )

    def test_landing_links_directory_and_prefills_query_parameters(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="/vendors"', html)
        self.assertIn('preset.get("vendor")', html)
        self.assertIn('preset.get("type")', html)
        self.assertIn('vendorField.value = preset.get("vendor")', html)


if __name__ == "__main__":
    unittest.main()
