"""Google sign-in (spec 8): accounts sign in, new students add details first, and tokens are checked."""

import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

from app.core import google
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import Profile
from app.web.users import users
from tests.test_student_auth import PASSWORD, auth, client, insert_web_user, sign_up

__all__ = ["client"]

WEB_CLIENT = "1234-web.apps.googleusercontent.com"
GOOGLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def google_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        get_settings(), "google_client_ids", f"{WEB_CLIENT}, 1234-android.apps.googleusercontent.com"
    )
    monkeypatch.setattr(google, "_signing_key", lambda token: GOOGLE_KEY.public_key())


def id_token(email: str = "meera@gmail.com", *, key: Any = GOOGLE_KEY, **claims: object) -> str:
    now = int(time.time())
    payload = {
        "iss": "https://accounts.google.com",
        "aud": WEB_CLIENT,
        "sub": "1098765",
        "email": email,
        "email_verified": True,
        "name": "Meera Iyer",
        "iat": now,
        "exp": now + 3600,
    } | claims
    return jwt.encode(payload, key, algorithm="RS256")


async def google_details(client: httpx.AsyncClient, ticket: str, **extra: object) -> httpx.Response:
    body = {
        "ticket": ticket,
        "full_name": "Meera Iyer",
        "age": 16,
        "institution": "Chettinad Vidyashram",
    } | extra
    return await client.post("/v1/auth/google/complete", json=body)


async def test_a_new_student_adds_details_then_is_signed_in_without_a_password(
    client: httpx.AsyncClient,
) -> None:
    first = await client.post("/v1/auth/google", json={"id_token": id_token()})
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["status"], body["email"], body["full_name"], body["access_token"]) == (
        "needs_details",
        "meera@gmail.com",
        "Meera Iyer",
        None,
    )

    made = await google_details(client, body["ticket"], username="meera_i")
    assert made.status_code == 201, made.text
    me = (await client.get("/v1/me", headers=auth(made.json()))).json()
    assert (me["email"], me["email_verified"], me["has_password"], me["username"], me["age"]) == (
        "meera@gmail.com",
        True,
        False,
        "meera_i",
        16,
    )
    assert me["consent_status"] == "pending"  # under 18: the same consent step as email sign-up
    async with SessionLocal() as session:
        row = (await session.execute(select(users).where(users.c.email == "meera@gmail.com"))).one()
    assert row.password.startswith("!") and row.is_active

    # Next time Google signs them straight in; the ticket can't make a second account.
    again = await client.post("/v1/auth/google", json={"id_token": id_token()})
    assert again.json()["status"] == "signed_in" and again.json()["access_token"]
    twice = await google_details(client, body["ticket"])
    assert twice.status_code == 409


async def test_existing_email_accounts_sign_in_with_google(client: httpx.AsyncClient) -> None:
    await insert_web_user("arjun@school.in")
    response = await client.post("/v1/auth/google", json={"id_token": id_token("Arjun@School.in")})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "signed_in"
    me = (await client.get("/v1/me", headers=auth(response.json()))).json()
    assert (me["email"], me["has_password"]) == ("arjun@school.in", True)
    # Their password still works as before.
    password = await client.post("/v1/auth/sign-in", json={"email": "arjun@school.in", "password": PASSWORD})
    assert password.status_code == 200


async def test_an_unconfirmed_sign_up_loses_its_password_when_the_real_owner_uses_google(
    client: httpx.AsyncClient,
) -> None:
    # Someone signs up with Meera's email but never confirms it.
    assert (await sign_up(client, "meera@gmail.com")).status_code == 201
    response = await client.post("/v1/auth/google", json={"id_token": id_token()})
    assert response.json()["status"] == "signed_in"
    squatter = await client.post("/v1/auth/sign-in", json={"email": "meera@gmail.com", "password": PASSWORD})
    assert squatter.status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(id_token(key=OTHER_KEY), id="not signed by Google"),
        pytest.param(id_token(aud="someone-else.apps.googleusercontent.com"), id="another app's token"),
        pytest.param(id_token(iss="https://evil.example"), id="wrong issuer"),
        pytest.param(id_token(exp=int(time.time()) - 600), id="expired"),
        pytest.param(id_token(email_verified=False), id="email not verified by Google"),
    ],
)
async def test_bad_tokens_are_refused(client: httpx.AsyncClient, token: str) -> None:
    response = await client.post("/v1/auth/google", json={"id_token": token})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "google_invalid"


async def test_website_only_accounts_still_cannot_use_the_app(client: httpx.AsyncClient) -> None:
    await insert_web_user("staff@symedu.in", user_type="ADMIN")
    response = await client.post("/v1/auth/google", json={"id_token": id_token("staff@symedu.in")})
    assert response.status_code == 403


async def test_switched_off_until_the_client_ids_are_set(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "google_client_ids", "")
    response = await client.post("/v1/auth/google", json={"id_token": id_token()})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "google_off"


async def test_a_forged_ticket_is_refused(client: httpx.AsyncClient) -> None:
    forged = jwt.encode(
        {
            "typ": "google_signup",
            "iss": "sym-mobile",
            "email": "x@y.in",
            "gsub": "1",
            "iat": 1,
            "exp": 9999999999,
        },
        "not-the-server-secret-not-the-server-secret",
        algorithm="HS256",
    )
    response = await google_details(client, forged)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "ticket_expired"


async def test_google_students_delete_their_account_by_confirming_with_google(
    client: httpx.AsyncClient,
) -> None:
    ticket = (await client.post("/v1/auth/google", json={"id_token": id_token()})).json()["ticket"]
    tokens = (await google_details(client, ticket)).json()
    headers = auth(tokens)

    wrong = await client.request(
        "DELETE", "/v1/me", headers=headers, json={"google_id_token": id_token("someone@gmail.com")}
    )
    assert wrong.json()["detail"]["code"] == "google_wrong_account"
    no_proof = await client.request("DELETE", "/v1/me", headers=headers, json={})
    assert no_proof.status_code == 400
    done = await client.request("DELETE", "/v1/me", headers=headers, json={"google_id_token": id_token()})
    assert done.status_code == 204
    async with SessionLocal() as session:
        assert await session.scalar(select(Profile.user_id)) is None


async def test_password_accounts_still_need_the_password_to_delete(client: httpx.AsyncClient) -> None:
    await insert_web_user("arjun@school.in")
    tokens = (await client.post("/v1/auth/google", json={"id_token": id_token("arjun@school.in")})).json()
    refused = await client.request(
        "DELETE", "/v1/me", headers=auth(tokens), json={"google_id_token": id_token("arjun@school.in")}
    )
    assert refused.json()["detail"]["code"] == "password_wrong"
