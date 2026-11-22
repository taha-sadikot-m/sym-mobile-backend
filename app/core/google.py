"""Checking a Google ID token (spec 8: Google sign-in).

The app signs in with Google on the phone and sends us the ID token Google gave it. We check Google's
signature against its published keys, that the token was issued for one of our OAuth clients, that it hasn't
expired, and that Google has verified the email. Only then is the email trusted.
"""

import asyncio
from dataclasses import dataclass
from typing import Any

import jwt

GOOGLE_KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ("accounts.google.com", "https://accounts.google.com")


class GoogleTokenError(Exception):
    pass


@dataclass(frozen=True)
class GoogleIdentity:
    subject: str
    email: str
    name: str


_keys: jwt.PyJWKClient | None = None


def _key_client() -> jwt.PyJWKClient:
    """One shared client, so Google's keys are fetched once and cached (they rotate every few days)."""
    global _keys
    if _keys is None:
        _keys = jwt.PyJWKClient(GOOGLE_KEYS_URL, cache_keys=True, lifespan=6 * 60 * 60, timeout=10)
    return _keys


def _signing_key(token: str) -> Any:
    return _key_client().get_signing_key_from_jwt(token).key


def read_claims(token: str, key: Any, audiences: list[str]) -> GoogleIdentity:
    """The identity in a Google ID token signed with `key`, or GoogleTokenError."""
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=audiences,
            issuer=ISSUERS,
            leeway=30,
            options={"require": ["sub", "email", "exp", "iat", "aud", "iss"]},
        )
    except jwt.PyJWTError as error:
        raise GoogleTokenError(str(error)) from error
    if claims.get("email_verified") not in (True, "true"):
        raise GoogleTokenError("Google hasn't verified this email")
    email = str(claims["email"]).strip()
    if "@" not in email:
        raise GoogleTokenError("no email in the token")
    name = str(claims.get("name") or claims.get("given_name") or "").strip()
    return GoogleIdentity(subject=str(claims["sub"]), email=email, name=name[:120])


async def verify_id_token(token: str, audiences: list[str]) -> GoogleIdentity:
    if not audiences:
        raise GoogleTokenError("Google sign-in isn't set up")
    try:
        # Fetching Google's keys is blocking network I/O (cached after the first call).
        key = await asyncio.to_thread(_signing_key, token)
    except jwt.PyJWTError as error:
        raise GoogleTokenError(str(error)) from error
    return read_claims(token, key, audiences)
