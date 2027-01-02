import hashlib
import hmac
import json
import logging
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

import requests

import app as app_module
import creem_billing

from tests.support import TempDirMixin


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class CreemModuleTests(unittest.TestCase):
    def test_test_mode_checkout_payload_and_live_endpoint(self):
        with patch.object(
            creem_billing.requests,
            "post",
            return_value=FakeResponse(
                200,
                {
                    "id": "ch_test",
                    "checkout_url": "https://checkout.creem.io/ch_test",
                },
            ),
        ) as post:
            link = creem_billing.create_checkout(
                "creem-test-key",
                product_id="prod_test",
                success_url="https://vendor.example/payment/return",
                customer_email="buyer@clinic.test",
                request_id="bv-cr-test",
                test_mode=True,
            )
        self.assertEqual(link, "https://checkout.creem.io/ch_test")
        self.assertEqual(
            post.call_args.args[0],
            "https://test-api.creem.io/v1/checkouts",
        )
        self.assertEqual(
            post.call_args.kwargs["headers"]["x-api-key"],
            "creem-test-key",
        )
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["product_id"], "prod_test")
        self.assertEqual(body["request_id"], "bv-cr-test")
        self.assertEqual(body["customer"]["email"], "buyer@clinic.test")
        self.assertEqual(
            body["success_url"],
            "https://vendor.example/payment/return",
        )
        self.assertEqual(creem_billing.api_base(False), "https://api.creem.io")

    def test_retrieval_and_customer_portal_endpoints(self):
        with patch.object(
            creem_billing.requests,
            "get",
            return_value=FakeResponse(200, {"id": "ch_test", "status": "completed"}),
        ) as get:
            checkout = creem_billing.retrieve_checkout("key", "ch_test")
        self.assertEqual(checkout["id"], "ch_test")
        self.assertEqual(
            get.call_args.args[0],
            "https://api.creem.io/v1/checkouts",
        )
        self.assertEqual(get.call_args.kwargs["params"], {"checkout_id": "ch_test"})

        with patch.object(
            creem_billing.requests,
            "get",
            return_value=FakeResponse(200, {"id": "sub_test", "status": "active"}),
        ) as get:
            subscription = creem_billing.retrieve_subscription("key", "sub_test", test_mode=True)
        self.assertEqual(subscription["id"], "sub_test")
        self.assertEqual(
            get.call_args.args[0],
            "https://test-api.creem.io/v1/subscriptions",
        )
        self.assertEqual(
            get.call_args.kwargs["params"],
            {"subscription_id": "sub_test"},
        )

        with patch.object(
            creem_billing.requests,
            "get",
            return_value=FakeResponse(
                200,
                {"id": "prod_test", "price": 7900, "currency": "USD"},
            ),
        ) as get:
            product = creem_billing.retrieve_product("key", "prod_test")
        self.assertEqual(product["price"], 7900)
        self.assertEqual(
            get.call_args.args[0],
            "https://api.creem.io/v1/products/prod_test",
        )

        with patch.object(
            creem_billing.requests,
            "post",
            return_value=FakeResponse(
                201,
                {"customer_portal_link": "https://creem.io/my-orders/login/test"},
            ),
        ) as post:
            link = creem_billing.generate_customer_billing_link("key", "cust_test")
        self.assertEqual(link, "https://creem.io/my-orders/login/test")
        self.assertEqual(
            post.call_args.args[0],
            "https://api.creem.io/v1/customers/billing",
        )
        self.assertEqual(post.call_args.kwargs["json"], {"customer_id": "cust_test"})

    def test_failure_classification_and_invalid_responses(self):
        for response, retryable in (
            (FakeResponse(503, {}), True),
            (FakeResponse(429, {}), True),
            (FakeResponse(400, {"message": "bad product"}), False),
            (FakeResponse(200, []), False),
        ):
            with self.subTest(status=response.status_code, retryable=retryable):
                with patch.object(creem_billing.requests, "post", return_value=response):
                    with self.assertRaises(creem_billing.CreemError) as raised:
                        creem_billing.create_checkout(
                            "key",
                            product_id="prod_test",
                            success_url="https://vendor.example/return",
                        )
                self.assertEqual(raised.exception.retryable, retryable)

        with patch.object(
            creem_billing.requests,
            "post",
            side_effect=requests.ConnectionError("offline"),
        ):
            with self.assertRaises(creem_billing.CreemError) as raised:
                creem_billing.create_checkout(
                    "key",
                    product_id="prod_test",
                    success_url="https://vendor.example/return",
                )
        self.assertTrue(raised.exception.retryable)

        with patch.object(
            creem_billing.requests,
            "post",
            return_value=FakeResponse(
                200, {"id": "ch_test", "checkout_url": "http://unsafe.test"}
            ),
        ):
            with self.assertRaises(creem_billing.CreemError):
                creem_billing.create_checkout(
                    "key",
                    product_id="prod_test",
                    success_url="https://vendor.example/return",
                )

    def test_webhook_and_redirect_signature_helpers(self):
        raw = b'{"eventType":"subscription.paid","object":{"id":"sub_test"}}'
        expected = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
        self.assertTrue(
            creem_billing.webhook_signature_matches(
                "webhook-secret", raw, expected.upper()
            )
        )
        self.assertFalse(
            creem_billing.webhook_signature_matches(
                "webhook-secret", raw + b" ", expected
            )
        )
        self.assertFalse(creem_billing.webhook_signature_matches("", raw, expected))
        self.assertFalse(creem_billing.webhook_signature_matches("webhook-secret", raw, ""))

        pairs = [
            ("request_id", "bv-cr-test"),
            ("checkout_id", "ch_test"),
            ("order_id", "null"),
            ("customer_id", ""),
            ("subscription_id", "sub_test"),
            ("product_id", "prod_test"),
        ]
        raw_query = urlencode(pairs)
        signed = "|".join(
            f"{key}={value}"
            for key, value in pairs
            if value not in ("", "null")
        )
        signed += "|salt=redirect-api-key"
        signature = hashlib.sha256(signed.encode()).hexdigest()
        self.assertTrue(
            creem_billing.redirect_signature_matches(
                raw_query + "&signature=" + signature,
                "redirect-api-key",
            )
        )
        self.assertFalse(
            creem_billing.redirect_signature_matches(
                raw_query.replace("prod_test", "prod_other") + "&signature=" + signature,
                "redirect-api-key",
            )
        )
        self.assertFalse(
            creem_billing.redirect_signature_matches(
                raw_query + "&signature=" + signature,
                "wrong-key",
            )
        )
        self.assertFalse(creem_billing.redirect_signature_matches(raw_query, "redirect-api-key"))


class CreemAppTests(TempDirMixin, unittest.TestCase):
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
            "FLUTTERWAVE_SECRET_KEY": "",
            "FLUTTERWAVE_WEBHOOK_SECRET": "",
            "FLUTTERWAVE_PAYMENT_PLAN_ID": "",
            "FLUTTERWAVE_CURRENCY": "USD",
            "FLUTTERWAVE_AMOUNT": "",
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

    def subscription(self, **overrides):
        subscription = {
            "id": "sub_test",
            "object": "subscription",
            "product": {"id": "prod_test_unlimited", "price": 7900, "currency": "USD"},
            "customer": {"id": "cust_test", "email": "buyer@clinic.test"},
            "status": "active",
        }
        subscription.update(overrides)
        return subscription

    def checkout(self, **overrides):
        checkout = {
            "id": "ch_test",
            "status": "completed",
            "product": {"id": "prod_test_unlimited"},
            "order": {
                "status": "paid",
                "product": "prod_test_unlimited",
                "amount_paid": 7900,
                "currency": "USD",
            },
            "subscription": "sub_test",
            "customer": {"id": "cust_test", "email": "buyer@clinic.test"},
        }
        checkout.update(overrides)
        return checkout

    @staticmethod
    def signed_query(pairs, api_key="creem-test-key", signature=None):
        raw_query = urlencode(pairs)
        if signature is None:
            signed = "|".join(
                f"{key}={value}"
                for key, value in pairs
                if value not in ("", "null")
            )
            signed += f"|salt={api_key}"
            signature = hashlib.sha256(signed.encode()).hexdigest()
        return raw_query + "&signature=" + signature

    def callback_query(self, **overrides):
        pairs = [
            ("checkout_id", "ch_test"),
            ("order_id", "null"),
            ("customer_id", "cust_test"),
            ("subscription_id", "sub_test"),
            ("product_id", "prod_test_unlimited"),
            ("request_id", "bv-cr-test"),
        ]
        return self.signed_query(
            [(key, overrides.get(key, value)) for key, value in pairs]
        )

    def webhook(self, payload, signature="valid"):
        raw = json.dumps(payload, separators=(",", ":"))
        if signature == "valid":
            signature = hmac.new(
                b"creem-webhook-secret",
                raw.encode(),
                hashlib.sha256,
            ).hexdigest()
        elif signature == "missing":
            signature = ""
        return self.client.post(
            "/creem-webhook",
            data=raw,
            content_type="application/json",
            headers={"creem-signature": signature} if signature else {},
        )

    def test_landing_and_checkout_form_are_provider_neutral(self):
        landing = self.client.get("/")
        html = landing.get_data(as_text=True)
        self.assertEqual(landing.status_code, 200)
        self.assertIn('href="/checkout"', html)
        self.assertIn("https://vendor.example/checkout", html)
        self.assertNotIn("Checkout is not connected yet", html)
        self.assertNotIn("Creem", html)
        self.assertNotIn("creem", html)

        form = self.client.get("/checkout?email=buyer@clinic.test")
        form_html = form.get_data(as_text=True)
        self.assertEqual(form.status_code, 200)
        self.assertIn("Secure checkout", form_html)
        self.assertIn('action="/checkout"', form_html)
        self.assertIn("USD 79.00", form_html)
        self.assertIn('value="buyer@clinic.test"', form_html)
        self.assertNotIn("Creem", form_html)

    def test_checkout_validates_email_and_redirects_to_hosted_checkout(self):
        invalid = self.client.post("/checkout", data={"email": "not-an-email"})
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("valid email", invalid.get_data(as_text=True))

        with patch.object(
            app_module.creem,
            "create_checkout",
            return_value="https://checkout.creem.io/ch_test",
        ) as create:
            response = self.client.post(
                "/checkout", data={"email": "buyer@clinic.test"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "https://checkout.creem.io/ch_test")
        kwargs = create.call_args.kwargs
        self.assertEqual(create.call_args.args, ("creem-test-key",))
        self.assertEqual(kwargs["product_id"], "prod_test_unlimited")
        self.assertEqual(kwargs["customer_email"], "buyer@clinic.test")
        self.assertEqual(kwargs["success_url"], "https://vendor.example/payment/return")
        self.assertTrue(kwargs["request_id"].startswith("bv-cr-"))
        self.assertTrue(kwargs["test_mode"])

    def test_checkout_failure_is_generic_and_does_not_leak_secrets(self):
        with patch.object(
            app_module.creem,
            "create_checkout",
            side_effect=creem_billing.CreemError("secret detail", retryable=True),
        ):
            response = self.client.post(
                "/checkout", data={"email": "buyer@clinic.test"}
            )
        self.assertEqual(response.status_code, 503)
        html = response.get_data(as_text=True)
        self.assertIn("temporarily unavailable", html)
        self.assertNotIn("secret detail", html)
        self.assertNotIn("creem-test-key", html)
        self.assertNotIn("Creem", html)

    def test_verified_callback_activates_and_signs_in_idempotently(self):
        checkout = self.checkout()
        subscription = self.subscription()
        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            return_value=checkout,
        ) as get_checkout, patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=subscription,
        ) as get_subscription:
            response = self.client.get("/payment/return?" + self.callback_query())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/payment/success")
        get_checkout.assert_called_once_with(
            "creem-test-key", "ch_test", test_mode=True
        )
        get_subscription.assert_called_once_with(
            "creem-test-key", "sub_test", test_mode=True
        )
        self.assertTrue(self.store.is_active("buyer@clinic.test"))
        stored = self.store.get_license("buyer@clinic.test")
        self.assertEqual(stored["product_key"], "creem:sub_test")
        key = stored["license_key"]
        self.assertRegex(key, r"^BV-[A-Z0-9]{5}(?:-[A-Z0-9]{5}){3}$")

        success = self.client.get("/payment/success")
        success_html = success.get_data(as_text=True)
        self.assertEqual(success.status_code, 200)
        self.assertIn(key, success_html)
        self.assertIn("buyer@clinic.test", success_html)
        self.assertIn('href="/billing/portal"', success_html)
        self.assertIn("noindex,nofollow", success_html)
        self.assertNotIn("Creem", success_html)

        with patch.object(
            app_module.creem, "retrieve_checkout", return_value=checkout
        ), patch.object(
            app_module.creem, "retrieve_subscription", return_value=subscription
        ):
            again = self.client.get("/payment/return?" + self.callback_query())
        self.assertEqual(again.status_code, 302)
        self.assertEqual(self.store.get_license("buyer@clinic.test")["license_key"], key)

        fresh_client = self.app.test_client()
        login = fresh_client.post(
            "/activate",
            data={"email": "buyer@clinic.test", "license_key": key},
        )
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.headers["Location"], "/")

    def test_callback_rejects_bad_signature_product_and_inactive_state(self):
        wrong_sig = self.client.get(
            "/payment/return?" + self.signed_query(
                [
                    ("checkout_id", "ch_test"),
                    ("product_id", "prod_test_unlimited"),
                ],
                signature="bad",
            )
        )
        self.assertEqual(wrong_sig.status_code, 400)

        wrong_signed_product = self.client.get(
            "/payment/return?" + self.callback_query(product_id="prod_other")
        )
        self.assertEqual(wrong_signed_product.status_code, 400)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            return_value=self.checkout(product={"id": "prod_other"}),
        ), patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(),
        ):
            wrong_product = self.client.get("/payment/return?" + self.callback_query())
        self.assertEqual(wrong_product.status_code, 400)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            return_value=self.checkout(),
        ), patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(status="canceled"),
        ):
            inactive = self.client.get("/payment/return?" + self.callback_query())
        self.assertEqual(inactive.status_code, 400)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_callback_verification_outage_does_not_activate(self):
        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            side_effect=creem_billing.CreemError("temporary outage", retryable=True),
        ):
            response = self.client.get("/payment/return?" + self.callback_query())
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_customer_portal_link_requires_creem_purchase_session(self):
        self.assertEqual(self.client.get("/billing/portal").status_code, 302)
        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            return_value=self.checkout(),
        ), patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(),
        ):
            self.client.get("/payment/return?" + self.callback_query())
        with patch.object(
            app_module.creem,
            "generate_customer_billing_link",
            return_value="https://creem.io/my-orders/login/test",
        ) as generate:
            portal = self.client.get("/billing/portal")
        self.assertEqual(portal.status_code, 302)
        self.assertEqual(
            portal.headers["Location"],
            "https://creem.io/my-orders/login/test",
        )
        generate.assert_called_once_with(
            "creem-test-key", "cust_test", test_mode=True
        )

    def test_webhook_fails_closed_and_ignores_unsupported_events(self):
        payload = {"eventType": "something.else", "object": {}}
        self.assertEqual(self.webhook(payload, signature="missing").status_code, 403)
        self.assertEqual(self.webhook(payload, signature="wrong").status_code, 403)
        unsupported = self.webhook(payload)
        self.assertEqual(unsupported.status_code, 200)
        self.assertEqual(unsupported.get_json()["status"], "ignored")

    def test_signed_subscription_paid_webhook_activates_idempotently(self):
        payload = {
            "id": "evt_paid",
            "eventType": "subscription.paid",
            "object": {
                "id": "sub_test",
                "customer": {"id": "cust_test", "email": "buyer@clinic.test"},
                "product": {"id": "prod_test_unlimited"},
                "status": "active",
            },
        }
        with patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(),
        ) as get_subscription:
            first = self.webhook(payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.get_json()["status"], "activated")
        get_subscription.assert_called_once_with(
            "creem-test-key", "sub_test", test_mode=True
        )
        self.assertTrue(self.store.is_active("buyer@clinic.test"))
        stored = self.store.get_license("buyer@clinic.test")
        key = stored["license_key"]
        self.assertEqual(stored["product_key"], "creem:sub_test")

        with patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(),
        ):
            duplicate = self.webhook(payload)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json()["status"], "active")
        self.assertEqual(self.store.get_license("buyer@clinic.test")["license_key"], key)

    def test_signed_checkout_completed_webhook_activates(self):
        payload = {"eventType": "checkout.completed", "object": {"id": "ch_test"}}
        with patch.object(
            app_module.creem,
            "retrieve_checkout",
            return_value=self.checkout(),
        ), patch.object(
            app_module.creem,
            "retrieve_subscription",
            return_value=self.subscription(),
        ):
            response = self.webhook(payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "activated")
        self.assertTrue(self.store.is_active("buyer@clinic.test"))

    def test_webhook_ignores_unpaid_or_wrong_product_subscriptions(self):
        payload = {
            "eventType": "subscription.paid",
            "object": {"id": "sub_test"},
        }
        for subscription in (
            self.subscription(status="canceled"),
            self.subscription(product={"id": "prod_other"}),
        ):
            with self.subTest(status=subscription["status"], product=subscription["product"]):
                with patch.object(
                    app_module.creem,
                    "retrieve_subscription",
                    return_value=subscription,
                ):
                    response = self.webhook(payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["status"], "ignored")
                self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_webhook_verification_outage_asks_creem_to_retry(self):
        payload = {
            "eventType": "subscription.paid",
            "object": {"id": "sub_test"},
        }
        with patch.object(
            app_module.creem,
            "retrieve_subscription",
            side_effect=creem_billing.CreemError("temporary outage", retryable=True),
        ):
            response = self.webhook(payload)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(self.store.is_active("buyer@clinic.test"))

    def test_cancellation_events_revoke_only_the_matching_subscription(self):
        for index, event in enumerate(
            ("subscription.canceled", "subscription.paused", "subscription.expired")
        ):
            email = f"cancel-{index}@clinic.test"
            subscription_id = f"sub_cancel_{index}"
            self.store.activate(email, f"key-{index}", f"creem:{subscription_id}")
            payload = {
                "eventType": event,
                "object": {
                    "id": subscription_id,
                    "product": {"id": "prod_test_unlimited"},
                    "customer": {"id": "cust_test", "email": email},
                    "status": "canceled",
                },
            }
            with self.subTest(event=event):
                response = self.webhook(payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["status"], "deactivated")
                self.assertFalse(self.store.is_active(email))

        self.store.activate("buyer@clinic.test", "new-key", "creem:sub_new")
        stale = {
            "eventType": "subscription.canceled",
            "object": {
                "id": "sub_old",
                "product": {"id": "prod_test_unlimited"},
                "customer": {"email": "buyer@clinic.test"},
                "status": "canceled",
            },
        }
        stale_response = self.webhook(stale)
        self.assertEqual(stale_response.get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active("buyer@clinic.test"))

        scheduled = {
            "eventType": "subscription.scheduled_cancel",
            "object": {
                "id": "sub_new",
                "product": {"id": "prod_test_unlimited"},
                "customer": {"email": "buyer@clinic.test"},
                "status": "scheduled_cancel",
            },
        }
        self.assertEqual(self.webhook(scheduled).get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active("buyer@clinic.test"))

        self.store.activate("legacy@clinic.test", "legacy-key", "payhip")
        other_provider = {
            "eventType": "subscription.canceled",
            "object": {
                "id": "sub_legacy",
                "product": {"id": "prod_test_unlimited"},
                "customer": {"email": "legacy@clinic.test"},
                "status": "canceled",
            },
        }
        self.assertEqual(self.webhook(other_provider).get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active("legacy@clinic.test"))

    def test_partial_refund_keeps_access_and_full_refund_or_dispute_revokes(self):
        def billing_event(event, email, subscription_id, refund_amount=7900):
            return {
                "eventType": event,
                "object": {
                    "status": "succeeded",
                    "refund_amount": refund_amount,
                    "refund_currency": "USD",
                    "transaction": {
                        "amount_paid": 7900,
                        "currency": "USD",
                        "subscription": subscription_id,
                        "status": "refunded" if event == "refund.created" else "chargeback",
                    },
                    "subscription": {
                        "id": subscription_id,
                        "product": {"id": "prod_test_unlimited"},
                        "customer": {"email": email},
                    },
                    "customer": {"email": email},
                },
            }

        email = "refund@clinic.test"
        self.store.activate(email, "refund-key", "creem:sub_refund")
        partial = self.webhook(
            billing_event("refund.created", email, "sub_refund", refund_amount=2000)
        )
        self.assertEqual(partial.status_code, 200)
        self.assertEqual(partial.get_json()["status"], "ignored")
        self.assertTrue(self.store.is_active(email))

        full = self.webhook(billing_event("refund.created", email, "sub_refund"))
        self.assertEqual(full.status_code, 200)
        self.assertEqual(full.get_json()["status"], "deactivated")
        self.assertFalse(self.store.is_active(email))

        dispute_email = "dispute@clinic.test"
        self.store.activate(dispute_email, "dispute-key", "creem:sub_dispute")
        dispute = self.webhook(
            billing_event("dispute.created", dispute_email, "sub_dispute")
        )
        self.assertEqual(dispute.status_code, 200)
        self.assertEqual(dispute.get_json()["status"], "deactivated")
        self.assertFalse(self.store.is_active(dispute_email))

    def test_partial_creem_configuration_disables_checkout(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "partial-licenses.json"),
                "REPORT_DIR": str(self.temp / "partial-reports"),
                "CREEM_WEBHOOK_SECRET": "",
            }
        )
        client = application.test_client()
        landing = client.get("/").get_data(as_text=True)
        self.assertIn("Checkout is not connected yet", landing)
        checkout = client.get("/checkout")
        self.assertEqual(checkout.status_code, 503)

    def test_preflight_accepts_complete_live_creem_configuration(self):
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
                "CREEM_TEST_MODE": False,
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
        self.assertEqual(by_item["Creem checkout"]["status"], "PASS")
        self.assertEqual(by_item["Creem price"]["status"], "PASS")
        self.assertEqual(by_item["Creem environment"]["status"], "PASS")
        self.assertEqual(by_item["Webhook authentication"]["status"], "PASS")
        self.assertNotIn("Payhip checkout URL", by_item)

    def test_preflight_reports_missing_creem_configuration_and_test_mode(self):
        application = app_module.create_app(
            {
                **self.config,
                "LICENSE_FILE": str(self.temp / "bad-preflight-licenses.json"),
                "REPORT_DIR": str(self.temp / "bad-preflight-reports"),
                "CREEM_API_KEY": "",
                "CREEM_WEBHOOK_SECRET": "",
                "CREEM_PRODUCT_ID": "",
                "CREEM_CURRENCY": "usd1",
                "MONTHLY_PRICE_USD": 0,
                "CREEM_TEST_MODE": True,
            }
        )
        by_item = {
            check["item"]: check
            for check in app_module.production_preflight(application)
        }
        self.assertEqual(by_item["Creem checkout"]["status"], "FAIL")
        self.assertEqual(by_item["Creem price"]["status"], "FAIL")
        self.assertEqual(by_item["Webhook authentication"]["status"], "FAIL")
        self.assertEqual(by_item["Creem environment"]["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
