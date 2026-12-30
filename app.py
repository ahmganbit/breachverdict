import argparse
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timezone
from html import escape as html_escape
from pathlib import Path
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
from license_store import (
    EMAIL_PATTERN,
    LicenseStoreError,
    create_license_store,
)
from pdf_generator import DEFAULT_REPORT_DIR, generate_pdf
from scanner import VENDOR_TYPES, VendorRiskScanner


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
        LEGAL_ENTITY_NAME=os.environ.get("LEGAL_ENTITY_NAME", ""),
        BRAND_NAME=os.environ.get("BRAND_NAME", "BreachVerdict"),
        SITE_URL=os.environ.get("SITE_URL", ""),
        MONTHLY_PRICE_USD=_env_int("MONTHLY_PRICE_USD", 79, 1),
        TRUST_PROXY=_env_flag("TRUST_PROXY"),
    )
    if config:
        app.config.update(config)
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

    def build_structured_data() -> dict:
        base = site_base_url()
        brand = app.config["BRAND_NAME"]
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
                    "url": _configured_url(app.config.get("PAYHIP_CHECKOUT_URL"))
                    or base,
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

    def send_email(to: str, subject: str, html: str) -> None:
        resend_key = app.config.get("RESEND_API_KEY")
        if not resend_key:
            app.logger.info("[EMAIL SIMULATED] To: %s | Subject: %s", to, subject)
            return
        try:
            import resend

            resend.api_key = resend_key
            resend.Emails.send(
                {
                    "from": app.config.get("FROM_EMAIL")
                    or f"{app.config['BRAND_NAME']} <noreply@yourdomain.com>",
                    "to": to,
                    "subject": subject,
                    "html": (
                        '<div style="font-family:system-ui;max-width:600px">'
                        f"{html}</div>"
                    ),
                }
            )
        except Exception:
            app.logger.exception("Email delivery failed for subject '%s'", subject)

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
                "<p>You can reactivate anytime from your Payhip account.</p>"
            ),
        )

    @app.context_processor
    def inject_template_globals():
        support_email = (app.config.get("SUPPORT_EMAIL") or "").strip()
        legal_entity = (app.config.get("LEGAL_ENTITY_NAME") or "").strip()
        return {
            "checkout_url": _configured_url(app.config.get("PAYHIP_CHECKOUT_URL")),
            "support_email": support_email if EMAIL_PATTERN.match(support_email) else "",
            "data_meta": snapshot_metadata(),
            "vendor_types": VENDOR_TYPES,
            "preview_limit": int(app.config.get("PUBLIC_PREVIEW_LIMIT") or 0),
            "legal_entity_name": legal_entity
            or f"the operator of {app.config['BRAND_NAME']}",
            "brand_name": app.config["BRAND_NAME"],
            "site_url": site_base_url(),
            "monthly_price": int(app.config["MONTHLY_PRICE_USD"]),
            "faq_items": FAQ_ITEMS,
            "structured_data": build_structured_data(),
        }

    @app.before_request
    def check_license_status():
        if not session.get("licensed"):
            return None
        if (
            request.path.startswith("/payhip-")
            or request.path
            in {
                "/healthz",
                "/test-scraper",
                "/privacy",
                "/terms",
                "/refund-policy",
                "/sample-report.pdf",
                "/preview-scan",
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
        try:
            valid = verify_payhip_license(email, license_key)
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
            "Disallow: /activate",
            "Disallow: /logout",
            "Disallow: /payhip-",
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
- Checkout and license delivery are handled through Payhip.

## Important limitations

- This is a screening aid, not legal advice, a security assessment, or a HIPAA
  compliance determination.
- Do not enter protected health information (PHI) or patient data. Use vendor and
  organization names only.
- A missing breach report does not prove that a vendor is secure or compliant.

## Key pages

- [Home and free preview]({base}/)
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
            "RESEND_API_KEY is not set; application emails are simulated. Payhip still sends license keys.",
        )
    elif not from_email or "yourdomain.com" in from_email.lower():
        add(
            "FAIL",
            "Branded email",
            "RESEND_API_KEY is set but FROM_EMAIL is missing or still uses the placeholder yourdomain.com address.",
        )
    else:
        add("PASS", "Branded email", f"Resend configured with sender {from_email}.")

    if config.get("COOKIE_SECURE"):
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
        "create-license", help="activate a local license without Payhip"
    )
    create_parser.add_argument("email")
    create_parser.add_argument(
        "--key", help="license key to use; a random key is generated if omitted"
    )
    create_parser.add_argument("--product-key", default="local")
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
