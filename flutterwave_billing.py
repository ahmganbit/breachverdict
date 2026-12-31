"""Flutterwave v3 hosted checkout, subscription plans, and verification.

The app uses Flutterwave's server-side secret key for creating the hosted
checkout and verifying transactions. Webhooks are authenticated by comparing
Flutterwave's ``verif-hash`` header with the configured webhook secret hash.
"""

from __future__ import annotations

import hmac
from decimal import Decimal, InvalidOperation

import requests


FLUTTERWAVE_API_BASE = "https://api.flutterwave.com/v3"


class FlutterwaveError(RuntimeError):
    """A Flutterwave API or transport failure."""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def _auth_headers(secret_key: str) -> dict:
    secret_key = (secret_key or "").strip()
    if not secret_key:
        raise FlutterwaveError("Flutterwave secret key is not configured.")
    return {
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": "application/json",
    }


def _amount_text(value) -> str:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise FlutterwaveError("The Flutterwave amount is invalid.") from None
    if amount <= 0:
        raise FlutterwaveError("The Flutterwave amount must be positive.")
    return format(amount.normalize(), "f")


def _payload(response, action: str) -> dict:
    if response.status_code == 429 or response.status_code >= 500:
        raise FlutterwaveError(
            f"Flutterwave {action} is temporarily unavailable.",
            retryable=True,
        )
    try:
        payload = response.json()
    except ValueError:
        raise FlutterwaveError(
            f"Flutterwave {action} returned an invalid response.",
            retryable=True,
        ) from None
    if not isinstance(payload, dict):
        raise FlutterwaveError(f"Flutterwave {action} returned an invalid response.")
    if response.status_code >= 400 or str(payload.get("status", "")).lower() != "success":
        message = str(payload.get("message") or f"HTTP {response.status_code}")
        raise FlutterwaveError(f"Flutterwave {action} failed: {message[:200]}")
    return payload


def _post(url: str, *, action: str, timeout: int = 20, **kwargs) -> dict:
    try:
        response = requests.post(url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise FlutterwaveError(
            f"Could not reach Flutterwave while trying {action}.",
            retryable=True,
        ) from exc
    return _payload(response, action)


def _get(url: str, *, action: str, timeout: int = 15, **kwargs) -> dict:
    try:
        response = requests.get(url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise FlutterwaveError(
            f"Could not reach Flutterwave while trying {action}.",
            retryable=True,
        ) from exc
    return _payload(response, action)


def create_payment_plan(
    secret_key: str,
    *,
    name: str,
    amount,
    currency: str = "USD",
    interval: str = "monthly",
    duration: int | None = None,
    timeout: int = 20,
) -> dict:
    """Create an indefinite (unless duration is set) recurring Flutterwave plan."""
    payload = {
        "name": (name or "").strip() or "Monthly subscription",
        "interval": (interval or "monthly").strip(),
        "amount": float(_amount_text(amount)),
        "currency": ((currency or "USD").strip().upper()),
    }
    if duration is not None:
        payload["duration"] = int(duration)
    response = _post(
        f"{FLUTTERWAVE_API_BASE}/payment-plans",
        action="payment plan creation",
        headers=_auth_headers(secret_key),
        json=payload,
        timeout=timeout,
    )
    data = response.get("data")
    if not isinstance(data, dict) or not data.get("id"):
        raise FlutterwaveError("Flutterwave did not return a payment plan ID.")
    return data


def create_checkout(
    secret_key: str,
    *,
    tx_ref: str,
    amount,
    currency: str,
    redirect_url: str,
    customer_email: str,
    payment_plan,
    title: str,
    description: str = "",
    meta: dict | None = None,
    timeout: int = 20,
) -> str:
    """Create a hosted Flutterwave Checkout link for the first plan charge."""
    plan = str(payment_plan or "").strip()
    if not plan.isdigit():
        raise FlutterwaveError("Flutterwave payment plan ID is missing or invalid.")
    payload = {
        "tx_ref": (tx_ref or "").strip(),
        "amount": _amount_text(amount),
        "currency": (currency or "USD").strip().upper(),
        "redirect_url": redirect_url,
        "customer": {"email": customer_email},
        "payment_plan": int(plan),
        "customizations": {"title": title},
    }
    if description:
        payload["customizations"]["description"] = description
    if meta:
        payload["meta"] = meta
    response = _post(
        f"{FLUTTERWAVE_API_BASE}/payments",
        action="checkout creation",
        headers=_auth_headers(secret_key),
        json=payload,
        timeout=timeout,
    )
    data = response.get("data")
    link = data.get("link") if isinstance(data, dict) else ""
    if not isinstance(link, str) or not link.startswith("https://"):
        raise FlutterwaveError("Flutterwave did not return a valid checkout link.")
    return link


def verify_transaction(secret_key: str, transaction_id, timeout: int = 15) -> dict:
    """Verify a transaction server-side using Flutterwave's verify endpoint."""
    transaction_id = str(transaction_id or "").strip()
    if not transaction_id.isdigit():
        raise FlutterwaveError("Flutterwave transaction ID is invalid.")
    response = _get(
        f"{FLUTTERWAVE_API_BASE}/transactions/{transaction_id}/verify",
        action="transaction verification",
        headers=_auth_headers(secret_key),
        timeout=timeout,
    )
    data = response.get("data")
    if not isinstance(data, dict):
        raise FlutterwaveError("Flutterwave returned an invalid transaction.")
    return data


def webhook_signature_matches(secret_hash: str, signature: str) -> bool:
    """Compare Flutterwave's verif-hash header with the configured secret hash."""
    expected = (secret_hash or "").strip()
    supplied = (signature or "").strip()
    return bool(expected and supplied and hmac.compare_digest(expected, supplied))


def amount_at_least(paid, expected) -> bool:
    """Return True when a verified payment covers the expected amount."""
    try:
        return Decimal(str(paid)) >= Decimal(str(expected))
    except (InvalidOperation, ValueError):
        return False
