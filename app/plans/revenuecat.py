"""RevenueCat, for Google Play purchases (and the App Store later) (founder C6c).

The app buys through Google Play with RevenueCat's SDK, logged in with the student's user id. RevenueCat then
calls our webhook for every change (purchase, renewal, cancellation, expiry), and app.plans.billing updates
the entitlement. With the secret API key set, the app can also ask us to look the student up right after
buying, so the plan switches on at once instead of waiting for the webhook.

Off until REVENUECAT_WEBHOOK_AUTH is set.
"""

import hmac
import logging
from typing import Any
from urllib.parse import quote

import httpx

from app.core.config import get_settings

log = logging.getLogger("sym.revenuecat")

API = "https://api.revenuecat.com/v1"


class RevenueCatError(Exception):
    """RevenueCat refused or couldn't be reached."""


def configured() -> bool:
    return bool(get_settings().revenuecat_webhook_auth)


def verify_authorization(header: str | None) -> bool:
    """RevenueCat sends the Authorization header value set in its dashboard, unchanged."""
    expected = get_settings().revenuecat_webhook_auth
    if not expected or not header:
        return False
    candidates = (header, header.removeprefix("Bearer ").strip())
    return any(hmac.compare_digest(expected.encode(), value.encode()) for value in candidates)


async def fetch_subscriber(app_user_id: str) -> dict[str, Any]:
    """The student's purchases as RevenueCat knows them (`subscriber.subscriptions`, `non_subscriptions`)."""
    key = get_settings().revenuecat_secret_api_key
    if not key:
        raise RevenueCatError("No RevenueCat secret API key")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                f"{API}/subscribers/{quote(app_user_id, safe='')}", headers={"Authorization": f"Bearer {key}"}
            )
    except httpx.HTTPError as error:
        raise RevenueCatError(f"Couldn't reach RevenueCat: {error}") from error
    if response.status_code >= 300:
        log.error("RevenueCat refused a lookup (%s): %s", response.status_code, response.text[:300])
        raise RevenueCatError(f"RevenueCat refused ({response.status_code})")
    subscriber: dict[str, Any] = response.json().get("subscriber", {})
    return subscriber
