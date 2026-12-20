"""Links in emails (v3.2 part 6): unsubscribe, a parent asking for the weekly summary, and the page that opens
a screen of the app ("Practise this again", "Open the full report").

Unsubscribe and summary links carry a signed token (app.core.signing with SECRET_KEY), so nobody can switch
another student's emails on or off by guessing ids. The app page only ever opens screens from APP_SCREENS.
"""

import re
from typing import Literal
from urllib.parse import quote, urlencode

from app.core import signing
from app.core.config import get_settings

DAY = 24 * 60 * 60
UNSUBSCRIBE = "email-unsubscribe"
SUMMARY = "parent-summary"
UNSUBSCRIBE_DAYS = 2 * 365  # an old email's link should still work
SUMMARY_DAYS = 30

Kind = Literal["feedback", "parent_summary"]

# First part of every app path an email may open (expo-router screens of the app).
APP_SCREENS = frozenset({"chanakya", "academy", "debate", "mydebate", "mun", "report", "growth"})
APP_PATH = re.compile(r"^[A-Za-z0-9_.%:-]+(?:/[A-Za-z0-9_.%:-]+)*$")
APP_SCHEME = "symedu"


def _base() -> str:
    return get_settings().public_base_url.rstrip("/")


def _sign(payload: dict[str, object], purpose: str, days: int) -> str:
    return signing.sign(payload, secret=get_settings().secret_key, purpose=purpose, ttl_seconds=days * DAY)


def unsubscribe_url(user_id: int, kind: Kind) -> str:
    token = _sign({"u": user_id, "k": kind}, UNSUBSCRIBE, UNSUBSCRIBE_DAYS)
    return f"{_base()}/email/unsubscribe?t={token}"


def read_unsubscribe(token: str) -> tuple[int, Kind]:
    """(user id, kind) from an unsubscribe token; raises signing.BadToken."""
    claim = signing.unsign(token, secret=get_settings().secret_key, purpose=UNSUBSCRIBE)
    user_id, kind = claim.get("u"), claim.get("k")
    if not isinstance(user_id, int) or kind not in ("feedback", "parent_summary"):
        raise signing.BadToken("bad claim")
    return user_id, kind


def unsubscribe_headers(url: str) -> dict[str, str]:
    """One-click unsubscribe (RFC 8058), which Gmail and Yahoo ask of senders."""
    return {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}


def summary_url(user_id: int, parent_email: str) -> str:
    """The link a parent follows to ask for the weekly summary (works only for the address it was sent to)."""
    token = _sign({"u": user_id, "e": parent_email.strip().lower()}, SUMMARY, SUMMARY_DAYS)
    return f"{_base()}/email/parent-summary?t={token}"


def read_summary(token: str) -> tuple[int, str]:
    claim = signing.unsign(token, secret=get_settings().secret_key, purpose=SUMMARY)
    user_id, address = claim.get("u"), claim.get("e")
    if not isinstance(user_id, int) or not isinstance(address, str) or not address:
        raise signing.BadToken("bad claim")
    return user_id, address


def app_path_allowed(path: str) -> bool:
    return bool(APP_PATH.match(path)) and path.split("/", 1)[0] in APP_SCREENS and ".." not in path


def open_url(path: str, params: dict[str, str] | None = None) -> str:
    """A web page that opens `path` in the app (email apps don't follow symedu:// links)."""
    assert app_path_allowed(path), path
    query = urlencode({key: value for key, value in (params or {}).items() if value})
    return f"{_base()}/open/{path}" + (f"?{query}" if query else "")


def report_path(client_id: str) -> str:
    return f"report/{quote(client_id, safe='')}"
