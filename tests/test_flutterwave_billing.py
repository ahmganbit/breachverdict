import logging
import re
import unittest
from unittest.mock import patch

import app as app_module
import flutterwave_billing

from tests.support import TempDirMixin


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FlutterwaveModuleTests(unittest.TestCase):
    def test_payment_plan_and_checkout_payloads(self):
        with patch.object(
            flutterwave_billing.requests,
            "post",
            return_value=FakeResponse(
                200,
                {
                    "status": "success",
                    "data": {"id": 12345, "name": "Test Monthly"},
                },
            ),
        ) as post:
            plan = flutterwave_billing.create_payment_plan(
                "FLWSECK_TEST-secret",
                name="Test Monthly",
                amount=79,
                currency="usd",
            )
        self.assertEqual(plan["id"], 12345)
        url = post.call_args.args[0]
        kwargs = post.call_args.kwargs
        self.assertEqual(url, "https://api.flutterwave.com/v3/payment-plans")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer FLWSECK_TEST-secret")
        self.assertEqual(kwargs["json"]["amount"], 79.0)
        self.assertEqual(kwargs["json"]["currency"], "USD")
        self.assertEqual(kwargs["json"]["interval"], "monthly")

        with patch.object(
            flutterwave_billing.requests,
            "post",
            return_value=FakeResponse(
                200,
                {
                    "status": "success",
                    "data": {"link": "https://checkout.flutterwave.com/v3/hosted/pay/test"},
                },
            ),
        ) as post:
            link = flutterwave_billing.create_checkout(
                "FLWSECK_TEST-secret",
                tx_ref="bv-flw-test",
                amount=79,
                currency="USD",
                redirect_url="https://vendor.example/payment/return",
                customer_email="buyer@clinic.test",
                payment_plan="12345",
                title="Test Brand Monthly",
            )
        self.assertEqual(link, "https://checkout.flutterwave.com/v3/hosted/pay/test")
        body = post.call_args.kwargs["json"]
        self.assertEqual(post.call_args.args[0], "https://api.flutterwave.com/v3/payments")
        self.assertEqual(body["payment_plan"], 12345)
        self.assertEqual(body["customer"]["email"], "buyer@clinic.test")
        self.assertEqual(body["currency"], "USD")
        self.assertEqual(body["amount"], "79")

    def test_transaction_verification_url_and_failure_classification(self):
        with patch.object(
            flutterwave_billing.requests,
            "get",
            return_value=FakeResponse(
                200,
                {"status": "success", "data": {"id": 456, "status": "successful"}},
            ),
        ) as get:
            tx = flutterwave_billing.verify_transaction("secret", "456")
        self.assertEqual(tx["status"], "successful")
        self.assertEqual(
            get.call_args.args[0],
            "https://api.flutterwave.com/v3/transactions/456/verify",
        )
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer secret")

        with patch.object(
            flutterwave_billing.requests, "post", return_value=FakeResponse(503, {})
        ):
            with self.assertRaises(flutterwave_billing.FlutterwaveError) as raised:
                flutterwave_billing.create_payment_plan(
                    "secret", name="Plan", amount=79, currency="USD"
                )
        self.assertTrue(raised.exception.retryable)

        with patch.object(
            flutterwave_billing.requests,
            "post",
            return_value=FakeResponse(400, {"status": "error", "message": "bad plan"}),
        ):
            with self.assertRaises(flutterwave_billing.FlutterwaveError) as raised:
                flutterwave_billing.create_payment_plan(
                    "secret", name="Plan", amount=79, currency="USD"
                )
        self.assertFalse(raised.exception.retryable)

    def test_webhook_hash_and_amount_helpers(self):
        self.assertTrue(
            flutterwave_billing.webhook_signature_matches("hash-value", "hash-value")
        )
        self.assertFalse(
            flutterwave_billing.webhook_signature_matches("hash-value", "wrong")
        )
        self.assertFalse(flutterwave_billing.webhook_signature_matches("", "hash-value"))
        self.assertTrue(flutterwave_billing.amount_at_least("79.00", 79))
        self.assertFalse(flutterwave_billing.amount_at_least("78.99", 79))
        self.assertFalse(flutterwave_billing.amount_at_least("not-a-number", 79))


class FlutterwaveAppTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.temp = self.make_temp_dir()
        self.config = {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "LICENSE_FILE": str(self.temp / "licenses.json"),
            "REPORT_DIR": str(self.temp / "reports"),
            "BILLING_PROVIDER": "flutterwave",
            "FLUTTERWAVE_SECRET_KEY": "FLWSECK_TEST-secret",
            "FLUTTERWAVE_WEBHOOK_SECRET": "flw-webhook-hash",
            "FLUTTERWAVE_PAYMENT_PLAN_ID": "12345",
            "FLUTTERWAVE_CURRENCY": "USD",
            "FLUTTERWAVE_AMOUNT": "79",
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

    @staticmethod
    def successful_transaction(email="buyer@clinic.test", ref="bv-flw-test"):
        return {
            "id": 98765,
            "tx_ref": ref,
            "status": "successful",
            "amount": 79,
            "currency": "USD",
            "customer": {"email": email},
        }

    def test_landing_and_checkout_form_use_provider_neutral_copy(self):
        landing = self.client.get("/")
        self.assertEqual(landing.status_code, 200)
        html = landing.get_data(as_text=True)
        self.assertIn('href="/checkout"', html)
        self.assertIn("https://vendor.example/checkout", html)
        self.assertNotIn("/checkout/flutterwave", html)
        self.assertNotIn("Flutterwave", html)
        self.assertNotIn("Checkout is not connected yet", html)

        form = self.client.get("/checkout?email=buyer@clinic.test")
        self.assertEqual(form.status_code, 200)
        form_html = form.get_data(as_text=True)
        self.assertIn("Secure checkout", form_html)
        self.assertIn('action="/checkout"', form_html)
        self.assertNotIn("Flutterwave", form_html)
        self.assertIn("USD 79.00", form_html)
        self.assertIn('value="buyer@clinic.test"', form_html)
        self.assertIn("noindex,nofollow", form_html)

        legacy = self.client.get("/checkout/flutterwave")
        self.assertEqual(legacy.status_code, 200)
        self.assertIn("Secure checkout", legacy.get_data(as_text=True))

    def test_customer_pages_do_not_name_payment_provider(self):
        paths = [
            "/",
            "/checkout",
            "/payment/return",
            "/privacy",
            "/terms",
            "/refund-policy",
            "/llms.txt",
        ]
        for path in paths:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(
                    "flutterwave",
                    response.get_data(as_text=True).lower(),
                )

    def test_checkout_validates_email_and_redirects_to_hosted_checkout(self):
        invalid = self.client.post(
            "/checkout", data={"email": "not-an-email"}
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("valid email", invalid.get_data(as_text=True))

        with patch.object(
            app_module.flutterwave,
            "create_checkout",
            return_value="https://checkout.flutterwave.com/v3/hosted/pay/test-link",
        ) as create:
            response = self.client.post(
                "/checkout", data={"email": "buyer@clinic.test"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"],
            "https://checkout.flutterwave.com/v3/hosted/pay/test-link",
        )
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["amount"], 79)
        self.assertEqual(kwargs["currency"], "USD")
        self.assertEqual(kwargs["payment_plan"], "12345")
        self.assertEqual(kwargs["customer_email"], "buyer@clinic.test")
        self.assertTrue(kwargs["tx_ref"].startswith("bv-flw-"))
        self.assertEqual(
            kwargs["redirect_url"],
            "https://vendor.example/payment/return",
        )

    def test_checkout_reports_provider_failure_without_leaking_details(self):
        with patch.object(
            app_module.flutterwave,
            "create_checkout",
            side_effect=flutterwave_billing.FlutterwaveError(
                "secret detail", retryable=True
            ),
        ):
            response = self.client.post(
                "/checkout", data={"email": "buyer@clinic.test"}
            )
        self.assertEqual(response.status_code, 503)
        html = response.get_data(as_text=True)
        self.assertIn("temporarily unavailable", html)
        self.assertNotIn("secret detail", html)
        self.assertNotIn("FLWSECK_TEST-secret", html)
        self.assertNotIn("Flutterwave", html)

    def test_verified_callback_issues_key_logs_in_and_is_idempotent(self):
        tx = self.successful_transaction()
        with patch.object(
            app_module.flutterwave, "verify_transaction", return_value=tx
        ) as verify:
            response = self.client.get(
                "/payment/return",
                query_string={
                    "status": "successful",
                    "tx_ref": "bv-flw-test",
                    "transaction_id": "98765",
                },
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/payment/success")
        verify.assert_called_once_with("FLWSECK_TEST-secret", "98765")
        stored = self.store.get_license("buyer@clinic.test")
        self.assertTrue(self.store.is_active("buyer@clinic.test"))
        self.assertEqual(stored["product_key"], "flutterwave")
        key = stored["license_key"]
        self.assertRegex(key, r"^BV-[A-Z0-9]{5}(?:-[A-Z0-9]{5}){3}$")

        success = self.client.get("/payment/success")
        self.assertEqual(success.status_code, 200)
        success_html = success.get_data(as_text=True)
        self.assertIn(key, success_html)
        self.assertIn("buyer@clinic.test", success_html)
        self.assertIn("noindex,nofollow", success_html)
        self.assertNotIn("Flutterwave", success_html)
        self.assertTrue(self.client.get("/").get_data(as_text=True).count("Run screening") >= 1)

        with patch.object(app_module.flutterwave, "verify_transaction", return_value=tx):
            again = self.client.get(
                "/payment/return",
                query_string={
                    "status": "successful",
                    "tx_ref": "bv-flw-test",
                    "transaction_id": "98765",
                },
            )
        self.assertEqual(again.status_code, 302)
        self.assertEqual(self.store.get_license("buyer@clinic.test")["license_key"], key)

        fresh_client = self.app.test_client()
        login = fresh_client.post(
            "/activate",
            data={"email": "buyer@clinic.test", "license_key": key},
        )
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.headers["Location"], "/")

    def test_callback_rejects_amount_currency_reference_and_status_mismatch(self):
        cases = [
            ("amount", "78.99"),
            ("amount", "not-a-number"),
            ("currency", "NGN"),
            ("tx_ref", "bv-flw-other"),
            ("status", "failed"),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                tx = self.successful_transaction()
                tx[field] = value
                with patch.object(
                    app_module.flutterwave, "verify_transaction", return_value=tx
                ):
                    response = self.client.get(
                        "/payment/flutterwave/callback",
                        query_string={
                            "status": "successful",
                            "tx_ref": "bv-flw-test",
                            "transaction_id": "98765",
                        },
                    )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_callback_rejects_missing_reference_and_unverified_redirect(self):
        failed = self.client.get(
            "/payment/flutterwave/callback",
            query_string={"status": "failed", "tx_ref": "bv-flw-test"},
        )
        self.assertEqual(failed.status_code, 200)
        self.assertIn("Payment was not completed", failed.get_data(as_text=True))
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

        tx = self.successful_transaction()
        with patch.object(app_module.flutterwave, "verify_transaction", return_value=tx):
            missing_ref = self.client.get(
                "/payment/flutterwave/callback",
                query_string={
                    "status": "successful",
                    "transaction_id": "98765",
                },
            )
        self.assertEqual(missing_ref.status_code, 400)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def webhook(self, payload, signature="flw-webhook-hash"):
        headers = {"verif-hash": signature} if signature is not None else {}
        return self.client.post("/flutterwave-webhook", json=payload, headers=headers)

    def test_webhook_fails_closed_and_ignores_unsupported_events(self):
        self.assertEqual(self.webhook({"event": "charge.completed"}, signature=None).status_code, 403)
        self.assertEqual(self.webhook({"event": "charge.completed"}, signature="wrong").status_code, 403)
        unsupported = self.webhook({"event": "something.else", "data": {}})
        self.assertEqual(unsupported.status_code, 200)
        self.assertEqual(unsupported.get_json()["status"], "ignored")

    def test_signed_webhook_verifies_and_activates_idempotently(self):
        payload = {
            "event": "charge.completed",
            "data": {
                "id": 98765,
                "tx_ref": "bv-flw-test",
                "status": "successful",
                "customer": {"email": "buyer@clinic.test"},
            },
        }
        tx = self.successful_transaction()
        with patch.object(
            app_module.flutterwave, "verify_transaction", return_value=tx
        ) as verify:
            first = self.webhook(payload)
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.get_json()["status"], "activated")
            verify.assert_called_once_with("FLWSECK_TEST-secret", 98765)
        self.assertTrue(self.store.is_active("buyer@clinic.test"))
        key = self.store.get_license("buyer@clinic.test")["license_key"]

        with patch.object(app_module.flutterwave, "verify_transaction", return_value=tx):
            duplicate = self.webhook(payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json()["status"], "active")
        self.assertEqual(self.store.get_license("buyer@clinic.test")["license_key"], key)

    def test_webhook_does_not_activate_wrong_amount_or_failed_payment(self):
        bad_tx = self.successful_transaction()
        bad_tx["amount"] = 10
        payload = {
            "event": "charge.completed",
            "data": {"id": 98765, "status": "successful", "tx_ref": "bv-flw-test"},
        }
        with patch.object(
            app_module.flutterwave, "verify_transaction", return_value=bad_tx
        ):
            response = self.webhook(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ignored")
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

        with patch.object(app_module.flutterwave, "verify_transaction") as verify:
            failed = self.webhook(
                {
                    "event": "charge.completed",
                    "data": {"id": 98765, "status": "failed"},
                }
            )
        self.assertEqual(failed.status_code, 200)
        verify.assert_not_called()
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_webhook_verification_outage_asks_flutterwave_to_retry(self):
        payload = {
            "event": "charge.completed",
            "data": {"id": 98765, "status": "successful"},
        }
        with patch.object(
            app_module.flutterwave,
            "verify_transaction",
            side_effect=flutterwave_billing.FlutterwaveError(
                "temporary outage", retryable=True
            ),
        ):
            response = self.webhook(payload)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_subscription_cancelled_revokes_only_flutterwave_access(self):
        self.store.activate("buyer@clinic.test", "BV-AAAAA-BBBBB-CCCCC-DDDDD", "flutterwave")
        payload = {
            "event": "subscription.cancelled",
            "data": {"customer": {"email": "buyer@clinic.test"}},
        }
        response = self.webhook(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "deactivated")
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

        self.store.activate("legacy@clinic.test", "legacy-key", "payhip")
        other = self.webhook(
            {
                "event": "subscription.cancelled",
                "data": {"customer": {"email": "legacy@clinic.test"}},
            }
        )
        self.assertEqual(other.status_code, 200)
        self.assertEqual(other.get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active("legacy@clinic.test"))

    def test_partial_flutterwave_config_disables_checkout(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "partial-licenses.json"),
                "REPORT_DIR": str(self.temp / "partial-reports"),
                "FLUTTERWAVE_PAYMENT_PLAN_ID": "",
            }
        )
        client = application.test_client()
        landing = client.get("/").get_data(as_text=True)
        self.assertIn("Checkout is not connected yet", landing)
        checkout = client.get("/checkout")
        self.assertEqual(checkout.status_code, 503)

    def test_preflight_accepts_complete_flutterwave_configuration(self):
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
        by_item = {check["item"]: check for check in checks}
        self.assertEqual(by_item["Flutterwave checkout"]["status"], "PASS")
        self.assertEqual(by_item["Flutterwave price"]["status"], "PASS")
        self.assertEqual(by_item["Webhook authentication"]["status"], "PASS")
        self.assertNotIn("Payhip checkout URL", by_item)

    def test_preflight_reports_missing_flutterwave_components(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "bad-preflight-licenses.json"),
                "REPORT_DIR": str(self.temp / "bad-preflight-reports"),
                "FLUTTERWAVE_SECRET_KEY": "",
                "FLUTTERWAVE_PAYMENT_PLAN_ID": "",
                "FLUTTERWAVE_WEBHOOK_SECRET": "",
                "FLUTTERWAVE_CURRENCY": "usd1",
                "FLUTTERWAVE_AMOUNT": "0",
            }
        )
        by_item = {
            check["item"]: check
            for check in app_module.production_preflight(application)
        }
        self.assertEqual(by_item["Flutterwave checkout"]["status"], "FAIL")
        self.assertEqual(by_item["Flutterwave price"]["status"], "FAIL")
        self.assertEqual(by_item["Webhook authentication"]["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
