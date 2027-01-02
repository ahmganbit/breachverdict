import argparse
import hashlib
import hmac
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import escape as html_escape
from pathlib import Path
from urllib.parse import urlencode
from xml.sax.saxutils import escape as xml_escape

import requests
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.exceptions import NotFound
from werkzeug.middleware.proxy_fix import ProxyFix

from breach_data import BreachDataError, HHSBreachData
import creem_billing as creem
import flutterwave_billing as flutterwave
from license_store import (
    EMAIL_PATTERN,
    LicenseStoreError,
    create_license_store,
)
from pdf_generator import DEFAULT_REPORT_DIR, generate_pdf
from scanner import VENDOR_TYPES, VendorRiskScanner
import vendor_pages as vendor_catalog


PAYHIP_LICENSE_VERIFY_URL = "https://payhip.com/api/v2/license/verify"
MAX_REPORT_NAME_LENGTH = 180
BASE_DIR = Path(__file__).resolve().parent
DOCS_DIR = BASE_DIR / "docs"

FAQ_ITEMS = [
    {
        "question": "Where does the breach data come from?",
        "answer": (
            "The scanner uses a local snapshot of the official HHS Office for Civil "
            "Rights (OCR) Breach Portal, covering published reports affecting 500 or "
            "more individuals. The report count, latest report date, and snapshot "
            "retrieval date are shown on the home page."
        ),
    },
    {
        "question": "Is this legal advice or a HIPAA compliance determination?",
        "answer": (
            "No. It is a vendor due-diligence screening aid based on public breach "
            "reports and the vendor category you choose. It is not legal advice, a "
            "security assessment, or a determination that a vendor is or is not "
            "HIPAA compliant."
        ),
    },
    {
        "question": "Can I try it before subscribing?",
        "answer": (
            "Yes. The landing page includes a free preview that shows the risk level, "
            "screening score, matching-report count, latest report date, and total "
            "individuals reported affected. A full sample PDF is also available. "
            "Named entities, full evidence, next actions, unlimited scans, and PDF "
            "export require the paid subscription."
        ),
    },
    {
        "question": "What does the paid plan include?",
        "answer": (
            "The subscription unlocks unlimited full vendor screens, the named "
            "entities and report details behind each result, risk factors, a suggested "
            "next-action checklist, and downloadable PDF reports. The current monthly "
            "price is shown in the pricing section."
        ),
    },
    {
        "question": "What information should I enter?",
        "answer": (
            "Enter vendor or organization names and select a vendor category. Do not "
            "enter protected health information (PHI), patient names, medical record "
            "numbers, or other patient data."
        ),
    },
]


class PayhipUnavailable(RuntimeError):
    """Raised when a configured live Payhip check cannot be completed."""


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    value = os.environ.get(name)
    try:
        parsed = int(value) if value not in (None, "") else default
    except ValueError:
        return default
    return max(minimum, parsed)


def _normalize_email(value) -> str:
    return (value or "").strip().lower()


def _extract_webhook_email(payload: dict) -> str:
    candidates = [payload.get("email"), payload.get("customer_email")]
    customer = payload.get("customer")
    if isinstance(customer, dict):
        candidates.append(customer.get("email"))
    return next(
        (_normalize_email(value) for value in candidates if isinstance(value, str) and value.strip()),
        "",
    )


def _extract_license_key(payload: dict) -> str:
    candidates = [payload.get("license_key")]
    items = payload.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                candidates.append(item.get("license_key"))
    return next(
        (value.strip() for value in candidates if isinstance(value, str) and value.strip()),
        "",
    )


def _extract_product_key(payload: dict) -> str:
    candidates = [payload.get("product_key"), payload.get("product_link")]
    items = payload.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                candidates.extend([item.get("product_key"), item.get("product_link")])
    return next(
        (value.strip() for value in candidates if isinstance(value, str) and value.strip()),
        "",
    )


def _configured_url(value: str) -> str:
    value = (value or "").strip()
    return value if re.match(r"^https?://", value, flags=re.IGNORECASE) else ""


def create_app(config=None, scanner=None, license_store=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", ""),
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=_env_flag("COOKIE_SECURE"),
        PAYHIP_API_KEY=os.environ.get("PAYHIP_API_KEY", ""),
        PAYHIP_PRODUCT_SECRET_KEY=os.environ.get("PAYHIP_PRODUCT_SECRET_KEY", ""),
        PAYHIP_PRODUCT_LINK=os.environ.get("PAYHIP_PRODUCT_LINK", ""),
        PAYHIP_CHECKOUT_URL=os.environ.get("PAYHIP_CHECKOUT_URL", ""),
        FLUTTERWAVE_SECRET_KEY=os.environ.get("FLUTTERWAVE_SECRET_KEY", ""),
        FLUTTERWAVE_WEBHOOK_SECRET=os.environ.get("FLUTTERWAVE_WEBHOOK_SECRET", ""),
        FLUTTERWAVE_PAYMENT_PLAN_ID=os.environ.get("FLUTTERWAVE_PAYMENT_PLAN_ID", ""),
        FLUTTERWAVE_CURRENCY=(os.environ.get("FLUTTERWAVE_CURRENCY") or "USD").strip().upper(),
        FLUTTERWAVE_AMOUNT=os.environ.get("FLUTTERWAVE_AMOUNT", ""),
        CREEM_API_KEY=os.environ.get("CREEM_API_KEY", ""),
        CREEM_WEBHOOK_SECRET=os.environ.get("CREEM_WEBHOOK_SECRET", ""),
        CREEM_PRODUCT_ID=os.environ.get("CREEM_PRODUCT_ID", ""),
        CREEM_CURRENCY=(os.environ.get("CREEM_CURRENCY") or "USD").strip().upper(),
        CREEM_TEST_MODE=_env_flag("CREEM_TEST_MODE"),
        BILLING_PROVIDER=(os.environ.get("BILLING_PROVIDER") or "").strip().lower(),
        WEBHOOK_SECRET=os.environ.get("WEBHOOK_SECRET", ""),
        RESEND_API_KEY=os.environ.get("RESEND_API_KEY", ""),
        FROM_EMAIL=os.environ.get("FROM_EMAIL", ""),
        SUPPORT_EMAIL=os.environ.get("SUPPORT_EMAIL", ""),
        REPORT_DIR=os.environ.get("REPORT_DIR") or str(DEFAULT_REPORT_DIR),
        LICENSE_FILE=None,
        DATABASE_URL=os.environ.get("DATABASE_URL", ""),
        HHS_DATA_FILE=None,
        HHS_METADATA_FILE=None,
        HHS_AUTO_REFRESH_DAYS=_env_int("HHS_AUTO_REFRESH_DAYS", 30),
        HHS_REFRESH_RETRY_MINUTES=_env_int("HHS_REFRESH_RETRY_MINUTES", 60),
        PUBLIC_PREVIEW_LIMIT=_env_int("PUBLIC_PREVIEW_LIMIT", 3),
        PREVIEW_EMAIL_LIMIT=_env_int("PREVIEW_EMAIL_LIMIT", 3),
        LEGAL_ENTITY_NAME=os.environ.get("LEGAL_ENTITY_NAME", ""),
        BRAND_NAME=os.environ.get("BRAND_NAME", "BreachVerdict"),
        SITE_URL=os.environ.get("SITE_URL", ""),
        MONTHLY_PRICE_USD=_env_int("MONTHLY_PRICE_USD", 79, 1),
        TRUST_PROXY=_env_flag("TRUST_PROXY"),
    )
    if config:
        app.config.update(config)
    app.config["FLUTTERWAVE_CURRENCY"] = (
        (app.config.get("FLUTTERWAVE_CURRENCY") or "USD").strip().upper() or "USD"
    )
    app.config["CREEM_CURRENCY"] = (
        (app.config.get("CREEM_CURRENCY") or "USD").strip().upper() or "USD"
    )
    brand_name = (app.config.get("BRAND_NAME") or "BreachVerdict").strip()
    app.config["BRAND_NAME"] = brand_name or "BreachVerdict"
    secret_key_was_configured = bool(app.config["SECRET_KEY"])
    if not secret_key_was_configured:
        app.config["SECRET_KEY"] = secrets.token_hex(32)
        app.logger.warning(
            "SECRET_KEY is not set; using an ephemeral key. Sessions will reset on restart."
        )
    app.config["SECRET_KEY_EPHEMERAL"] = not secret_key_was_configured

    report_dir = Path(app.config["REPORT_DIR"]).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    app.config["REPORT_DIR"] = str(report_dir)

    if scanner is None:
        scanner = VendorRiskScanner(
            HHSBreachData(
                data_file=app.config.get("HHS_DATA_FILE"),
                metadata_file=app.config.get("HHS_METADATA_FILE"),
            )
        )
    if license_store is None:
        try:
            license_store = create_license_store(
                app.config.get("DATABASE_URL"), app.config.get("LICENSE_FILE")
            )
        except LicenseStoreError:
            app.logger.exception("Could not initialize the license store")
            raise
        if (
            os.environ.get("RENDER")
            and not (app.config.get("DATABASE_URL") or "").strip()
            and getattr(license_store, "backend", "") == "json"
        ):
            app.logger.warning(
                "DATABASE_URL is not set on Render; license state is stored in an "
                "ephemeral JSON file and will reset on redeploy."
            )
    app.extensions["scanner"] = scanner
    app.extensions["license_store"] = license_store

    def snapshot_metadata():
        try:
            return scanner.breach_db.get_metadata()
        except BreachDataError:
            return None

    def maybe_schedule_snapshot_refresh() -> bool:
        """Request a background HHS refresh when the snapshot is stale."""
        max_age_days = int(app.config.get("HHS_AUTO_REFRESH_DAYS") or 0)
        if max_age_days <= 0:
            return False
        refresh_in_background = getattr(
            scanner.breach_db, "refresh_in_background", None
        )
        if not callable(refresh_in_background):
            return False
        try:
            return bool(
                refresh_in_background(
                    max_age_days,
                    retry_after_minutes=int(
                        app.config.get("HHS_REFRESH_RETRY_MINUTES") or 0
                    ),
                )
            )
        except Exception:
            app.logger.exception("Could not schedule an automatic HHS refresh")
            return False

    def site_base_url() -> str:
        configured = _configured_url(app.config.get("SITE_URL"))
        if configured:
            return configured.rstrip("/")
        return request.url_root.rstrip("/")

    def flutterwave_configured() -> bool:
        return all(
            str(app.config.get(name) or "").strip()
            for name in (
                "FLUTTERWAVE_SECRET_KEY",
                "FLUTTERWAVE_WEBHOOK_SECRET",
                "FLUTTERWAVE_PAYMENT_PLAN_ID",
            )
        )

    def creem_configured() -> bool:
        return all(
            str(app.config.get(name) or "").strip()
            for name in (
                "CREEM_API_KEY",
                "CREEM_WEBHOOK_SECRET",
                "CREEM_PRODUCT_ID",
            )
        )

    def billing_provider_name() -> str:
        configured = str(app.config.get("BILLING_PROVIDER") or "").strip().lower()
        if configured:
            return configured
        if any(
            str(app.config.get(name) or "").strip()
            for name in (
                "CREEM_API_KEY",
                "CREEM_WEBHOOK_SECRET",
                "CREEM_PRODUCT_ID",
            )
        ):
            return "creem"
        if any(
            str(app.config.get(name) or "").strip()
            for name in (
                "FLUTTERWAVE_SECRET_KEY",
                "FLUTTERWAVE_WEBHOOK_SECRET",
                "FLUTTERWAVE_PAYMENT_PLAN_ID",
            )
        ):
            return "flutterwave"
        return "payhip"

    def flutterwave_amount():
        raw = app.config.get("FLUTTERWAVE_AMOUNT")
        if raw in (None, ""):
            raw = app.config.get("MONTHLY_PRICE_USD") or 79
        try:
            amount = float(str(raw))
        except (TypeError, ValueError):
            amount = float(app.config.get("MONTHLY_PRICE_USD") or 79)
        if amount <= 0:
            amount = float(app.config.get("MONTHLY_PRICE_USD") or 79)
        return int(amount) if amount.is_integer() else amount

    def active_checkout_url() -> str:
        if billing_provider_name() == "creem":
            return url_for("checkout") if creem_configured() else ""
        if billing_provider_name() == "flutterwave":
            return url_for("checkout") if flutterwave_configured() else ""
        return _configured_url(app.config.get("PAYHIP_CHECKOUT_URL"))

    def build_structured_data() -> dict:
        base = site_base_url()
        brand = app.config["BRAND_NAME"]
        checkout_target = active_checkout_url()
        if checkout_target.startswith("/"):
            checkout_target = base + checkout_target
        description = (
            "HHS OCR breach-history screening for healthcare vendor due diligence. "
            "Run a free headline preview, then subscribe for full evidence, next "
            "actions, and PDF reports."
        )
        graph = [
            {
                "@type": "Organization",
                "@id": f"{base}/#organization",
                "name": brand,
                "url": base,
                "logo": f"{base}/static/logo-mark.png",
                "description": description,
            },
            {
                "@type": "WebSite",
                "@id": f"{base}/#website",
                "url": base,
                "name": brand,
                "publisher": {"@id": f"{base}/#organization"},
                "inLanguage": "en-US",
            },
            {
                "@type": "SoftwareApplication",
                "@id": f"{base}/#software",
                "name": brand,
                "url": base,
                "image": f"{base}/static/og-image.png",
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Web",
                "description": description,
                "publisher": {"@id": f"{base}/#organization"},
                "featureList": [
                    "Free headline preview of HHS OCR breach-report matches",
                    "Risk screening score with category and breach-report factors",
                    "Named matching entities and report evidence in the paid plan",
                    "Suggested vendor due-diligence next actions",
                    "Downloadable PDF screening reports",
                ],
                "offers": {
                    "@type": "Offer",
                    "url": checkout_target or base,
                    "price": int(app.config["MONTHLY_PRICE_USD"]),
                    "priceCurrency": "USD",
                    "priceSpecification": {
                        "@type": "UnitPriceSpecification",
                        "price": int(app.config["MONTHLY_PRICE_USD"]),
                        "priceCurrency": "USD",
                        "billingDuration": "P1M",
                    },
                },
            },
            {
                "@type": "FAQPage",
                "@id": f"{base}/#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": item["question"],
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": item["answer"],
                        },
                    }
                    for item in FAQ_ITEMS
                ],
            },
        ]
        return {"@context": "https://schema.org", "@graph": graph}

    def verify_payhip_license(email: str, license_key: str) -> bool:
        """Verify with Payhip when configured, otherwise against the local store."""
        email = _normalize_email(email)
        license_key = license_key.strip()
        if not EMAIL_PATTERN.match(email) or not license_key:
            return False

        product_secret = app.config.get("PAYHIP_PRODUCT_SECRET_KEY")
        if product_secret:
            try:
                response = requests.get(
                    PAYHIP_LICENSE_VERIFY_URL,
                    params={"license_key": license_key},
                    headers={"product-secret-key": product_secret},
                    timeout=10,
                )
            except requests.RequestException as exc:
                app.logger.error("Payhip license verification failed: %s", exc)
                raise PayhipUnavailable(
                    "Could not reach the license service. Please try again."
                ) from exc
            if response.status_code in {401, 403}:
                app.logger.error(
                    "Payhip rejected the configured product secret key (HTTP %s).",
                    response.status_code,
                )
                raise PayhipUnavailable(
                    "License verification is temporarily unavailable. Please try again later."
                )
            if response.status_code >= 500 or response.status_code == 429:
                raise PayhipUnavailable(
                    "Could not reach the license service. Please try again."
                )
            if response.status_code != 200:
                return False
            try:
                data = response.json().get("data")
            except (ValueError, AttributeError):
                return False
            if not isinstance(data, dict) or not data.get("enabled"):
                return False
            if _normalize_email(data.get("buyer_email")) != email:
                return False
            expected_product = (app.config.get("PAYHIP_PRODUCT_LINK") or "").strip()
            returned_product = (data.get("product_link") or "").strip()
            if expected_product and returned_product.casefold() != expected_product.casefold():
                return False
            stored = license_store.get_license(email)
            if (
                stored.get("status") == "cancelled"
                and stored.get("license_key") == license_key
            ):
                app.logger.info(
                    "Refusing live reactivation for a locally cancelled license; "
                    "reactivation requires a new license key or a verified Payhip webhook."
                )
                return False
            if not license_store.activate(
                email, license_key, data.get("product_link")
            ):
                return False
            return True

        stored = license_store.get_license(email)
        stored_key = stored.get("license_key") or ""
        return bool(
            license_store.is_active(email)
            and stored_key
            and hmac.compare_digest(stored_key, license_key)
        )

    def webhook_authorized(payload: dict) -> bool:
        expected_secret = app.config.get("WEBHOOK_SECRET")
        supplied_secret = request.args.get("secret", "")
        if (
            expected_secret
            and supplied_secret
            and hmac.compare_digest(expected_secret, supplied_secret)
        ):
            return True

        api_key = app.config.get("PAYHIP_API_KEY")
        signature = payload.get("signature")
        if api_key and isinstance(signature, str):
            expected_signature = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
            return hmac.compare_digest(signature.lower(), expected_signature)
        return False

    def send_email(
        to: str,
        subject: str,
        html: str,
        *,
        bcc=None,
        reply_to=None,
    ) -> bool:
        resend_key = app.config.get("RESEND_API_KEY")
        if not resend_key:
            app.logger.info("[EMAIL SIMULATED] To: %s | Subject: %s", to, subject)
            return False
        try:
            import resend

            resend.api_key = resend_key
            payload = {
                "from": app.config.get("FROM_EMAIL")
                or f"{app.config['BRAND_NAME']} <noreply@yourdomain.com>",
                "to": to,
                "subject": subject,
                "html": (
                    '<div style="font-family:system-ui;max-width:600px">'
                    f"{html}</div>"
                ),
            }
            if bcc:
                payload["bcc"] = bcc
            if reply_to:
                payload["reply_to"] = reply_to
            result = resend.Emails.send(payload)
            result_id = (
                result.get("id") if isinstance(result, dict) else getattr(result, "id", None)
            )
            return bool(result_id)
        except Exception:
            app.logger.exception("Email delivery failed for subject '%s'", subject)
            return False

    def send_preview_result_email(email: str, preview: dict) -> bool:
        brand = html_escape(app.config["BRAND_NAME"])
        vendor = html_escape(preview["vendor_name"])
        vendor_type = html_escape(preview.get("vendor_type_label") or "Other")
        risk_level = html_escape(str(preview.get("risk_level") or ""))
        latest = html_escape(str(preview.get("latest_breach") or "Not recorded"))
        data_as_of = html_escape(
            str(preview.get("data_as_of") or "")[:10] or "current snapshot"
        )
        score = int(preview.get("risk_score") or 0)
        report_count = int(preview.get("breach_count") or 0)
        individuals = int(preview.get("individuals_affected") or 0)
        checkout_target = active_checkout_url()
        if checkout_target.startswith("/"):
            checkout_target = site_base_url() + checkout_target
        checkout_target = html_escape(checkout_target)
        sample_url = html_escape(site_base_url() + url_for("sample_report"))
        if preview.get("breach_found"):
            finding = (
                "<table role=\"presentation\" style=\"width:100%;border-collapse:collapse;margin:18px 0\">"
                f'<tr><td style="padding:8px 0;color:#475569">Screening score</td><td style="text-align:right;font-weight:700">{score}/100</td></tr>'
                f'<tr><td style="padding:8px 0;color:#475569">Matching HHS reports</td><td style="text-align:right;font-weight:700">{report_count:,}</td></tr>'
                f'<tr><td style="padding:8px 0;color:#475569">Latest matching report</td><td style="text-align:right;font-weight:700">{latest}</td></tr>'
                f'<tr><td style="padding:8px 0;color:#475569">Individuals reported affected</td><td style="text-align:right;font-weight:700">{individuals:,}</td></tr>'
                "</table>"
                "<p>Name matching is broad. Confirm the exact legal entity and review the underlying reports before relying on a result.</p>"
            )
        else:
            finding = (
                "<p><strong>No matching reports were found in the current HHS OCR snapshot.</strong></p>"
                "<p>A missing report does not prove that a vendor is secure or compliant. Continue your independent due diligence.</p>"
            )
        upgrade = ""
        if checkout_target:
            upgrade = (
                '<p style="margin:24px 0"><a href="'
                f'{checkout_target}" style="display:inline-block;padding:12px 18px;border-radius:8px;background:#0891b2;color:#ffffff;text-decoration:none;font-weight:700">'
                "Unlock the full vendor report</a></p>"
                f"<p>Unlimited full scans, named entities, report evidence, risk factors, "
                f"next actions, and PDF downloads are available for ${int(app.config['MONTHLY_PRICE_USD'])}/month. Cancel anytime.</p>"
            )
        checklist = (
            "<h3 style=\"margin-top:26px\">Vendor due-diligence checklist</h3>"
            "<ol>"
            "<li>Confirm the vendor's exact legal entity and ownership.</li>"
            "<li>Define the service scope and whether the vendor handles PHI.</li>"
            "<li>Confirm the current Business Associate Agreement covers this service.</li>"
            "<li>Request a SOC 2 Type II or independent security assessment.</li>"
            "<li>Verify encryption in transit and at rest.</li>"
            "<li>Review access controls, MFA, and incident-response procedures.</li>"
            "<li>Ask how past incidents and breach notifications were handled.</li>"
            "<li>Record your decision, evidence, and review date in the vendor file.</li>"
            "</ol>"
        )
        body = (
            "<p>Here is the free screening preview you requested for "
            f"<strong>{vendor}</strong> ({vendor_type}).</p>"
            f"<p><strong>Risk level: {risk_level}</strong></p>"
            f"{finding}"
            f'<p style="color:#475569;font-size:13px">Snapshot retrieved {data_as_of}. '
            "This is a screening aid based on public HHS OCR data, not legal advice, "
            "a security assessment, or a HIPAA compliance determination.</p>"
            f"{upgrade}"
            f'<p><a href="{sample_url}">See a full sample report (PDF)</a></p>'
            f"{checklist}"
            "<p>You received this email because you requested a free preview at "
            f'<a href="{html_escape(site_base_url())}">{brand}</a>.</p>'
        )
        support_email = (app.config.get("SUPPORT_EMAIL") or "").strip()
        owner_copy = (
            support_email
            if EMAIL_PATTERN.match(support_email)
            and support_email.lower() != email.lower()
            else None
        )
        return send_email(
            email,
            f"Your {app.config['BRAND_NAME']} screening preview: {preview['vendor_name']}",
            body,
            bcc=owner_copy,
            reply_to=owner_copy,
        )

    def send_welcome_email(email: str, license_key: str) -> None:
        safe_key = html_escape(license_key)
        brand = html_escape(app.config["BRAND_NAME"])
        send_email(
            email,
            f"Your {brand} License",
            (
                "<p>Hi,</p>"
                "<p>Your subscription is active. Your license key:</p>"
                '<p style="font-family:monospace;font-size:20px;color:#0891b2">'
                f"{safe_key}</p>"
                f"<p>Go to {brand}, enter your email and license key, "
                "and start scanning.</p>"
            ),
        )

    def send_cancel_email(email: str) -> None:
        brand = html_escape(app.config["BRAND_NAME"])
        send_email(
            email,
            f"Your {brand} Access Has Ended",
            (
                "<p>Hi,</p><p>Your subscription has been cancelled.</p>"
                "<p>You can reactivate anytime by starting a new subscription.</p>"
            ),
        )

    _billing_license_lock = threading.Lock()

    def _generate_license_key() -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        groups = [
            "".join(secrets.choice(alphabet) for _ in range(5))
            for _ in range(4)
        ]
        return "BV-" + "-".join(groups)

    def issue_flutterwave_license(email: str):
        """Create or retain the active license for a verified Flutterwave payer.

        Returns ``(license_key, newly_activated)``. A renewal reuses the existing
        key; a fresh or previously cancelled account receives a new key.
        """
        normalized = _normalize_email(email)
        if not EMAIL_PATTERN.match(normalized):
            raise ValueError("A valid customer email is required.")
        with _billing_license_lock:
            existing = license_store.get_license(normalized)
            already_active = (
                existing.get("status") == "active"
                and bool((existing.get("license_key") or "").strip())
            )
            key = (
                existing.get("license_key").strip()
                if already_active
                else _generate_license_key()
            )
            if not license_store.activate(normalized, key, "flutterwave"):
                raise ValueError("Could not activate the license.")
            if not already_active:
                send_welcome_email(normalized, key)
            return key, not already_active

    def issue_creem_license(email: str, subscription_id: str):
        """Create or retain the license for a verified Creem subscription.

        The subscription ID is stored with the provider tag so a delayed
        cancellation for an older subscription cannot revoke a newer one.
        """
        normalized = _normalize_email(email)
        subscription_id = str(subscription_id or "").strip()
        if not EMAIL_PATTERN.match(normalized) or not subscription_id:
            raise ValueError("A valid customer email and subscription are required.")
        product_key = f"creem:{subscription_id}"
        with _billing_license_lock:
            existing = license_store.get_license(normalized)
            already_active = (
                existing.get("status") == "active"
                and bool((existing.get("license_key") or "").strip())
            )
            key = (
                existing.get("license_key").strip()
                if already_active
                else _generate_license_key()
            )
            if not license_store.activate(normalized, key, product_key):
                raise ValueError("Could not activate the license.")
            if not already_active:
                send_welcome_email(normalized, key)
            return key, not already_active

    def deactivate_creem_license(email: str, subscription_id: str) -> str:
        """Revoke access only when this Creem subscription owns the license."""
        normalized = _normalize_email(email)
        subscription_id = str(subscription_id or "").strip()
        if not EMAIL_PATTERN.match(normalized) or not subscription_id:
            return "ignored"
        with _billing_license_lock:
            existing = license_store.get_license(normalized)
            if existing.get("product_key") != f"creem:{subscription_id}":
                return "ignored"
            was_active = existing.get("status") == "active"
            license_store.deactivate(normalized)
            if was_active:
                send_cancel_email(normalized)
            return "deactivated" if was_active else "no_active_license"

    @app.context_processor
    def inject_template_globals():
        support_email = (app.config.get("SUPPORT_EMAIL") or "").strip()
        legal_entity = (app.config.get("LEGAL_ENTITY_NAME") or "").strip()
        return {
            "checkout_url": active_checkout_url(),
            "billing_provider": billing_provider_name(),
            "flutterwave_currency": app.config.get("FLUTTERWAVE_CURRENCY") or "USD",
            "flutterwave_amount": flutterwave_amount(),
            "support_email": support_email if EMAIL_PATTERN.match(support_email) else "",
            "data_meta": snapshot_metadata(),
            "vendor_types": VENDOR_TYPES,
            "preview_limit": int(app.config.get("PUBLIC_PREVIEW_LIMIT") or 0),
            "email_capture_enabled": bool(
                str(app.config.get("RESEND_API_KEY") or "").strip()
                and str(app.config.get("FROM_EMAIL") or "").strip()
            ),
            "legal_entity_name": legal_entity
            or f"the operator of {app.config['BRAND_NAME']}",
            "brand_name": app.config["BRAND_NAME"],
            "site_url": site_base_url(),
            "monthly_price": int(app.config["MONTHLY_PRICE_USD"]),
            "faq_items": FAQ_ITEMS,
            "structured_data": build_structured_data(),
        }

    def _flutterwave_customer_email(transaction: dict) -> str:
        customer = transaction.get("customer")
        if not isinstance(customer, dict):
            return ""
        return _normalize_email(customer.get("email"))

    def _flutterwave_payment_problem(transaction: dict, expected_ref: str = "") -> str:
        if not isinstance(transaction, dict):
            return "No transaction was returned."
        if str(transaction.get("status") or "").strip().lower() != "successful":
            return "Payment was not successful."
        currency = str(transaction.get("currency") or "").strip().upper()
        expected_currency = str(app.config.get("FLUTTERWAVE_CURRENCY") or "USD").upper()
        if currency != expected_currency:
            return "Payment currency did not match the configured plan currency."
        if not flutterwave.amount_at_least(
            transaction.get("amount"), flutterwave_amount()
        ):
            return "Payment amount was below the configured plan price."
        reference = str(transaction.get("tx_ref") or "").strip()
        if expected_ref and reference != expected_ref:
            return "Payment reference did not match this checkout."
        if not reference:
            return "Payment reference was missing."
        if not EMAIL_PATTERN.match(_flutterwave_customer_email(transaction)):
            return "The payment did not include a valid customer email."
        return ""

    def _creem_api_key() -> str:
        return str(app.config.get("CREEM_API_KEY") or "").strip()

    def _creem_test_mode() -> bool:
        return bool(app.config.get("CREEM_TEST_MODE"))

    def _creem_expected_product_id() -> str:
        return str(app.config.get("CREEM_PRODUCT_ID") or "").strip()

    def _creem_id(value) -> str:
        if isinstance(value, dict):
            return str(value.get("id") or "").strip()
        return str(value or "").strip()

    def _creem_customer_email(payload: dict) -> str:
        if not isinstance(payload, dict):
            return ""
        customer = payload.get("customer")
        if isinstance(customer, dict):
            return _normalize_email(customer.get("email"))
        return ""

    def _creem_customer_id(payload: dict) -> str:
        if not isinstance(payload, dict):
            return ""
        customer = payload.get("customer")
        if isinstance(customer, dict):
            return str(customer.get("id") or "").strip()
        return str(customer or "").strip() if customer else ""

    def _creem_product_id(payload: dict) -> str:
        if not isinstance(payload, dict):
            return ""
        product = payload.get("product")
        if isinstance(product, dict):
            product_id = str(product.get("id") or "").strip()
            if product_id:
                return product_id
        elif product:
            return str(product).strip()
        order = payload.get("order")
        if isinstance(order, dict):
            nested = order.get("product")
            if isinstance(nested, dict):
                return str(nested.get("id") or "").strip()
            return str(nested or "").strip()
        return ""

    def _creem_subscription_problem(subscription: dict) -> str:
        if not isinstance(subscription, dict):
            return "No subscription was returned."
        status = str(subscription.get("status") or "").strip().lower()
        if status not in {"active", "paid", "trialing"}:
            return f"Subscription is not active ({status or 'missing status'})."
        expected_product = _creem_expected_product_id()
        product_id = _creem_product_id(subscription)
        if not expected_product or product_id != expected_product:
            return "Subscription product did not match the configured product."
        return ""

    def _creem_checkout_problem(checkout: dict) -> str:
        if not isinstance(checkout, dict):
            return "No checkout was returned."
        status = str(checkout.get("status") or "").strip().lower()
        if status != "completed":
            return f"Checkout is not completed ({status or 'missing status'})."
        expected_product = _creem_expected_product_id()
        if not expected_product or _creem_product_id(checkout) != expected_product:
            return "Checkout product did not match the configured product."
        order = checkout.get("order")
        if not isinstance(order, dict) or str(order.get("status") or "").strip().lower() != "paid":
            return "Order was not marked as paid."
        if not _creem_id(checkout.get("subscription")):
            return "Checkout did not include a subscription."
        return ""

    def _verify_creem_checkout(checkout_id: str):
        """Resolve a returned checkout to current, active subscription details."""
        checkout = creem.retrieve_checkout(
            _creem_api_key(),
            checkout_id,
            test_mode=_creem_test_mode(),
        )
        problem = _creem_checkout_problem(checkout)
        if problem:
            return None, problem
        subscription_id = _creem_id(checkout.get("subscription"))
        subscription = creem.retrieve_subscription(
            _creem_api_key(),
            subscription_id,
            test_mode=_creem_test_mode(),
        )
        problem = _creem_subscription_problem(subscription)
        if problem:
            return None, problem
        email = _creem_customer_email(subscription) or _creem_customer_email(checkout)
        if not EMAIL_PATTERN.match(email):
            return None, "The subscription did not include a valid customer email."
        return {
            "email": email,
            "subscription_id": _creem_id(subscription) or subscription_id,
            "customer_id": (
                _creem_customer_id(subscription) or _creem_customer_id(checkout)
            ),
        }, ""

    @app.before_request
    def check_license_status():
        if not session.get("licensed"):
            return None
        if (
            request.path.startswith(
                ("/payhip-", "/flutterwave-", "/creem-", "/checkout", "/payment/")
            )
            or request.path
            in {
                "/healthz",
                "/test-scraper",
                "/privacy",
                "/terms",
                "/refund-policy",
                "/sample-report.pdf",
                "/preview-scan",
                "/preview-email",
                "/vendors",
                "/robots.txt",
                "/sitemap.xml",
                "/llms.txt",
            }
            or request.path.startswith("/static/")
        ):
            return None
        email = session.get("customer_email")
        if email and license_store.is_active(email):
            return None
        session.clear()
        if request.path == "/scan" or request.path.startswith("/download/"):
            return jsonify({"error": "Subscription is no longer active"}), 401
        return redirect("/?error=subscription_ended")

    @app.get("/")
    def index():
        maybe_schedule_snapshot_refresh()
        if session.get("licensed"):
            return render_template("scanner.html", vendor_types=VENDOR_TYPES)
        return render_template("landing.html", email="")

    @app.route("/checkout", methods=["GET", "POST"])
    def checkout():
        """Customer-facing checkout URL without the payment provider name."""
        if billing_provider_name() == "creem":
            return creem_checkout()
        return flutterwave_checkout()

    @app.route("/checkout/creem", methods=["GET", "POST"])
    def creem_checkout():
        if billing_provider_name() != "creem" or not creem_configured():
            return (
                render_template(
                    "payment_result.html",
                    heading="Checkout is not available yet",
                    message="Subscription checkout has not been configured yet. Please try again later.",
                    reference="",
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                503,
            )
        email = _normalize_email(request.values.get("email"))
        if request.method == "GET":
            return render_template(
                "checkout_flutterwave.html",
                email=email,
                price=int(app.config["MONTHLY_PRICE_USD"]),
                currency=app.config.get("CREEM_CURRENCY") or "USD",
                error="",
            )
        if not EMAIL_PATTERN.match(email):
            return (
                render_template(
                    "checkout_flutterwave.html",
                    email=email,
                    price=int(app.config["MONTHLY_PRICE_USD"]),
                    currency=app.config.get("CREEM_CURRENCY") or "USD",
                    error="Enter a valid email address to continue.",
                ),
                400,
            )
        request_ref = "bv-cr-" + secrets.token_hex(12)
        success_url = site_base_url().rstrip("/") + url_for("payment_return")
        try:
            link = creem.create_checkout(
                _creem_api_key(),
                product_id=_creem_expected_product_id(),
                success_url=success_url,
                customer_email=email,
                request_id=request_ref,
                test_mode=_creem_test_mode(),
            )
        except creem.CreemError as exc:
            app.logger.error("Creem checkout creation failed: %s", exc)
            return (
                render_template(
                    "payment_result.html",
                    heading="Checkout is temporarily unavailable",
                    message=(
                        "We could not start the secure checkout. "
                        "Please try again shortly."
                    ),
                    reference=request_ref,
                    action_url=url_for("checkout"),
                    action_label="Try checkout again",
                ),
                503 if exc.retryable else 502,
            )
        return redirect(link)

    @app.route("/checkout/flutterwave", methods=["GET", "POST"])
    def flutterwave_checkout():
        if billing_provider_name() != "flutterwave" or not flutterwave_configured():
            return (
                render_template(
                    "payment_result.html",
                    heading="Checkout is not available yet",
                    message="Subscription checkout has not been configured yet. Please try again later.",
                    reference="",
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                503,
            )
        email = _normalize_email(request.values.get("email"))
        if request.method == "GET":
            return render_template(
                "checkout_flutterwave.html",
                email=email,
                price=flutterwave_amount(),
                currency=app.config.get("FLUTTERWAVE_CURRENCY") or "USD",
                error="",
            )
        if not EMAIL_PATTERN.match(email):
            return (
                render_template(
                    "checkout_flutterwave.html",
                    email=email,
                    price=flutterwave_amount(),
                    currency=app.config.get("FLUTTERWAVE_CURRENCY") or "USD",
                    error="Enter a valid email address to continue.",
                ),
                400,
            )
        tx_ref = "bv-flw-" + secrets.token_hex(12)
        redirect_url = (
            site_base_url().rstrip("/")
            + url_for("payment_return")
        )
        try:
            link = flutterwave.create_checkout(
                app.config.get("FLUTTERWAVE_SECRET_KEY", ""),
                tx_ref=tx_ref,
                amount=flutterwave_amount(),
                currency=app.config.get("FLUTTERWAVE_CURRENCY") or "USD",
                redirect_url=redirect_url,
                customer_email=email,
                payment_plan=app.config.get("FLUTTERWAVE_PAYMENT_PLAN_ID", ""),
                title=f"{app.config['BRAND_NAME']} Monthly",
                description="Unlimited healthcare vendor risk screening",
                meta={"brand": app.config["BRAND_NAME"], "plan": "monthly"},
            )
        except flutterwave.FlutterwaveError as exc:
            app.logger.error("Flutterwave checkout creation failed: %s", exc)
            return (
                render_template(
                    "payment_result.html",
                    heading="Checkout is temporarily unavailable",
                    message=(
                        "We could not start the secure checkout. "
                        "Please try again shortly."
                    ),
                    reference=tx_ref,
                    action_url=url_for("checkout"),
                    action_label="Try checkout again",
                ),
                503 if exc.retryable else 502,
            )
        return redirect(link)

    @app.get("/payment/return")
    def payment_return():
        """Customer-facing payment return URL without the provider name."""
        if billing_provider_name() == "creem":
            return creem_callback()
        return flutterwave_callback()

    @app.get("/payment/flutterwave/callback")
    def flutterwave_callback():
        tx_ref = str(request.args.get("tx_ref") or "").strip()
        transaction_id = str(request.args.get("transaction_id") or "").strip()
        status = str(request.args.get("status") or "").strip().lower()
        if (
            billing_provider_name() != "flutterwave"
            or not flutterwave_configured()
            or status not in {"successful", "success"}
            or not transaction_id
        ):
            return render_template(
                "payment_result.html",
                heading="Payment was not completed",
                message=(
                    "We did not receive a completed payment confirmation. No new "
                    "subscription was activated. You can return and try again."
                ),
                reference=tx_ref,
                action_url=url_for("checkout"),
                action_label="Try checkout again",
            )
        try:
            transaction = flutterwave.verify_transaction(
                app.config.get("FLUTTERWAVE_SECRET_KEY", ""),
                transaction_id,
            )
        except flutterwave.FlutterwaveError as exc:
            app.logger.error("Flutterwave callback verification failed: %s", exc)
            return (
                render_template(
                    "payment_result.html",
                    heading="We could not verify the payment yet",
                    message=(
                        "We have not received the final payment confirmation yet. "
                        "If you were charged, access will activate automatically "
                        "when it arrives. Contact support with your reference."
                    ),
                    reference=tx_ref,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                503 if exc.retryable else 502,
            )
        problem = _flutterwave_payment_problem(transaction, expected_ref=tx_ref)
        if not tx_ref or problem:
            app.logger.warning(
                "Flutterwave callback rejected for %s: %s",
                tx_ref or "missing-reference",
                problem or "A checkout reference is required.",
            )
            return render_template(
                "payment_result.html",
                heading="Payment could not be verified",
                message=(
                    "The transaction did not match this checkout. No new subscription "
                    "was activated. Please contact support with your reference."
                ),
                reference=tx_ref,
                action_url=url_for("index"),
                action_label="Back to home",
            ), 400
        email = _flutterwave_customer_email(transaction)
        try:
            license_key, _ = issue_flutterwave_license(email)
        except Exception:
            app.logger.exception("Could not issue Flutterwave license for %s", email)
            return (
                render_template(
                    "payment_result.html",
                    heading="Payment confirmed — activation pending",
                    message=(
                        "Your payment was verified, but we could not finish activating "
                        "the license. Contact support with your reference and we will "
                        "activate it manually."
                    ),
                    reference=tx_ref,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                500,
            )
        session.clear()
        session["licensed"] = True
        session["customer_email"] = email
        session["purchase_provider"] = "flutterwave"
        session["purchase_key"] = license_key
        return redirect("/payment/success")

    @app.get("/payment/creem/callback")
    def creem_callback():
        checkout_id = str(request.args.get("checkout_id") or "").strip()
        reference = checkout_id[:160]
        raw_query = request.query_string.decode("utf-8", errors="ignore")
        signed_product = str(request.args.get("product_id") or "").strip()
        if (
            billing_provider_name() != "creem"
            or not creem_configured()
            or not creem.redirect_signature_matches(raw_query, _creem_api_key())
            or not checkout_id
            or signed_product != _creem_expected_product_id()
        ):
            app.logger.warning("Creem callback rejected: invalid return signature or product.")
            return (
                render_template(
                    "payment_result.html",
                    heading="Payment could not be verified",
                    message=(
                        "The payment return did not match this checkout. No new "
                        "subscription was activated. Please contact support with your reference."
                    ),
                    reference=reference,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                400,
            )
        try:
            verified, problem = _verify_creem_checkout(checkout_id)
        except creem.CreemError as exc:
            app.logger.error("Creem callback verification failed: %s", exc)
            return (
                render_template(
                    "payment_result.html",
                    heading="We could not verify the payment yet",
                    message=(
                        "We have not received the final payment confirmation yet. "
                        "If you were charged, access will activate automatically "
                        "when it arrives. Contact support with your reference."
                    ),
                    reference=reference,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                503 if exc.retryable else 502,
            )
        if not verified:
            app.logger.warning(
                "Creem callback rejected for %s: %s",
                reference or "missing-reference",
                problem,
            )
            return (
                render_template(
                    "payment_result.html",
                    heading="Payment could not be verified",
                    message=(
                        "We could not confirm an active subscription for this payment. "
                        "No new subscription was activated. Please contact support with your reference."
                    ),
                    reference=reference,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                400,
            )
        try:
            license_key, _ = issue_creem_license(
                verified["email"],
                verified["subscription_id"],
            )
        except Exception:
            app.logger.exception(
                "Could not issue Creem license for %s",
                verified["email"],
            )
            return (
                render_template(
                    "payment_result.html",
                    heading="Payment confirmed — activation pending",
                    message=(
                        "Your payment was verified, but we could not finish activating "
                        "the license. Contact support with your reference and we will "
                        "activate it manually."
                    ),
                    reference=reference,
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                500,
            )
        session.clear()
        session["licensed"] = True
        session["customer_email"] = verified["email"]
        session["purchase_provider"] = "creem"
        session["purchase_key"] = license_key
        session["purchase_subscription_id"] = verified["subscription_id"]
        if verified["customer_id"]:
            session["purchase_customer_id"] = verified["customer_id"]
        return redirect("/payment/success")

    @app.get("/payment/success")
    def payment_success():
        if (
            not session.get("licensed")
            or not session.get("customer_email")
            or not session.get("purchase_key")
        ):
            return redirect("/")
        manage_subscription_url = ""
        if (
            session.get("purchase_provider") == "creem"
            and session.get("purchase_customer_id")
        ):
            manage_subscription_url = url_for("billing_portal")
        return render_template(
            "payment_success.html",
            customer_email=session["customer_email"],
            license_key=session["purchase_key"],
            manage_subscription_url=manage_subscription_url,
        )

    @app.get("/billing/portal")
    def billing_portal():
        if (
            not session.get("licensed")
            or session.get("purchase_provider") != "creem"
        ):
            return redirect("/")
        customer_id = str(session.get("purchase_customer_id") or "").strip()
        if not customer_id:
            return redirect("/")
        try:
            link = creem.generate_customer_billing_link(
                _creem_api_key(),
                customer_id,
                test_mode=_creem_test_mode(),
            )
        except creem.CreemError as exc:
            app.logger.error("Creem customer portal link generation failed: %s", exc)
            return (
                render_template(
                    "payment_result.html",
                    heading="Subscription management is temporarily unavailable",
                    message=(
                        "Please try again shortly, or use the billing portal link in "
                        "your payment receipt email. Contact support if you need help cancelling."
                    ),
                    reference="",
                    action_url=url_for("index"),
                    action_label="Back to home",
                ),
                503 if exc.retryable else 502,
            )
        return redirect(link)

    @app.post("/flutterwave-webhook")
    def flutterwave_webhook():
        expected_secret = str(
            app.config.get("FLUTTERWAVE_WEBHOOK_SECRET") or ""
        ).strip()
        if not expected_secret:
            return jsonify({"error": "Webhook authentication is not configured"}), 403
        if not flutterwave.webhook_signature_matches(
            expected_secret, request.headers.get("verif-hash", "")
        ):
            return jsonify({"error": "Unauthorized"}), 403
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid JSON payload"}), 400
        event = str(payload.get("event") or "").strip().lower()
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if event == "charge.completed":
            if str(data.get("status") or "").strip().lower() != "successful":
                return jsonify({"status": "ignored", "reason": "Payment was not successful."}), 200
            try:
                transaction = flutterwave.verify_transaction(
                    app.config.get("FLUTTERWAVE_SECRET_KEY", ""),
                    data.get("id"),
                )
            except flutterwave.FlutterwaveError as exc:
                app.logger.error("Flutterwave webhook verification failed: %s", exc)
                return (
                    jsonify({"error": "Could not verify transaction"}),
                    503 if exc.retryable else 502,
                )
            webhook_ref = str(data.get("tx_ref") or "").strip()
            verified_ref = str(transaction.get("tx_ref") or "").strip()
            if webhook_ref and verified_ref and webhook_ref != verified_ref:
                app.logger.warning(
                    "Ignoring Flutterwave webhook: tx_ref mismatch for transaction %s",
                    data.get("id"),
                )
                return jsonify({"status": "ignored", "reason": "Transaction reference mismatch."}), 200
            problem = _flutterwave_payment_problem(transaction)
            if problem:
                app.logger.warning(
                    "Ignoring Flutterwave charge.completed for transaction %s: %s",
                    data.get("id"),
                    problem,
                )
                return jsonify({"status": "ignored", "reason": problem}), 200
            email = _flutterwave_customer_email(transaction)
            try:
                _, newly_activated = issue_flutterwave_license(email)
            except Exception:
                app.logger.exception("Could not issue Flutterwave license for %s", email)
                return jsonify({"error": "Could not activate license"}), 500
            return jsonify({"status": "activated" if newly_activated else "active"}), 200
        if event == "subscription.cancelled":
            customer = data.get("customer") if isinstance(data.get("customer"), dict) else {}
            email = _normalize_email(customer.get("email"))
            if not EMAIL_PATTERN.match(email):
                return jsonify({"error": "A valid customer email is required"}), 400
            existing = license_store.get_license(email)
            if existing.get("product_key") != "flutterwave":
                return jsonify(
                    {"status": "ignored", "reason": "No active Flutterwave license for this customer."}
                ), 200
            was_active = license_store.is_active(email)
            license_store.deactivate(email)
            if was_active:
                send_cancel_email(email)
            return jsonify(
                {"status": "deactivated" if was_active else "no_active_license"}
            ), 200
        return jsonify({"status": "ignored", "reason": "Unsupported event type."}), 200

    @app.post("/creem-webhook")
    def creem_webhook():
        expected_secret = str(
            app.config.get("CREEM_WEBHOOK_SECRET") or ""
        ).strip()
        if not expected_secret:
            return jsonify({"error": "Webhook authentication is not configured"}), 403
        raw_body = request.get_data(cache=True)
        if not creem.webhook_signature_matches(
            expected_secret,
            raw_body,
            request.headers.get("creem-signature", ""),
        ):
            return jsonify({"error": "Unauthorized"}), 403
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid JSON payload"}), 400
        event = str(payload.get("eventType") or "").strip().lower()
        obj = payload.get("object")
        obj = obj if isinstance(obj, dict) else {}

        if event == "checkout.completed":
            checkout_id = _creem_id(obj)
            if not checkout_id:
                return jsonify({"error": "A checkout ID is required"}), 400
            try:
                verified, problem = _verify_creem_checkout(checkout_id)
            except creem.CreemError as exc:
                app.logger.error("Creem webhook checkout verification failed: %s", exc)
                return (
                    jsonify({"error": "Could not verify checkout"}),
                    503 if exc.retryable else 502,
                )
            if not verified:
                app.logger.warning(
                    "Ignoring Creem checkout.completed for %s: %s",
                    checkout_id,
                    problem,
                )
                return jsonify({"status": "ignored", "reason": problem}), 200
            try:
                _, newly_activated = issue_creem_license(
                    verified["email"],
                    verified["subscription_id"],
                )
            except Exception:
                app.logger.exception(
                    "Could not issue Creem license for %s",
                    verified["email"],
                )
                return jsonify({"error": "Could not activate license"}), 500
            return jsonify(
                {"status": "activated" if newly_activated else "active"}
            ), 200

        if event in {"subscription.paid", "subscription.active"}:
            subscription_id = _creem_id(obj)
            if not subscription_id:
                return jsonify({"error": "A subscription ID is required"}), 400
            try:
                subscription = creem.retrieve_subscription(
                    _creem_api_key(),
                    subscription_id,
                    test_mode=_creem_test_mode(),
                )
            except creem.CreemError as exc:
                app.logger.error("Creem webhook subscription verification failed: %s", exc)
                return (
                    jsonify({"error": "Could not verify subscription"}),
                    503 if exc.retryable else 502,
                )
            problem = _creem_subscription_problem(subscription)
            if problem:
                app.logger.warning(
                    "Ignoring Creem %s for %s: %s",
                    event,
                    subscription_id,
                    problem,
                )
                return jsonify({"status": "ignored", "reason": problem}), 200
            email = _creem_customer_email(subscription) or _creem_customer_email(obj)
            if not EMAIL_PATTERN.match(email):
                return jsonify({"error": "A valid customer email is required"}), 400
            try:
                _, newly_activated = issue_creem_license(email, subscription_id)
            except Exception:
                app.logger.exception("Could not issue Creem license for %s", email)
                return jsonify({"error": "Could not activate license"}), 500
            return jsonify(
                {"status": "activated" if newly_activated else "active"}
            ), 200

        if event in {
            "subscription.canceled",
            "subscription.paused",
            "subscription.expired",
        }:
            expected_product = _creem_expected_product_id()
            if (
                not expected_product
                or _creem_product_id(obj) != expected_product
            ):
                return jsonify(
                    {"status": "ignored", "reason": "Subscription product did not match."}
                ), 200
            subscription_id = _creem_id(obj)
            email = _creem_customer_email(obj)
            if not subscription_id or not EMAIL_PATTERN.match(email):
                return jsonify({"error": "A valid subscription and customer email are required"}), 400
            result = deactivate_creem_license(email, subscription_id)
            if result == "ignored":
                return jsonify(
                    {"status": "ignored", "reason": "No matching Creem license for this subscription."}
                ), 200
            return jsonify({"status": result}), 200

        if event in {"refund.created", "dispute.created"}:
            subscription_obj = (
                obj.get("subscription")
                if isinstance(obj.get("subscription"), dict)
                else {}
            )
            transaction = (
                obj.get("transaction")
                if isinstance(obj.get("transaction"), dict)
                else {}
            )
            subscription_id = _creem_id(subscription_obj) or str(
                transaction.get("subscription") or ""
            ).strip()
            product_id = _creem_product_id(subscription_obj)
            if not product_id and isinstance(obj.get("order"), dict):
                order_product = obj["order"].get("product")
                product_id = (
                    str(order_product.get("id") or "").strip()
                    if isinstance(order_product, dict)
                    else str(order_product or "").strip()
                )
            if product_id != _creem_expected_product_id():
                return jsonify(
                    {"status": "ignored", "reason": "Billing event product did not match."}
                ), 200
            email = _creem_customer_email(obj) or _creem_customer_email(subscription_obj)
            if not subscription_id or not EMAIL_PATTERN.match(email):
                return jsonify(
                    {"error": "A valid subscription and customer email are required"}
                ), 400
            if event == "refund.created":
                if str(obj.get("status") or "").strip().lower() != "succeeded":
                    return jsonify(
                        {"status": "ignored", "reason": "Refund is not completed."}
                    ), 200
                try:
                    refund_amount = Decimal(str(obj.get("refund_amount")))
                    amount_paid = Decimal(str(transaction.get("amount_paid")))
                except (InvalidOperation, TypeError, ValueError):
                    return jsonify(
                        {"status": "ignored", "reason": "Refund amount is invalid."}
                    ), 200
                refund_currency = str(obj.get("refund_currency") or "").strip().upper()
                transaction_currency = str(transaction.get("currency") or "").strip().upper()
                if not (
                    refund_amount > 0
                    and amount_paid > 0
                    and refund_amount >= amount_paid
                    and refund_currency
                    and refund_currency == transaction_currency
                ):
                    return jsonify(
                        {
                            "status": "ignored",
                            "reason": "Only a full refund in the transaction currency revokes access.",
                        }
                    ), 200
            result = deactivate_creem_license(email, subscription_id)
            if result == "ignored":
                return jsonify(
                    {"status": "ignored", "reason": "No matching Creem license for this subscription."}
                ), 200
            return jsonify({"status": result}), 200

        return jsonify({"status": "ignored", "reason": "Unsupported event type."}), 200

    @app.post("/activate")
    def activate():
        email = _normalize_email(request.form.get("email"))
        license_key = (request.form.get("license_key") or "").strip()
        if not email or not license_key:
            return render_template(
                "landing.html",
                error="Enter both your purchase email and license key.",
                email=email,
            )
        stored = license_store.get_license(email)
        stored_key = stored.get("license_key") or ""
        local_valid = bool(
            license_store.is_active(email)
            and stored_key
            and hmac.compare_digest(stored_key, license_key)
        )
        try:
            valid = local_valid or verify_payhip_license(email, license_key)
        except PayhipUnavailable as exc:
            return (
                render_template(
                    "landing.html",
                    error=str(exc),
                    email=email,
                ),
                503,
            )
        if valid:
            session.clear()
            session["licensed"] = True
            session["customer_email"] = email
            return redirect("/")
        return render_template(
            "landing.html",
            error="Invalid license key or email.",
            email=email,
        )

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/")

    @app.get("/sample-report.pdf")
    def sample_report():
        try:
            return send_from_directory(
                DOCS_DIR,
                "sample-report.pdf",
                mimetype="application/pdf",
                as_attachment=False,
                download_name="hipaa-vendor-risk-sample-report.pdf",
                max_age=3600,
            )
        except NotFound:
            return "Sample report not found", 404

    @app.get("/privacy")
    def privacy():
        return render_template("privacy.html")

    @app.get("/terms")
    def terms():
        return render_template("terms.html")

    @app.get("/refund-policy")
    def refund_policy():
        return render_template("refund.html")

    @app.get("/robots.txt")
    def robots():
        base = site_base_url()
        lines = [
            f"# {app.config['BRAND_NAME']}",
            "# Public discovery and AI answer/search crawlers are welcome on public pages.",
            "User-agent: *",
            "Allow: /",
            "Disallow: /scan",
            "Disallow: /download/",
            "Disallow: /preview-scan",
            "Disallow: /preview-email",
            "Disallow: /activate",
            "Disallow: /logout",
            "Disallow: /payhip-",
            "Disallow: /flutterwave-",
            "Disallow: /creem-",
            "Disallow: /checkout",
            "Disallow: /payment/",
            "Disallow: /billing/",
            "Disallow: /healthz",
            "Disallow: /test-scraper",
            "",
            f"Sitemap: {base}/sitemap.xml",
            "",
        ]
        return Response("\n".join(lines), mimetype="text/plain")

    @app.get("/sitemap.xml")
    def sitemap():
        base = site_base_url()
        metadata = snapshot_metadata() or {}
        lastmod = metadata.get("retrieved_at")
        lastmod_date = lastmod[:10] if isinstance(lastmod, str) else None
        urls = [
            ("/", lastmod_date, "weekly", "1.0"),
            ("/sample-report.pdf", lastmod_date, "monthly", "0.6"),
            ("/privacy", None, "yearly", "0.3"),
            ("/terms", None, "yearly", "0.3"),
            ("/refund-policy", None, "yearly", "0.3"),
        ]
        urls.append(("/vendors", lastmod_date, "weekly", "0.7"))
        urls.extend(
            (
                f"/vendors/{entry['slug']}",
                lastmod_date,
                "weekly",
                "0.6",
            )
            for entry in vendor_catalog.VENDOR_PAGES
        )
        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        ]
        for path, mod, changefreq, priority in urls:
            parts.append("  <url>")
            parts.append(f"    <loc>{xml_escape(base + path)}</loc>")
            if mod:
                parts.append(f"    <lastmod>{xml_escape(mod)}</lastmod>")
            parts.append(f"    <changefreq>{changefreq}</changefreq>")
            parts.append(f"    <priority>{priority}</priority>")
            parts.append("  </url>")
        parts.append("</urlset>")
        return Response("\n".join(parts) + "\n", mimetype="application/xml")

    @app.get("/llms.txt")
    def llms_txt():
        base = site_base_url()
        metadata = snapshot_metadata() or {}
        total = int(metadata.get("reports_total") or 0)
        latest = metadata.get("latest_report_date") or "unknown"
        retrieved = metadata.get("retrieved_at") or "unknown"
        brand = app.config["BRAND_NAME"]
        price = int(app.config["MONTHLY_PRICE_USD"])
        text = f"""# {brand}

> HHS OCR breach-history screening for healthcare vendor due diligence.

{brand} is a web application for clinic IT admins, compliance staff, and practice
managers who need to check whether a healthcare vendor's organization name
appears in reported HHS OCR breaches. It turns a public breach report list into a
repeatable screening workflow, evidence-backed paid report, and PDF for a vendor
dossier.

## What it does

- Free preview: risk level, screening score, number of matching HHS OCR reports,
  latest report date, and total individuals reported affected.
- Full paid report: named entities, dates, affected counts, breach types, report
  status, risk factors, suggested next actions, and PDF download.
- Matching is name-based and intentionally broad. Verify the exact legal entity
  against the original HHS records.

## Current data

- Source: U.S. Department of Health and Human Services, Office for Civil Rights,
  Breach Portal: {metadata.get('source_url', 'https://ocrportal.hhs.gov/ocr/breach/breach_report_hip.jsf')}
- Snapshot coverage: {total:,} reports; latest published report {latest}; retrieved {retrieved}.
- HHS publishes reports affecting 500 or more individuals. The list covers named
  covered entities and business associates, not every third-party software vendor
  that may be involved in an incident.
- The running app automatically starts a background refresh when the snapshot is
  at least 30 days old, while continuing to serve the last good snapshot.

## Pricing and access

- Free preview: up to {int(app.config.get('PUBLIC_PREVIEW_LIMIT') or 0)} headline scans per browser session per UTC day.
- Paid subscription: ${price}/month for unlimited full scans and PDF reports.
- Checkout and recurring card billing are handled by a secure third-party
  payment processor.
- License keys are delivered on the purchase confirmation page and by email when configured.

## Important limitations

- This is a screening aid, not legal advice, a security assessment, or a HIPAA
  compliance determination.
- Do not enter protected health information (PHI) or patient data. Use vendor and
  organization names only.
- A missing breach report does not prove that a vendor is secure or compliant.

## Key pages

- [Home and free preview]({base}/)
- [Vendor HHS breach-history checks]({base}/vendors)
- [Sample vendor risk report (PDF)]({base}/sample-report.pdf)
- [Privacy policy]({base}/privacy)
- [Terms of service]({base}/terms)
- [Refund policy]({base}/refund-policy)
"""
        return Response(text, mimetype="text/plain")

    @app.post("/preview-scan")
    def preview_scan():
        """Public, limited scan used as a no-purchase product preview."""
        preview_limit = int(app.config.get("PUBLIC_PREVIEW_LIMIT") or 0)
        if preview_limit <= 0:
            return jsonify({"error": "Free previews are not enabled."}), 403
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "A JSON request body is required"}), 400
        vendor_name = data.get("vendor_name")
        vendor_type = data.get("vendor_type")
        if not isinstance(vendor_name, str) or not vendor_name.strip():
            return jsonify({"error": "Vendor name is required"}), 400
        if not isinstance(vendor_type, str) or vendor_type not in VENDOR_TYPES:
            return jsonify({"error": "Select a valid vendor type"}), 400

        today = datetime.now(timezone.utc).date().isoformat()
        if session.get("preview_day") == today:
            try:
                used = int(session.get("preview_count", 0))
            except (TypeError, ValueError):
                used = 0
        else:
            used = 0
        if used >= preview_limit:
            return (
                jsonify(
                    {
                        "error": (
                            "You've used your free previews for today. "
                            "Subscribe for unlimited full reports."
                        ),
                        "previews_remaining": 0,
                    }
                ),
                429,
            )

        maybe_schedule_snapshot_refresh()
        try:
            result = scanner.scan_vendor(vendor_name, vendor_type)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except BreachDataError:
            app.logger.exception("HHS breach snapshot is unavailable")
            return (
                jsonify(
                    {
                        "error": (
                            "The HHS breach dataset is unavailable. "
                            "Please try again shortly."
                        )
                    }
                ),
                503,
            )

        breach = result["breach_history"]
        session["preview_day"] = today
        session["preview_count"] = used + 1
        session["last_preview"] = {
            "vendor_name": result["vendor_name"],
            "vendor_type": result["vendor_type"],
            "vendor_type_label": result["vendor_type_label"],
            "risk_level": result["risk_level"],
            "risk_score": result["risk_score"],
            "breach_found": breach["vendor_found"],
            "breach_count": breach["breach_count"],
            "latest_breach": breach.get("latest_breach"),
            "individuals_affected": breach["individuals_affected"],
            "data_as_of": result.get("data_as_of"),
        }
        return jsonify(
            {
                "preview": {
                    "vendor_name": result["vendor_name"],
                    "vendor_type_label": result["vendor_type_label"],
                    "risk_level": result["risk_level"],
                    "risk_score": result["risk_score"],
                    "breach_found": breach["vendor_found"],
                    "breach_count": breach["breach_count"],
                    "latest_breach": breach.get("latest_breach"),
                    "individuals_affected": breach["individuals_affected"],
                    "data_as_of": result.get("data_as_of"),
                    "previews_remaining": max(0, preview_limit - used - 1),
                }
            }
        )

    @app.post("/preview-email")
    def preview_email():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "A JSON request body is required"}), 400
        email = _normalize_email(data.get("email"))
        if len(email) > 254 or not EMAIL_PATTERN.match(email):
            return jsonify({"error": "Enter a valid email address."}), 400
        preview = session.get("last_preview")
        if not isinstance(preview, dict) or not preview.get("vendor_name"):
            return (
                jsonify(
                    {
                        "error": (
                            "Run a free preview first, then request an email copy "
                            "of that result."
                        )
                    }
                ),
                400,
            )
        if not (
            str(app.config.get("RESEND_API_KEY") or "").strip()
            and str(app.config.get("FROM_EMAIL") or "").strip()
        ):
            return (
                jsonify(
                    {
                        "error": (
                            "Email delivery is not available yet. "
                            "Please try again later or start your subscription above."
                        )
                    }
                ),
                503,
            )
        limit = int(app.config.get("PREVIEW_EMAIL_LIMIT") or 0)
        today = datetime.now(timezone.utc).date().isoformat()
        if limit <= 0:
            return jsonify({"error": "Preview emails are not enabled."}), 403
        if session.get("preview_email_day") == today:
            try:
                used = int(session.get("preview_email_count", 0))
            except (TypeError, ValueError):
                used = 0
        else:
            used = 0
        if used >= limit:
            return (
                jsonify(
                    {
                        "error": (
                            "You've reached today's limit for preview emails. "
                            "You can still subscribe or try again tomorrow."
                        )
                    }
                ),
                429,
            )
        if not send_preview_result_email(email, preview):
            return (
                jsonify(
                    {
                        "error": (
                            "We could not send the preview email right now. "
                            "Please try again shortly."
                        )
                    }
                ),
                503,
            )
        session["preview_email_day"] = today
        session["preview_email_count"] = used + 1
        return jsonify(
            {
                "status": "sent",
                "email": email,
                "message": f"Preview sent to {email}. Check your inbox and spam folder.",
            }
        )

    @app.get("/vendors")
    def vendor_directory():
        try:
            vendors = []
            for entry in vendor_catalog.VENDOR_PAGES:
                result = scanner.scan_vendor(entry["name"], entry["vendor_type"])
                breach = result["breach_history"]
                if not breach.get("vendor_found"):
                    continue
                vendors.append(
                    {
                        **entry,
                        "risk_level": result["risk_level"],
                        "risk_score": result["risk_score"],
                        "breach_count": breach["breach_count"],
                        "latest_breach": breach.get("latest_breach"),
                        "individuals_affected": breach["individuals_affected"],
                        "vendor_type_label": result["vendor_type_label"],
                    }
                )
        except BreachDataError:
            app.logger.exception("HHS breach snapshot is unavailable")
            return "Vendor directory is temporarily unavailable.", 503
        grouped = {}
        for vendor in vendors:
            grouped.setdefault(vendor["vendor_type_label"], []).append(vendor)
        vendor_groups = [
            (label, grouped[label]) for label in VENDOR_TYPES.values() if label in grouped
        ]
        return render_template(
            "vendors.html",
            vendors=vendors,
            vendor_groups=vendor_groups,
            data_meta=snapshot_metadata(),
        )

    @app.get("/vendors/<slug>")
    def vendor_page(slug):
        entry = vendor_catalog.get_vendor_page(slug)
        if not entry:
            return render_template("404.html"), 404
        try:
            result = scanner.scan_vendor(entry["name"], entry["vendor_type"])
        except BreachDataError:
            app.logger.exception("HHS breach snapshot is unavailable")
            return "Vendor screening data is temporarily unavailable.", 503
        breach = result["breach_history"]
        if not breach.get("vendor_found"):
            return render_template("404.html"), 404
        preview_target = (
            site_base_url()
            + "/?"
            + urlencode({"vendor": entry["name"], "type": entry["vendor_type"]})
            + "#free-preview"
        )
        checkout_target = active_checkout_url()
        if checkout_target.startswith("/"):
            checkout_target = site_base_url() + checkout_target
        related = [
            vendor_catalog.get_vendor_page(item["slug"])
            for item in vendor_catalog.related_vendors(entry["slug"])
        ]
        return render_template(
            "vendor_page.html",
            vendor=entry,
            result=result,
            breach=breach,
            preview_target=preview_target,
            checkout_target=checkout_target,
            related_vendors=[item for item in related if item],
            canonical_url=site_base_url() + url_for("vendor_page", slug=entry["slug"]),
        )

    @app.post("/scan")
    def scan_vendor():
        if not session.get("licensed"):
            return jsonify({"error": "License required"}), 403
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "A JSON request body is required"}), 400
        vendor_name = data.get("vendor_name")
        vendor_type = data.get("vendor_type")
        if not isinstance(vendor_name, str) or not vendor_name.strip():
            return jsonify({"error": "Vendor name is required"}), 400
        if not isinstance(vendor_type, str) or vendor_type not in VENDOR_TYPES:
            return jsonify({"error": "Select a valid vendor type"}), 400
        maybe_schedule_snapshot_refresh()
        try:
            result = scanner.scan_vendor(vendor_name, vendor_type)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except BreachDataError:
            app.logger.exception("HHS breach snapshot is unavailable")
            return (
                jsonify(
                    {
                        "error": (
                            "The HHS breach dataset is unavailable. "
                            "Please try again shortly."
                        )
                    }
                ),
                503,
            )

        owner_token = session.get("report_owner")
        if not isinstance(owner_token, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{12,64}", owner_token
        ):
            owner_token = secrets.token_urlsafe(18)
            session["report_owner"] = owner_token
        try:
            pdf_path = generate_pdf(
                result,
                report_dir=report_dir,
                owner_token=owner_token,
                brand_name=app.config["BRAND_NAME"],
            )
        except Exception:
            app.logger.exception("PDF generation failed")
            return jsonify({"error": "Could not generate the PDF report"}), 500
        return jsonify(
            {
                "result": result,
                "pdf_url": url_for("download", filename=Path(pdf_path).name),
            }
        )

    @app.get("/download/<filename>")
    def download(filename):
        if not session.get("licensed"):
            return jsonify({"error": "License required"}), 403
        owner_token = session.get("report_owner")
        if (
            not isinstance(owner_token, str)
            or len(filename) > MAX_REPORT_NAME_LENGTH
            or not filename.endswith(".pdf")
            or f"_{owner_token}_" not in filename
        ):
            return jsonify({"error": "Report not found"}), 404
        if Path(filename).name != filename:
            return jsonify({"error": "Report not found"}), 404
        try:
            return send_from_directory(
                report_dir,
                filename,
                as_attachment=True,
                download_name=filename,
                max_age=0,
            )
        except NotFound:
            return jsonify({"error": "Report not found"}), 404

    @app.post("/payhip-webhook")
    @app.post("/payhip-cancel")
    def payhip_webhook():
        """Handle Payhip paid / refunded / subscription lifecycle events."""
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid JSON payload"}), 400
        if not webhook_authorized(payload):
            return jsonify({"error": "Unauthorized"}), 403

        event = str(payload.get("type") or "").strip().lower()
        if request.path == "/payhip-cancel" and not event:
            event = "subscription.deleted"
        email = _extract_webhook_email(payload)
        if not email or not EMAIL_PATTERN.match(email):
            return jsonify({"error": "A valid customer email is required"}), 400

        activation_events = {
            "paid",
            "purchase.completed",
            "subscription.created",
        }
        if event in activation_events:
            license_key = _extract_license_key(payload)
            if not license_key:
                app.logger.warning(
                    "Ignoring Payhip '%s' webhook for %s: no license key in payload.",
                    event,
                    email,
                )
                return (
                    jsonify(
                        {
                            "status": "ignored",
                            "reason": "No license key was present in the webhook payload.",
                        }
                    ),
                    200,
                )
            if len(license_key) > 200:
                return jsonify({"error": "License key is too long"}), 400
            existing = license_store.get_license(email)
            already_active = (
                existing.get("status") == "active"
                and existing.get("license_key") == license_key
            )
            if not license_store.activate(
                email, license_key, _extract_product_key(payload)
            ):
                return jsonify({"error": "Invalid activation details"}), 400
            if not already_active:
                send_welcome_email(email, license_key)
            return jsonify({"status": "activated"})

        deactivation_events = {
            "refunded",
            "subscription.deleted",
            "subscription.cancelled",
        }
        if event in deactivation_events:
            if event == "refunded":
                amount = payload.get("amount_refunded")
                price = payload.get("price")
                try:
                    if amount is not None and price is not None and int(amount) < int(price):
                        return (
                            jsonify(
                                {"status": "ignored", "reason": "Partial refund only."}
                            ),
                            200,
                        )
                except (TypeError, ValueError):
                    app.logger.warning(
                        "Refund webhook for %s had non-numeric price fields.", email
                    )
            was_active = license_store.is_active(email)
            license_store.deactivate(email)
            if was_active:
                send_cancel_email(email)
            return jsonify(
                {"status": "deactivated" if was_active else "no_active_license"}
            )

        return (
            jsonify({"status": "ignored", "reason": "Unsupported event type."}),
            200,
        )

    @app.get("/test-scraper")
    def test_scraper():
        """Small diagnostic endpoint for checking the local data and scoring path."""
        maybe_schedule_snapshot_refresh()
        try:
            results = {
                vendor: scanner.scan_vendor(vendor, "ehr")
                for vendor in ("Anthem", "FakeVendor123")
            }
        except BreachDataError:
            app.logger.exception("HHS breach snapshot is unavailable")
            return jsonify({"error": "The HHS breach dataset is unavailable."}), 503
        return jsonify(results)

    @app.get("/healthz")
    def healthz():
        maybe_schedule_snapshot_refresh()
        license_backend = getattr(license_store, "backend", "unknown")
        license_ok = True
        try:
            health_check = getattr(license_store, "health", None)
            if callable(health_check):
                health_check()
        except Exception:
            app.logger.exception("License backend health check failed")
            license_ok = False
        metadata = snapshot_metadata()
        if metadata is None:
            return (
                jsonify(
                    {
                        "status": "degraded",
                        "data": "unavailable",
                        "licenses": {
                            "backend": license_backend,
                            "durable": license_backend == "postgres",
                            "ok": license_ok,
                        },
                    }
                ),
                503,
            )
        max_age_days = int(app.config.get("HHS_AUTO_REFRESH_DAYS") or 0)
        refresh_state = getattr(scanner.breach_db, "get_refresh_state", lambda: {})()
        stale = (
            bool(scanner.breach_db.is_stale(max_age_days))
            if max_age_days > 0
            else False
        )
        return (
            jsonify(
                {
                    "status": "ok" if license_ok else "degraded",
                    "data": {
                        "reports_total": metadata.get("reports_total"),
                        "latest_report_date": metadata.get("latest_report_date"),
                        "retrieved_at": metadata.get("retrieved_at"),
                        "auto_refresh": {
                            "enabled": max_age_days > 0,
                            "stale": stale,
                            "in_progress": bool(refresh_state.get("in_progress")),
                            "last_attempt_at": refresh_state.get("last_attempt_at"),
                            "last_success_at": refresh_state.get("last_success_at"),
                            "last_error": bool(refresh_state.get("last_error")),
                        },
                    },
                    "licenses": {
                        "backend": license_backend,
                        "durable": license_backend == "postgres",
                        "ok": license_ok,
                    },
                }
            ),
            200 if license_ok else 503,
        )

    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    return app


def production_preflight(application):
    """Return launch-readiness checks for configuration that cannot be inferred."""
    checks = []
    config = application.config

    def add(status, item, detail):
        checks.append({"status": status, "item": item, "detail": detail})

    if config.get("SECRET_KEY_EPHEMERAL"):
        add(
            "FAIL",
            "SECRET_KEY",
            "Not configured. Sessions will reset on restart; set a long random value.",
        )
    else:
        add("PASS", "SECRET_KEY", "Configured.")

    site_url = _configured_url(config.get("SITE_URL"))
    if not site_url:
        add(
            "FAIL",
            "Public site URL",
            "SITE_URL is not set. Set it to your custom HTTPS domain for canonicals, sitemap, and AI/search metadata.",
        )
    elif not site_url.lower().startswith("https://"):
        add(
            "WARN",
            "Public site URL",
            f"{site_url} is not HTTPS; use https:// after TLS is active.",
        )
    else:
        add("PASS", "Public site URL", site_url)

    if not config.get("BRAND_NAME") or config.get("BRAND_NAME") == "HIPAA Vendor Risk Scanner":
        add(
            "WARN",
            "Brand name",
            "BRAND_NAME still has the generic default; set your chosen brand once the domain is live.",
        )
    else:
        add("PASS", "Brand name", config.get("BRAND_NAME") or "")

    license_store = application.extensions["license_store"]
    backend = getattr(license_store, "backend", "unknown")
    if not (config.get("DATABASE_URL") or "").strip():
        add(
            "FAIL",
            "License persistence",
            "DATABASE_URL is not set. The JSON fallback loses licenses on Render redeploy.",
        )
    elif backend != "postgres":
        add(
            "FAIL",
            "License persistence",
            f"DATABASE_URL is set but active backend is '{backend}', not PostgreSQL.",
        )
    else:
        try:
            license_store.health()
        except Exception as exc:
            add("FAIL", "PostgreSQL health", f"Connection check failed: {exc}")
        else:
            add("PASS", "PostgreSQL health", "Database answered a health query.")

    provider = str(config.get("BILLING_PROVIDER") or "").strip().lower()
    if not provider:
        has_creem = any(
            str(config.get(name) or "").strip()
            for name in (
                "CREEM_API_KEY",
                "CREEM_WEBHOOK_SECRET",
                "CREEM_PRODUCT_ID",
            )
        )
        has_flutterwave = any(
            str(config.get(name) or "").strip()
            for name in (
                "FLUTTERWAVE_SECRET_KEY",
                "FLUTTERWAVE_WEBHOOK_SECRET",
                "FLUTTERWAVE_PAYMENT_PLAN_ID",
            )
        )
        provider = (
            "creem"
            if has_creem
            else "flutterwave"
            if has_flutterwave
            else "payhip"
        )
    if provider == "flutterwave":
        missing_flutterwave = [
            name
            for name in (
                "FLUTTERWAVE_SECRET_KEY",
                "FLUTTERWAVE_PAYMENT_PLAN_ID",
            )
            if not str(config.get(name) or "").strip()
        ]
        if missing_flutterwave:
            add(
                "FAIL",
                "Flutterwave checkout",
                "Missing: " + ", ".join(missing_flutterwave) + ".",
            )
        else:
            add(
                "PASS",
                "Flutterwave checkout",
                "Secret key and monthly payment plan are configured.",
            )
        currency = str(config.get("FLUTTERWAVE_CURRENCY") or "USD").strip().upper()
        raw_amount = (
            config.get("FLUTTERWAVE_AMOUNT")
            if config.get("FLUTTERWAVE_AMOUNT") not in (None, "")
            else (config.get("MONTHLY_PRICE_USD") or 79)
        )
        try:
            amount_ok = float(str(raw_amount)) > 0
            amount_display = format(float(str(raw_amount)), "g")
        except (TypeError, ValueError):
            amount_ok = False
            amount_display = str(raw_amount)
        if len(currency) == 3 and currency.isalpha() and amount_ok:
            add(
                "PASS",
                "Flutterwave price",
                f"{amount_display} {currency} per monthly plan.",
            )
        else:
            add(
                "FAIL",
                "Flutterwave price",
                "FLUTTERWAVE_CURRENCY must be a 3-letter currency code and the amount must be positive.",
            )
        if (config.get("FLUTTERWAVE_WEBHOOK_SECRET") or "").strip():
            add(
                "PASS",
                "Webhook authentication",
                "Flutterwave verif-hash webhook authentication is configured.",
            )
        else:
            add(
                "FAIL",
                "Webhook authentication",
                "FLUTTERWAVE_WEBHOOK_SECRET is not set; Flutterwave webhooks are rejected.",
            )
    elif provider == "creem":
        missing_creem = [
            name
            for name in (
                "CREEM_API_KEY",
                "CREEM_WEBHOOK_SECRET",
                "CREEM_PRODUCT_ID",
            )
            if not str(config.get(name) or "").strip()
        ]
        if missing_creem:
            add(
                "FAIL",
                "Creem checkout",
                "Missing: " + ", ".join(missing_creem) + ".",
            )
        else:
            add(
                "PASS",
                "Creem checkout",
                "API key, webhook secret, and subscription product ID are configured.",
            )
        currency = str(config.get("CREEM_CURRENCY") or "USD").strip().upper()
        raw_amount = config.get("MONTHLY_PRICE_USD") or 79
        try:
            amount_ok = float(str(raw_amount)) > 0
            amount_display = format(float(str(raw_amount)), "g")
        except (TypeError, ValueError):
            amount_ok = False
            amount_display = str(raw_amount)
        if len(currency) == 3 and currency.isalpha() and amount_ok:
            add(
                "PASS",
                "Creem price",
                f"{amount_display} {currency} per month; confirm it matches the Creem product.",
            )
        else:
            add(
                "FAIL",
                "Creem price",
                "CREEM_CURRENCY must be a 3-letter currency code and the monthly price must be positive.",
            )
        if (config.get("CREEM_WEBHOOK_SECRET") or "").strip():
            add(
                "PASS",
                "Webhook authentication",
                "Creem HMAC-SHA256 webhook authentication is configured.",
            )
        else:
            add(
                "FAIL",
                "Webhook authentication",
                "CREEM_WEBHOOK_SECRET is not set; Creem webhooks are rejected.",
            )
        if config.get("CREEM_TEST_MODE"):
            add(
                "FAIL",
                "Creem environment",
                "Test mode is enabled; turn it off before accepting live payments.",
            )
        else:
            add(
                "PASS",
                "Creem environment",
                "Live API and checkout will be used.",
            )
    else:
        checkout_url = _configured_url(config.get("PAYHIP_CHECKOUT_URL"))
        if checkout_url:
            add("PASS", "Payhip checkout URL", checkout_url)
        else:
            add(
                "FAIL",
                "Payhip checkout URL",
                "PAYHIP_CHECKOUT_URL is missing or not an http(s) URL.",
            )

        if (config.get("PAYHIP_PRODUCT_SECRET_KEY") or "").strip():
            add("PASS", "Payhip product verification", "Product secret key is configured.")
        else:
            add(
                "FAIL",
                "Payhip product verification",
                "PAYHIP_PRODUCT_SECRET_KEY is not set; live license activation is disabled.",
            )

        if (config.get("PAYHIP_PRODUCT_LINK") or "").strip():
            add("PASS", "Payhip product link", "Product key restriction is configured.")
        else:
            add(
                "WARN",
                "Payhip product link",
                "PAYHIP_PRODUCT_LINK is not set; verification will not enforce the expected product.",
            )

        if (config.get("PAYHIP_API_KEY") or "").strip():
            add(
                "PASS",
                "Webhook authentication",
                "Payhip webhook signature verification is configured.",
            )
        elif (config.get("WEBHOOK_SECRET") or "").strip():
            add(
                "WARN",
                "Webhook authentication",
                "Only the legacy query-secret method is configured; prefer PAYHIP_API_KEY signatures.",
            )
        else:
            add(
                "FAIL",
                "Webhook authentication",
                "Neither PAYHIP_API_KEY nor WEBHOOK_SECRET is set; all webhooks are rejected.",
            )

    support_email = (config.get("SUPPORT_EMAIL") or "").strip()
    if EMAIL_PATTERN.match(support_email):
        add("PASS", "Support email", support_email)
    else:
        add(
            "FAIL",
            "Support email",
            "SUPPORT_EMAIL is missing or invalid; policy pages and the landing footer need it.",
        )

    if config.get("LEGAL_ENTITY_NAME"):
        add("PASS", "Legal entity", "LEGAL_ENTITY_NAME is configured.")
    else:
        add(
            "WARN",
            "Legal entity",
            "LEGAL_ENTITY_NAME is unset; policies use a generic operator description.",
        )

    resend_key = (config.get("RESEND_API_KEY") or "").strip()
    from_email = (config.get("FROM_EMAIL") or "").strip()
    if not resend_key:
        add(
            "WARN",
            "Branded email",
            (
                "RESEND_API_KEY is not set; application emails are simulated. "
                + (
                    "Payhip still sends license keys."
                    if provider == "payhip"
                    else "Buyers will see their license key only on the purchase confirmation page."
                )
            ),
        )
    elif not from_email or "yourdomain.com" in from_email.lower():
        add(
            "FAIL",
            "Branded email",
            "RESEND_API_KEY is set but FROM_EMAIL is missing or still uses the placeholder yourdomain.com address.",
        )
    else:
        add("PASS", "Branded email", f"Resend configured with sender {from_email}.")

    if config.get("SESSION_COOKIE_SECURE"):
        add("PASS", "Secure cookies", "Session cookies require HTTPS.")
    else:
        add(
            "WARN",
            "Secure cookies",
            "COOKIE_SECURE is off. Set it to 1 after HTTPS is working.",
        )

    max_age_days = int(config.get("HHS_AUTO_REFRESH_DAYS") or 0)
    if max_age_days > 0:
        add(
            "PASS",
            "Automatic HHS refresh",
            f"Enabled when the snapshot is at least {max_age_days} days old.",
        )
    else:
        add(
            "WARN",
            "Automatic HHS refresh",
            "Disabled. You must run python breach_data.py --refresh on a schedule.",
        )

    try:
        metadata = application.extensions["scanner"].breach_db.get_metadata()
        stale = application.extensions["scanner"].breach_db.is_stale(max_age_days)
    except Exception as exc:
        add("FAIL", "HHS snapshot", f"Unavailable or invalid: {exc}")
    else:
        detail = (
            f"{metadata.get('reports_total', 0):,} reports; retrieved "
            f"{metadata.get('retrieved_at') or 'unknown'}."
        )
        if max_age_days > 0 and stale:
            add(
                "WARN",
                "HHS snapshot",
                detail + " Snapshot is stale; automatic refresh will be attempted on requests.",
            )
        else:
            add("PASS", "HHS snapshot", detail)

    report_dir = Path(config.get("REPORT_DIR") or DEFAULT_REPORT_DIR)
    if report_dir.is_dir() and os.access(report_dir, os.W_OK):
        add("PASS", "Report directory", f"Report directory exists and is writable: {report_dir}")
    elif report_dir.is_dir():
        add("FAIL", "Report directory", f"Directory exists but is not writable: {report_dir}")
    else:
        add("FAIL", "Report directory", f"Directory does not exist: {report_dir}")

    return checks


app = create_app()


def main():
    parser = argparse.ArgumentParser(
        description="BreachVerdict — HIPAA Vendor Risk Scanner"
    )
    subparsers = parser.add_subparsers(dest="command")
    serve_parser = subparsers.add_parser("serve", help="run the local web server")
    serve_parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    serve_parser.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", "5000"))
    )
    serve_parser.add_argument("--debug", action="store_true", default=_env_flag("FLASK_DEBUG"))

    create_parser = subparsers.add_parser(
        "create-license", help="activate a local license without a payment provider"
    )
    create_parser.add_argument("email")
    create_parser.add_argument(
        "--key", help="license key to use; a random key is generated if omitted"
    )
    create_parser.add_argument("--product-key", default="local")
    subparsers.add_parser(
        "create-flutterwave-plan",
        help="create the monthly Flutterwave payment plan using configured env vars",
    )
    subparsers.add_parser(
        "preflight",
        help="check production configuration before launch",
    )
    args = parser.parse_args()

    if args.command == "create-license":
        key = args.key or secrets.token_urlsafe(24)
        store = app.extensions["license_store"]
        if not store.activate(args.email, key, args.product_key):
            parser.error("Enter a valid email and a non-empty license key.")
        print(f"Activated local license for {args.email}.")
        print(f"License key: {key}")
        return 0

    if args.command == "create-flutterwave-plan":
        secret_key = str(app.config.get("FLUTTERWAVE_SECRET_KEY") or "").strip()
        if not secret_key:
            print("FLUTTERWAVE_SECRET_KEY is not set.")
            return 2
        raw_amount = app.config.get("FLUTTERWAVE_AMOUNT")
        if raw_amount in (None, ""):
            raw_amount = app.config.get("MONTHLY_PRICE_USD") or 79
        try:
            amount = flutterwave._amount_text(raw_amount)
        except flutterwave.FlutterwaveError as exc:
            print(f"Invalid Flutterwave amount: {exc}")
            return 2
        try:
            plan = flutterwave.create_payment_plan(
                secret_key,
                name=f"{app.config['BRAND_NAME']} Monthly",
                amount=amount,
                currency=app.config.get("FLUTTERWAVE_CURRENCY") or "USD",
                interval="monthly",
            )
        except flutterwave.FlutterwaveError as exc:
            print(f"Flutterwave plan creation failed: {exc}")
            return 1
        print("Flutterwave payment plan created.")
        print(f"Plan ID: {plan.get('id')}")
        print(f"Name: {plan.get('name')}")
        print(f"Amount: {plan.get('amount')} {plan.get('currency')}")
        print(f"Interval: {plan.get('interval')}")
        print("Set FLUTTERWAVE_PAYMENT_PLAN_ID in Render to this Plan ID.")
        return 0

    if args.command == "preflight":
        checks = production_preflight(app)
        for check in checks:
            print(f"[{check['status']}] {check['item']}: {check['detail']}")
        failures = sum(1 for check in checks if check["status"] == "FAIL")
        warnings = sum(1 for check in checks if check["status"] == "WARN")
        passed = len(checks) - failures - warnings
        print(f"\nSummary: {passed} passed, {warnings} warnings, {failures} failures")
        return 1 if failures else 0

    if args.command == "serve":
        host, port, debug = args.host, args.port, args.debug
    else:
        host = os.environ.get("HOST", "127.0.0.1")
        port = int(os.environ.get("PORT", "5000"))
        debug = _env_flag("FLASK_DEBUG")
    app.run(host=host, port=port, debug=debug, use_reloader=debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
