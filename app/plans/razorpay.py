"""Razorpay, for web payments and "Ask a parent to pay" (founder C6c).

Subscriptions (with UPI Autopay, cards and e-mandates) for the monthly plans, and one-time orders or payment
links for the packs. Nothing is switched on from the app's side: Razorpay confirms each payment with a signed
webhook and only then does the plan start (app.plans.billing).

Off until RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET and RAZORPAY_WEBHOOK_SECRET are set.
"""

import hashlib
import hmac
import logging
from typing import Any

import httpx

from app.core.config import get_settings

log = logging.getLogger("sym.razorpay")

API = "https://api.razorpay.com/v1"
TOTAL_MONTHS = 120  # Razorpay needs a count; ten years of monthly renewals, cancellable any time


class RazorpayError(Exception):
    """Razorpay refused or couldn't be reached."""


def configured() -> bool:
    settings = get_settings()
    return bool(
        settings.razorpay_key_id and settings.razorpay_key_secret and settings.razorpay_webhook_secret
    )


def plan_id(plan: str) -> str:
    settings = get_settings()
    return {
        "chanakya": settings.razorpay_plan_chanakya_monthly,
        "mun": settings.razorpay_plan_mun_monthly,
    }.get(plan, "")


def verify_signature(body: bytes, signature: str | None) -> bool:
    """Razorpay signs the raw webhook body with HMAC-SHA256 using the webhook secret."""
    secret = get_settings().razorpay_webhook_secret
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


async def _post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{API}{path}", json=payload, auth=(settings.razorpay_key_id, settings.razorpay_key_secret)
            )
    except httpx.HTTPError as error:
        raise RazorpayError(f"Couldn't reach Razorpay: {error}") from error
    if response.status_code >= 300:
        log.error("Razorpay refused %s (%s): %s", path, response.status_code, response.text[:300])
        raise RazorpayError(f"Razorpay refused {path} ({response.status_code})")
    data: dict[str, Any] = response.json()
    return data


async def create_subscription(
    *, plan: str, start_at: int | None, notes: dict[str, str], notify_email: str | None = None
) -> dict[str, Any]:
    """A monthly subscription. `start_at` (unix seconds) in the future is the free trial: the payer authorises
    the mandate now and the first charge happens then. Returns Razorpay's subscription (`id`, `short_url`)."""
    payload: dict[str, Any] = {
        "plan_id": plan_id(plan),
        "total_count": TOTAL_MONTHS,
        "quantity": 1,
        "customer_notify": 1,
        "notes": notes,
    }
    if start_at:
        payload["start_at"] = start_at
    if notify_email:
        payload["notify_info"] = {"notify_email": notify_email}
    return await _post("/subscriptions", payload)


async def cancel_subscription(subscription_id: str) -> dict[str, Any]:
    """Stops renewal at the end of the current period (the plan stays on until then)."""
    return await _post(f"/subscriptions/{subscription_id}/cancel", {"cancel_at_cycle_end": 1})


async def create_order(*, amount_paise: int, receipt: str, notes: dict[str, str]) -> dict[str, Any]:
    """A one-time order for Razorpay Checkout (the web app)."""
    return await _post(
        "/orders", {"amount": amount_paise, "currency": "INR", "receipt": receipt[:40], "notes": notes}
    )


async def create_payment_link(
    *, amount_paise: int, description: str, notes: dict[str, str], email: str | None = None
) -> dict[str, Any]:
    """A hosted payment page (for a pack, paid by the student on the web or by a parent)."""
    payload: dict[str, Any] = {
        "amount": amount_paise,
        "currency": "INR",
        "description": description[:2000],
        "notes": notes,
        "reminder_enable": True,
        "notify": {"email": False, "sms": False},  # we send our own email (app.core.email)
    }
    if email:
        payload["customer"] = {"email": email}
    return_url = get_settings().payments_return_url
    if return_url:
        payload["callback_url"] = return_url
        payload["callback_method"] = "get"
    return await _post("/payment_links", payload)
