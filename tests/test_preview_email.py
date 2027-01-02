import logging
import unittest
from unittest.mock import patch

import app as app_module

from tests.support import TempDirMixin


class PreviewEmailTests(TempDirMixin, unittest.TestCase):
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
            "RESEND_API_KEY": "re_test_key",
            "FROM_EMAIL": "Test Brand <support@clinic.test>",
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

    def preview(self, vendor_name="Anthem", vendor_type="ehr"):
        response = self.client.post(
            "/preview-scan",
            json={"vendor_name": vendor_name, "vendor_type": vendor_type},
        )
        self.assertEqual(response.status_code, 200)
        return response

    def test_preview_form_shows_email_capture_when_configured(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Want this screening in your inbox?", html)
        self.assertIn("Email me this preview", html)
        self.assertIn("const emailCaptureEnabled = true;", html)

        disabled_app = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "no-email.json"),
                "REPORT_DIR": str(self.temp / "no-email-reports"),
                "RESEND_API_KEY": "",
            }
        )
        disabled_html = disabled_app.test_client().get("/").get_data(as_text=True)
        self.assertIn("const emailCaptureEnabled = false;", disabled_html)

    def test_email_capture_sends_preview_checklist_and_owner_copy(self):
        with patch("resend.Emails.send", return_value={"id": "email_test"}) as send:
            preview = self.preview()
            response = self.client.post(
                "/preview-email",
                json={"email": "Buyer@Clinic.Test"},
            )
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "status": "sent",
                "email": "buyer@clinic.test",
                "message": "Preview sent to buyer@clinic.test. Check your inbox and spam folder.",
            },
        )
        payload = send.call_args.args[0]
        self.assertEqual(payload["to"], "buyer@clinic.test")
        self.assertEqual(payload["bcc"], "support@clinic.test")
        self.assertEqual(payload["reply_to"], "support@clinic.test")
        self.assertEqual(payload["from"], "Test Brand <support@clinic.test>")
        self.assertIn("Test Brand screening preview: Anthem", payload["subject"])
        html = payload["html"]
        self.assertIn("100/100", html)
        self.assertIn("Matching HHS reports", html)
        self.assertIn("Unlock the full vendor report", html)
        self.assertIn("https://vendor.example/checkout", html)
        self.assertIn("https://vendor.example/sample-report.pdf", html)
        self.assertIn("Vendor due-diligence checklist", html)
        self.assertIn("not legal advice", html)

    def test_email_capture_requires_valid_email_and_prior_preview(self):
        invalid = self.client.post("/preview-email", json={"email": "bad"})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("valid email", invalid.get_json()["error"])

        no_preview = self.client.post(
            "/preview-email",
            json={"email": "buyer@clinic.test"},
        )
        self.assertEqual(no_preview.status_code, 400)
        self.assertIn("Run a free preview first", no_preview.get_json()["error"])

        self.preview()
        not_json = self.client.post("/preview-email", data="x", content_type="text/plain")
        self.assertEqual(not_json.status_code, 400)

    def test_email_capture_rate_limit_and_delivery_failure(self):
        self.preview()
        with patch("resend.Emails.send", side_effect=RuntimeError("provider down")):
            failed = self.client.post(
                "/preview-email",
                json={"email": "buyer@clinic.test"},
            )
        self.assertEqual(failed.status_code, 503)
        self.assertIn("could not send", failed.get_json()["error"])

        with patch("resend.Emails.send", return_value={"id": "email_test"}) as send:
            for _ in range(3):
                sent = self.client.post(
                    "/preview-email",
                    json={"email": "buyer@clinic.test"},
                )
                self.assertEqual(sent.status_code, 200)
            limited = self.client.post(
                "/preview-email",
                json={"email": "buyer@clinic.test"},
            )
        self.assertEqual(send.call_count, 3)
        self.assertEqual(limited.status_code, 429)
        self.assertIn("today's limit", limited.get_json()["error"])

    def test_email_capture_hides_when_delivery_is_not_configured(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "disabled-licenses.json"),
                "REPORT_DIR": str(self.temp / "disabled-reports"),
                "RESEND_API_KEY": "",
            }
        )
        client = application.test_client()
        self.assertEqual(
            client.post(
                "/preview-scan",
                json={"vendor_name": "Anthem", "vendor_type": "ehr"},
            ).status_code,
            200,
        )
        response = client.post(
            "/preview-email",
            json={"email": "buyer@clinic.test"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertIn("not available yet", response.get_json()["error"])

    def test_email_capture_escapes_vendor_name(self):
        vendor = "<script>alert(1)</script> Clinic"
        self.preview(vendor_name=vendor, vendor_type="other")
        with patch("resend.Emails.send", return_value={"id": "email_test"}) as send:
            response = self.client.post(
                "/preview-email",
                json={"email": "buyer@clinic.test"},
            )
        self.assertEqual(response.status_code, 200)
        html = send.call_args.args[0]["html"]
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)


if __name__ == "__main__":
    unittest.main()
