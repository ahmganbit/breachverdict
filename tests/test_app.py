import hashlib
import json
import logging
import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import requests

import app as app_module
import vendor_pages

from tests.support import TempDirMixin


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class AppTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.temp = self.make_temp_dir()
        self.config = {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "LICENSE_FILE": str(self.temp / "licenses.json"),
            "REPORT_DIR": str(self.temp / "reports"),
            "WEBHOOK_SECRET": "hook-secret",
            "PAYHIP_API_KEY": "",
            "PAYHIP_PRODUCT_SECRET_KEY": "",
            "PAYHIP_PRODUCT_LINK": "",
            "PAYHIP_CHECKOUT_URL": "",
            "RESEND_API_KEY": "",
            "SUPPORT_EMAIL": "support@clinic.test",
            "DATABASE_URL": "",
            "HHS_AUTO_REFRESH_DAYS": 0,
            "HHS_REFRESH_RETRY_MINUTES": 60,
            "PUBLIC_PREVIEW_LIMIT": 3,
            "LEGAL_ENTITY_NAME": "Test Legal Entity",
            "BRAND_NAME": "Test Brand",
            "SITE_URL": "https://vendor.example",
            "MONTHLY_PRICE_USD": 79,
            "TRUST_PROXY": False,
        }
        self.app = app_module.create_app(self.config)
        self.app.logger.setLevel(logging.CRITICAL)
        self.client = self.app.test_client()
        self.store = self.app.extensions["license_store"]
        self.scanner = self.app.extensions["scanner"]

    def login(self, client=None, email="owner@example.com", key="key-123"):
        client = client or self.client
        self.store.activate(email, key, "local")
        return client.post("/activate", data={"email": email, "license_key": key})

    def webhook(self, payload, secret="hook-secret", path="/payhip-webhook"):
        suffix = f"?secret={secret}" if secret is not None else ""
        return self.client.post(path + suffix, json=payload)

    def test_landing_shows_real_snapshot_and_no_placeholder_links(self):
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        metadata = self.scanner.breach_db.get_metadata()
        self.assertIn(f"{metadata['reports_total']:,} HHS breach reports", html)
        self.assertIn(metadata["retrieved_at"][:10], html)
        self.assertIn("Checkout is not connected yet", html)
        self.assertIn("support@clinic.test", html)
        self.assertNotIn("YOUR-PRODUCT", html)
        self.assertNotIn("Fine Exposure", html)
        self.assertNotIn("HIPAA Compliant", html)
        self.assertIn('id="preview-form"', html)
        self.assertIn("Run free preview", html)
        self.assertIn('href="/sample-report.pdf"', html)
        self.assertIn('href="/privacy"', html)
        self.assertIn('href="/terms"', html)
        self.assertIn('href="/refund-policy"', html)

    def test_configured_checkout_url_is_rendered(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "checkout-licenses.json"),
                "REPORT_DIR": str(self.temp / "checkout-reports"),
                "PAYHIP_CHECKOUT_URL": "https://payhip.com/b/example",
            }
        )
        html = application.test_client().get("/").get_data(as_text=True)
        self.assertIn('href="https://payhip.com/b/example"', html)
        self.assertNotIn("Checkout is not connected yet", html)

    def test_unlicensed_scan_and_download_are_rejected(self):
        self.assertEqual(self.client.post("/scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}).status_code, 403)
        self.assertEqual(self.client.get("/download/anything.pdf").status_code, 403)

    def test_webhooks_fail_closed_when_no_secret_is_configured(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "no-secret-licenses.json"),
                "REPORT_DIR": str(self.temp / "no-secret-reports"),
                "WEBHOOK_SECRET": "",
                "PAYHIP_API_KEY": "",
            }
        )
        response = application.test_client().post(
            "/payhip-webhook",
            json={
                "type": "paid",
                "email": "owner@example.com",
                "items": [{"license_key": "key-123"}],
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            application.extensions["license_store"].is_active("owner@example.com")
        )

    def test_webhook_query_secret_and_payload_validation(self):
        payload = {
            "type": "paid",
            "email": "owner@example.com",
            "items": [{"license_key": "key-123", "product_key": "prod"}],
        }
        self.assertEqual(self.webhook(payload, secret="wrong").status_code, 403)
        self.assertEqual(self.webhook(payload, secret=None).status_code, 403)
        self.assertEqual(self.webhook(payload).status_code, 200)
        self.assertTrue(self.store.is_active("owner@example.com"))

        self.assertEqual(
            self.client.post(
                "/payhip-webhook?secret=hook-secret",
                data="not json",
                content_type="text/plain",
            ).status_code,
            400,
        )
        self.assertEqual(self.webhook({"type": "paid"}).status_code, 400)
        self.assertEqual(
            self.webhook({"type": "paid", "email": "owner@example.com"}).get_json()["status"],
            "ignored",
        )

    def test_webhook_payhip_signature_is_accepted(self):
        api_key = "payhip-api-key"
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "signature-licenses.json"),
                "REPORT_DIR": str(self.temp / "signature-reports"),
                "WEBHOOK_SECRET": "",
                "PAYHIP_API_KEY": api_key,
            }
        )
        payload = {
            "type": "paid",
            "email": "buyer@example.com",
            "items": [{"license_key": "signed-key"}],
            "signature": hashlib.sha256(api_key.encode()).hexdigest(),
        }
        response = application.test_client().post("/payhip-webhook", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            application.extensions["license_store"].is_active("buyer@example.com")
        )
        bad = {**payload, "signature": "0" * 64}
        self.assertEqual(
            application.test_client().post("/payhip-webhook", json=bad).status_code,
            403,
        )

    def test_local_activation_scan_pdf_and_report_privacy(self):
        invalid = self.client.post(
            "/activate", data={"email": "owner@example.com", "license_key": "wrong"}
        )
        self.assertEqual(invalid.status_code, 200)
        self.assertIn("Invalid license key or email", invalid.get_data(as_text=True))

        response = self.login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        dashboard = self.client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Run screening", dashboard.get_data(as_text=True))

        response = self.client.post(
            "/scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        result = data["result"]
        self.assertEqual(result["risk_level"], "CRITICAL")
        self.assertEqual(result["risk_score"], 100)
        self.assertTrue(result["breach_history"]["vendor_found"])
        self.assertGreaterEqual(result["breach_history"]["breach_count"], 11)
        pdf_url = data["pdf_url"]
        self.assertRegex(pdf_url, r"^/download/[A-Za-z0-9._-]+\.pdf$")

        pdf = self.client.get(pdf_url)
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF-"))
        self.assertIn("attachment", pdf.headers["Content-Disposition"])
        self.assertTrue((self.temp / "reports" / Path(pdf_url).name).is_file())
        pdf.close()

        # Logged out clients and other licensed customers cannot fetch this report.
        self.assertEqual(self.app.test_client().get(pdf_url).status_code, 403)
        other = self.app.test_client()
        self.login(client=other, email="other@example.com", key="other-key")
        self.assertEqual(other.get(pdf_url).status_code, 404)

    def test_scan_rejects_bad_requests(self):
        self.login()
        cases = [
            ({"vendor_type": "ehr"}, 400),
            ({"vendor_name": "Anthem"}, 400),
            ({"vendor_name": "Anthem", "vendor_type": "made-up"}, 400),
            ({"vendor_name": "x", "vendor_type": "other"}, 400),
            ({"vendor_name": "a" * 121, "vendor_type": "other"}, 400),
        ]
        for payload, status in cases:
            with self.subTest(payload=payload):
                response = self.client.post("/scan", json=payload)
                self.assertEqual(response.status_code, status)
                self.assertIn("error", response.get_json())

        not_json = self.client.post("/scan", data="Anthem", content_type="text/plain")
        self.assertEqual(not_json.status_code, 400)

    def test_cancel_webhook_revokes_access_and_reactivation_restores_it(self):
        self.login()
        response = self.webhook({"type": "subscription.deleted", "customer_email": "owner@example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.store.is_active("owner@example.com"))
        expired = self.client.post(
            "/scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
        )
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(self.client.get("/").status_code, 200)

        reactivated = self.webhook(
            {
                "type": "paid",
                "email": "owner@example.com",
                "items": [{"license_key": "key-123"}],
            }
        )
        self.assertEqual(reactivated.status_code, 200)
        self.assertTrue(self.store.is_active("owner@example.com"))
        self.login()
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_legacy_cancel_endpoint_without_event_type(self):
        self.login()
        response = self.client.post(
            "/payhip-cancel?secret=hook-secret",
            json={"customer": {"email": "owner@example.com"}},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.store.is_active("owner@example.com"))

    def test_partial_refund_keeps_access_and_full_refund_ends_it(self):
        self.login()
        partial = self.webhook(
            {
                "type": "refunded",
                "email": "owner@example.com",
                "price": 7900,
                "amount_refunded": 1000,
            }
        )
        self.assertEqual(partial.status_code, 200)
        self.assertEqual(partial.get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active("owner@example.com"))

        full = self.webhook(
            {
                "type": "refunded",
                "email": "owner@example.com",
                "price": 7900,
                "amount_refunded": 7900,
            }
        )
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.get_json()["status"], "deactivated")
        self.assertFalse(self.store.is_active("owner@example.com"))

    def test_unsupported_event_is_acknowledged_without_changes(self):
        response = self.webhook({"type": "something.else", "email": "owner@example.com"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ignored")

    def test_live_payhip_verification_activates_license(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "live-licenses.json"),
                "REPORT_DIR": str(self.temp / "live-reports"),
                "PAYHIP_PRODUCT_SECRET_KEY": "product-secret",
                "PAYHIP_PRODUCT_LINK": "ABC1",
            }
        )
        fake = FakeResponse(
            200,
            {
                "data": {
                    "enabled": True,
                    "buyer_email": "Buyer@Example.com",
                    "product_link": "abc1",
                }
            },
        )
        with patch.object(app_module.requests, "get", return_value=fake) as mocked:
            response = application.test_client().post(
                "/activate",
                data={"email": "buyer@example.com", "license_key": "live-key"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            application.extensions["license_store"].is_active("buyer@example.com")
        )
        called = mocked.call_args
        self.assertEqual(called.args[0], app_module.PAYHIP_LICENSE_VERIFY_URL)
        self.assertEqual(called.kwargs["params"], {"license_key": "live-key"})
        self.assertEqual(
            called.kwargs["headers"], {"product-secret-key": "product-secret"}
        )
        self.assertEqual(called.kwargs["timeout"], 10)

    def test_live_payhip_verification_rejects_mismatches_and_outages(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "live-fail-licenses.json"),
                "REPORT_DIR": str(self.temp / "live-fail-reports"),
                "PAYHIP_PRODUCT_SECRET_KEY": "product-secret",
                "PAYHIP_PRODUCT_LINK": "ABC1",
            }
        )
        client = application.test_client()
        base = {
            "data": {
                "enabled": True,
                "buyer_email": "buyer@example.com",
                "product_link": "ABC1",
            }
        }
        for payload, label in (
            ({"data": {**base["data"], "enabled": False}}, "disabled"),
            ({"data": {**base["data"], "buyer_email": "someone@example.com"}}, "email mismatch"),
            ({"data": {**base["data"], "product_link": "OTHER"}}, "product mismatch"),
            ({}, "empty response"),
        ):
            with self.subTest(label=label):
                with patch.object(
                    app_module.requests, "get", return_value=FakeResponse(200, payload)
                ):
                    response = client.post(
                        "/activate",
                        data={"email": "buyer@example.com", "license_key": "live-key"},
                    )
                self.assertEqual(response.status_code, 200)
                self.assertIn("Invalid license key or email", response.get_data(as_text=True))
                self.assertFalse(
                    application.extensions["license_store"].is_active("buyer@example.com")
                )

        with patch.object(
            app_module.requests, "get", return_value=FakeResponse(403, {})
        ):
            forbidden = client.post(
                "/activate",
                data={"email": "buyer@example.com", "license_key": "live-key"},
            )
        self.assertEqual(forbidden.status_code, 503)
        self.assertIn("temporarily unavailable", forbidden.get_data(as_text=True))

        with patch.object(
            app_module.requests, "get", side_effect=requests.ConnectionError("offline")
        ):
            outage = client.post(
                "/activate",
                data={"email": "buyer@example.com", "license_key": "live-key"},
            )
        self.assertEqual(outage.status_code, 503)
        self.assertIn("Could not reach the license service", outage.get_data(as_text=True))

    def test_live_verification_does_not_reactivate_a_cancelled_license(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "cancelled-licenses.json"),
                "REPORT_DIR": str(self.temp / "cancelled-reports"),
                "PAYHIP_PRODUCT_SECRET_KEY": "product-secret",
                "PAYHIP_PRODUCT_LINK": "ABC1",
            }
        )
        store = application.extensions["license_store"]
        store.activate("buyer@example.com", "cancelled-key", "ABC1")
        store.deactivate("buyer@example.com")
        fake = FakeResponse(
            200,
            {
                "data": {
                    "enabled": True,
                    "buyer_email": "buyer@example.com",
                    "product_link": "ABC1",
                }
            },
        )
        with patch.object(app_module.requests, "get", return_value=fake):
            response = application.test_client().post(
                "/activate",
                data={"email": "buyer@example.com", "license_key": "cancelled-key"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Invalid license key or email", response.get_data(as_text=True))
        self.assertFalse(store.is_active("buyer@example.com"))

    def test_report_filenames_are_safe_for_hostile_vendor_names(self):
        self.login()
        hostile_name = "../../<script>alert(1)</script> & Co"
        response = self.client.post(
            "/scan", json={"vendor_name": hostile_name, "vendor_type": "other"}
        )
        self.assertEqual(response.status_code, 200)
        pdf_url = response.get_json()["pdf_url"]
        self.assertRegex(pdf_url, r"^/download/vendor_risk_[A-Za-z0-9_-]+\.pdf$")
        filename = Path(pdf_url).name
        self.assertEqual(Path(filename).name, filename)
        self.assertNotIn("<", filename)
        self.assertNotIn("..", filename)
        self.assertNotIn("/", filename)
        self.assertNotIn("\\", filename)
        report = self.temp / "reports" / filename
        self.assertTrue(report.is_file())
        self.assertEqual(report.resolve().parent, (self.temp / "reports").resolve())
        downloaded = self.client.get(pdf_url)
        self.assertEqual(downloaded.status_code, 200)
        downloaded.close()

    def test_logout_clears_access(self):
        self.login()
        response = self.client.post("/logout")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.client.post(
                "/scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
            ).status_code,
            403,
        )

    def test_health_and_diagnostic_endpoints(self):
        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        metadata = self.scanner.breach_db.get_metadata()
        self.assertEqual(health.get_json()["data"]["reports_total"], metadata["reports_total"])
        self.assertFalse(health.get_json()["data"]["auto_refresh"]["enabled"])
        self.assertEqual(
            health.get_json()["licenses"],
            {"backend": "json", "durable": False, "ok": True},
        )
        diagnostic = self.client.get("/test-scraper")
        self.assertEqual(diagnostic.status_code, 200)
        payload = diagnostic.get_json()
        self.assertTrue(payload["Anthem"]["breach_history"]["vendor_found"])
        self.assertFalse(payload["FakeVendor123"]["breach_history"]["vendor_found"])

    def test_stale_snapshot_schedules_background_refresh(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "refresh-licenses.json"),
                "REPORT_DIR": str(self.temp / "refresh-reports"),
                "HHS_AUTO_REFRESH_DAYS": 30,
            }
        )
        breach_db = application.extensions["scanner"].breach_db
        with patch.object(
            breach_db, "refresh_in_background", return_value=False
        ) as refresh:
            response = application.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        refresh.assert_called_once_with(30, retry_after_minutes=60)

    def test_health_reports_unavailable_license_backend(self):
        class BrokenStore:
            backend = "postgres"

            @staticmethod
            def health():
                raise RuntimeError("database unavailable")

        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "broken-licenses.json"),
                "REPORT_DIR": str(self.temp / "broken-reports"),
            },
            license_store=BrokenStore(),
        )
        application.logger.setLevel(logging.CRITICAL)
        response = application.test_client().get("/healthz")
        self.assertEqual(response.status_code, 503)
        payload = response.get_json()
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(
            payload["licenses"], {"backend": "postgres", "durable": True, "ok": False}
        )

    def test_public_preview_returns_limited_result_without_license(self):
        response = self.client.post(
            "/preview-scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
        )
        self.assertEqual(response.status_code, 200)
        preview = response.get_json()["preview"]
        self.assertEqual(preview["vendor_name"], "Anthem")
        self.assertEqual(preview["risk_level"], "CRITICAL")
        self.assertEqual(preview["risk_score"], 100)
        self.assertTrue(preview["breach_found"])
        self.assertGreaterEqual(preview["breach_count"], 11)
        self.assertEqual(preview["previews_remaining"], 2)
        self.assertNotIn("breaches", preview)
        self.assertNotIn("required_actions", preview)
        self.assertNotIn("pdf_url", preview)
        self.assertNotIn("Anthem ACE", response.get_data(as_text=True))
        self.assertEqual(
            self.client.post(
                "/scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
            ).status_code,
            403,
        )

    def test_public_preview_validates_and_rate_limits_by_day(self):
        for payload in (
            {"vendor_name": "x", "vendor_type": "ehr"},
            {"vendor_name": "Anthem", "vendor_type": "nonsense"},
            {"vendor_name": "", "vendor_type": "ehr"},
        ):
            with self.subTest(payload=payload):
                response = self.client.post("/preview-scan", json=payload)
                self.assertEqual(response.status_code, 400)
        not_json = self.client.post("/preview-scan", data="x", content_type="text/plain")
        self.assertEqual(not_json.status_code, 400)

        for remaining in (2, 1, 0):
            response = self.client.post(
                "/preview-scan",
                json={"vendor_name": "FakeVendor123", "vendor_type": "other"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_json()["preview"]["previews_remaining"], remaining
            )
        limited = self.client.post(
            "/preview-scan",
            json={"vendor_name": "FakeVendor123", "vendor_type": "other"},
        )
        self.assertEqual(limited.status_code, 429)
        self.assertIn("free previews", limited.get_json()["error"])

        with self.client.session_transaction() as session:
            session["preview_day"] = "2000-01-01"
        reset = self.client.post(
            "/preview-scan",
            json={"vendor_name": "FakeVendor123", "vendor_type": "other"},
        )
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.get_json()["preview"]["previews_remaining"], 2)

    def test_public_preview_can_be_disabled_and_sample_remains(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "no-preview-licenses.json"),
                "REPORT_DIR": str(self.temp / "no-preview-reports"),
                "PUBLIC_PREVIEW_LIMIT": 0,
            }
        )
        client = application.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertNotIn('id="preview-form"', html)
        self.assertIn('href="/sample-report.pdf"', html)
        response = client.post(
            "/preview-scan", json={"vendor_name": "Anthem", "vendor_type": "ehr"}
        )
        self.assertEqual(response.status_code, 403)

    def test_sample_report_and_policy_pages(self):
        sample = self.client.get("/sample-report.pdf")
        self.assertEqual(sample.status_code, 200)
        self.assertEqual(sample.mimetype, "application/pdf")
        self.assertTrue(sample.data.startswith(b"%PDF-"))
        sample.close()
        for asset in (
            "/static/brand.css",
            "/static/logo.svg",
            "/static/logo-mark.svg",
            "/static/logo-mark.png",
            "/static/og-image.png",
            "/static/apple-touch-icon.png",
        ):
            with self.subTest(asset=asset):
                asset_response = self.client.get(asset)
                self.assertEqual(asset_response.status_code, 200)
                asset_response.close()

        expected = {
            "/privacy": ("Privacy Policy", "Do not enter patient information"),
            "/terms": ("Terms of Service", "not</strong> legal advice"),
            "/refund-policy": ("Refund Policy", "14-day first-month guarantee"),
        }
        for path, phrases in expected.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                html = response.get_data(as_text=True)
                self.assertEqual(response.status_code, 200)
                for phrase in phrases:
                    self.assertIn(phrase, html)
                self.assertIn("Test Legal Entity", html)
                self.assertIn("support@clinic.test", html)

    def test_preflight_identifies_missing_launch_configuration(self):
        checks = app_module.production_preflight(self.app)
        by_item = {check["item"]: check for check in checks}
        self.assertEqual(by_item["License persistence"]["status"], "FAIL")
        self.assertEqual(by_item["Payhip checkout URL"]["status"], "FAIL")
        self.assertEqual(by_item["Payhip product verification"]["status"], "FAIL")
        self.assertEqual(by_item["Support email"]["status"], "PASS")
        self.assertEqual(by_item["Legal entity"]["status"], "PASS")
        self.assertEqual(by_item["HHS snapshot"]["status"], "PASS")
        self.assertEqual(by_item["Report directory"]["status"], "PASS")

    def test_preflight_passes_with_complete_production_configuration(self):
        class HealthySqlStore:
            backend = "postgres"

            @staticmethod
            def health():
                return None

        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "preflight-licenses.json"),
                "REPORT_DIR": str(self.temp / "preflight-reports"),
                "SECRET_KEY": "a-long-explicit-production-secret-value",
                "DATABASE_URL": "postgresql://example/database",
                "PAYHIP_CHECKOUT_URL": "https://payhip.com/b/abc123",
                "PAYHIP_PRODUCT_SECRET_KEY": "product-secret",
                "PAYHIP_PRODUCT_LINK": "abc123",
                "PAYHIP_API_KEY": "api-key",
                "SUPPORT_EMAIL": "support@clinic.test",
                "LEGAL_ENTITY_NAME": "Example LLC",
                "RESEND_API_KEY": "re_example",
                "FROM_EMAIL": "noreply@clinic.test",
                "SESSION_COOKIE_SECURE": True,
                "HHS_AUTO_REFRESH_DAYS": 30,
            },
            license_store=HealthySqlStore(),
        )
        checks = app_module.production_preflight(application)
        failures = [check for check in checks if check["status"] == "FAIL"]
        self.assertEqual(failures, [])

    def test_preflight_reports_broken_database(self):
        class BrokenSqlStore:
            backend = "postgres"

            @staticmethod
            def health():
                raise RuntimeError("cannot connect")

        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "preflight-broken-licenses.json"),
                "REPORT_DIR": str(self.temp / "preflight-broken-reports"),
                "DATABASE_URL": "postgresql://example/database",
            },
            license_store=BrokenSqlStore(),
        )
        checks = app_module.production_preflight(application)
        by_item = {check["item"]: check for check in checks}
        self.assertEqual(by_item["PostgreSQL health"]["status"], "FAIL")
        self.assertIn("cannot connect", by_item["PostgreSQL health"]["detail"])

    def test_seo_metadata_faq_and_structured_data(self):
        response = self.client.get("/")
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "<title>Test Brand — HHS Breach-History Screening for Healthcare Vendors</title>",
            html,
        )
        self.assertIn('<link rel="canonical" href="https://vendor.example/">', html)
        self.assertIn('property="og:title"', html)
        self.assertIn(
            'property="og:image" content="https://vendor.example/static/og-image.png"',
            html,
        )
        self.assertIn('name="twitter:card" content="summary_large_image"', html)
        self.assertIn('src="/static/logo-mark.svg"', html)
        self.assertIn("Before you run a vendor review", html)
        self.assertIn("Where does the breach data come from?", html)
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S
        )
        self.assertIsNotNone(match)
        data = json.loads(match.group(1))
        graph = data["@graph"]
        software = next(item for item in graph if item["@type"] == "SoftwareApplication")
        self.assertEqual(software["name"], "Test Brand")
        self.assertEqual(software["offers"]["price"], 79)
        self.assertEqual(software["offers"]["priceCurrency"], "USD")
        faq = next(item for item in graph if item["@type"] == "FAQPage")
        self.assertEqual(len(faq["mainEntity"]), 5)
        website = next(item for item in graph if item["@type"] == "WebSite")
        self.assertEqual(website["url"], "https://vendor.example")

    def test_crawler_and_llms_files(self):
        robots = self.client.get("/robots.txt")
        self.assertEqual(robots.status_code, 200)
        robots_text = robots.get_data(as_text=True)
        self.assertTrue(robots.mimetype.startswith("text/plain"))
        self.assertIn("Allow: /", robots_text)
        self.assertIn("Disallow: /scan", robots_text)
        self.assertIn("Disallow: /download/", robots_text)
        self.assertIn("Sitemap: https://vendor.example/sitemap.xml", robots_text)

        sitemap = self.client.get("/sitemap.xml")
        self.assertEqual(sitemap.status_code, 200)
        root = ET.fromstring(sitemap.data)
        locations = {
            element.text
            for element in root.findall(
                "{http://www.sitemaps.org/schemas/sitemap/0.9}url/"
                "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"
            )
        }
        expected_locations = {
            "https://vendor.example/",
            "https://vendor.example/sample-report.pdf",
            "https://vendor.example/privacy",
            "https://vendor.example/terms",
            "https://vendor.example/refund-policy",
            "https://vendor.example/vendors",
        }
        expected_locations.update(
            f"https://vendor.example/vendors/{entry['slug']}"
            for entry in vendor_pages.VENDOR_PAGES
        )
        self.assertEqual(locations, expected_locations)

        llms = self.client.get("/llms.txt")
        self.assertEqual(llms.status_code, 200)
        llms_text = llms.get_data(as_text=True)
        self.assertTrue(llms.mimetype.startswith("text/plain"))
        self.assertIn("# Test Brand", llms_text)
        self.assertIn("https://vendor.example/sample-report.pdf", llms_text)
        self.assertIn("not legal advice", llms_text)
        self.assertIn("PHI", llms_text)
        self.assertIn("https://vendor.example/vendors", llms_text)

    def test_policy_pages_use_brand_and_canonical_url(self):
        for path in ("/privacy", "/terms", "/refund-policy"):
            with self.subTest(path=path):
                html = self.client.get(path).get_data(as_text=True)
                self.assertIn("Test Brand", html)
                self.assertIn(
                    f'<link rel="canonical" href="https://vendor.example{path}">',
                    html,
                )

    def test_trust_proxy_builds_https_canonical_when_site_url_is_unset(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "proxy-licenses.json"),
                "REPORT_DIR": str(self.temp / "proxy-reports"),
                "SITE_URL": "",
                "TRUST_PROXY": True,
            }
        )
        html = application.test_client().get(
            "/",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "breachverdict.com",
            },
        ).get_data(as_text=True)
        self.assertIn(
            '<link rel="canonical" href="https://breachverdict.com/">', html
        )


if __name__ == "__main__":
    unittest.main()
