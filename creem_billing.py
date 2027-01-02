"""Creem merchant-of-record checkout, subscription, and webhook helpers.

Creem is the legal seller and handles payment methods, tax, receipts, and
customer billing management. BreachVerdict verifies Creem's signed redirects
and webhooks, then issues and revokes its own license records.
"""

from __future__ import annotations

import hashlib
import hmac
from urllib.parse import parse_qsl, quote

import requests


CREEM_API_BASE = "https://api.creem.io"
CREEM_TEST_API_BASE = "https://test-api.creem.io"


class CreemError(RuntimeError):
    """A Creem API or transport failure."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def api_base(test_mode: bool = False) -> str:
    """Return the documented REST endpoint for the selected environment."""
    return CREEM_TEST_API_BASE if test_mode else CREEM_API_BASE


def _auth_headers(api_key: str) -> dict:
    api_key = (api_key or "").strip()
    if not api_key:
        raise CreemError("Creem API key is not configured.")
    return {
        "x-api-key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _payload(response, action: str) -> dict:
    if response.status_code == 429 or response.status_code >= 500:
        raise CreemError(
            f"Creem {action} is temporarily unavailable.",
            retryable=True,
        )
    try:
        payload = response.json()
    except ValueError:
        raise CreemError(
            f"Creem {action} returned an invalid response.",
            retryable=True,
        ) from None
    if not isinstance(payload, dict):
        raise CreemError(f"Creem {action} returned an invalid response.")
    if response.status_code >= 400:
        message = payload.get("message") or payload.get("error")
        detail = f": {str(message)[:200]}" if message else ""
        raise CreemError(
            f"Creem {action} failed (HTTP {response.status_code}){detail}."
        )
    return payload


def _get(url: str, *, action: str, timeout: int = 15, **kwargs) -> dict:
    try:
        response = requests.get(url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise CreemError(
            f"Could not reach Creem while trying {action}.",
            retryable=True,
        ) from exc
    return _payload(response, action)


def _post(url: str, *, action: str, timeout: int = 20, **kwargs) -> dict:
    try:
        response = requests.post(url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise CreemError(
            f"Could not reach Creem while trying {action}.",
            retryable=True,
        ) from exc
    return _payload(response, action)


def create_checkout(
    api_key: str,
    *,
    product_id: str,
    success_url: str,
    customer_email: str = "",
    request_id: str = "",
    test_mode: bool = False,
    timeout: int = 20,
) -> str:
    """Create a hosted checkout session for the configured subscription."""
    product_id = (product_id or "").strip()
    success_url = (success_url or "").strip()
    if not product_id:
        raise CreemError("Creem product ID is not configured.")
    if not success_url.startswith(("https://", "http://")):
        raise CreemError("Creem success URL is invalid.")
    payload = {
        "product_id": product_id,
        "success_url": success_url,
    }
    if (request_id or "").strip():
        payload["request_id"] = request_id.strip()
    if (customer_email or "").strip():
        payload["customer"] = {"email": customer_email.strip()}
    response = _post(
        f"{api_base(test_mode)}/v1/checkouts",
        action="checkout creation",
        headers=_auth_headers(api_key),
        json=payload,
        timeout=timeout,
    )
    checkout_url = response.get("checkout_url")
    if not isinstance(checkout_url, str) or not checkout_url.startswith("https://"):
        raise CreemError("Creem did not return a valid checkout link.")
    if not str(response.get("id") or "").strip():
        raise CreemError("Creem did not return a checkout session ID.")
    return checkout_url


def retrieve_checkout(
    api_key: str,
    checkout_id: str,
    *,
    test_mode: bool = False,
    timeout: int = 15,
) -> dict:
    """Retrieve the authoritative checkout object for a returned session."""
    checkout_id = str(checkout_id or "").strip()
    if not checkout_id:
        raise CreemError("Creem checkout ID is invalid.")
    response = _get(
        f"{api_base(test_mode)}/v1/checkouts",
        action="checkout verification",
        headers=_auth_headers(api_key),
        params={"checkout_id": checkout_id},
        timeout=timeout,
    )
    if not str(response.get("id") or "").strip():
        raise CreemError("Creem returned an invalid checkout.")
    return response


def retrieve_subscription(
    api_key: str,
    subscription_id: str,
    *,
    test_mode: bool = False,
    timeout: int = 15,
) -> dict:
    """Retrieve current subscription state from Creem."""
    subscription_id = str(subscription_id or "").strip()
    if not subscription_id:
        raise CreemError("Creem subscription ID is invalid.")
    response = _get(
        f"{api_base(test_mode)}/v1/subscriptions",
        action="subscription verification",
        headers=_auth_headers(api_key),
        params={"subscription_id": subscription_id},
        timeout=timeout,
    )
    if not str(response.get("id") or "").strip():
        raise CreemError("Creem returned an invalid subscription.")
    return response


def retrieve_product(
    api_key: str,
    product_id: str,
    *,
    test_mode: bool = False,
    timeout: int = 15,
) -> dict:
    """Retrieve a product for configuration and launch verification."""
    product_id = str(product_id or "").strip()
    if not product_id:
        raise CreemError("Creem product ID is invalid.")
    response = _get(
        f"{api_base(test_mode)}/v1/products/{quote(product_id, safe='')}",
        action="product verification",
        headers=_auth_headers(api_key),
        timeout=timeout,
    )
    if str(response.get("id") or "").strip() != product_id:
        raise CreemError("Creem returned an unexpected product.")
    return response


def generate_customer_billing_link(
    api_key: str,
    customer_id: str,
    *,
    test_mode: bool = False,
    timeout: int = 15,
) -> str:
    """Generate a signed-in Creem customer portal link for billing changes."""
    customer_id = str(customer_id or "").strip()
    if not customer_id:
        raise CreemError("Creem customer ID is invalid.")
    response = _post(
        f"{api_base(test_mode)}/v1/customers/billing",
        action="customer portal link generation",
        headers=_auth_headers(api_key),
        json={"customer_id": customer_id},
        timeout=timeout,
    )
    link = response.get("customer_portal_link")
    if not isinstance(link, str) or not link.startswith("https://"):
        raise CreemError("Creem did not return a valid customer portal link.")
    return link


def webhook_signature_matches(secret: str, payload, signature: str) -> bool:
    """Verify Creem's HMAC-SHA256 signature over the exact request body."""
    secret = (secret or "").strip()
    supplied = (signature or "").strip().lower()
    if not secret or not supplied:
        return False
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if payload is None:
        payload = b""
    expected = hmac.new(secret.encode("utf-8"), bytes(payload), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, supplied)


def redirect_signature_matches(raw_query: str, api_key: str) -> bool:
    """Verify the signed query string Creem appends to our success URL.

    Parameter order is part of the signed input. Empty and literal ``null``
    values are excluded by Creem, and the API key is appended as the salt.
    """
    api_key = (api_key or "").strip()
    raw_query = (raw_query or "").lstrip("?")
    if not raw_query or not api_key:
        return False
    signature = ""
    parts = []
    for key, value in parse_qsl(raw_query, keep_blank_values=False):
        if key == "signature":
            if signature:
                return False
            signature = value
            continue
        if value in (None, "", "null"):
            continue
        parts.append(f"{key}={value}")
    if not signature:
        return False
    parts.append(f"salt={api_key}")
    expected = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return hmac.compare_digest(signature.lower(), expected)
