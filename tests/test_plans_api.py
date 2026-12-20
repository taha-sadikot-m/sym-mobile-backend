"""Plans, limits and payments (founder C6, free limits from v3.2 part 7): free limits and the fair-use
cap, the launch offer, Pro feedback and MUN session counting, webhooks, parents paying, cancelling, admin
grants and trial reminders. The weekly reset and the lifetime limits are in test_free_limits.py."""

import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core import daily_limits, email
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.jobs import send_trial_reminders
from app.main import app
from app.models import Entitlement, PlanCredit, Profile, Purchase
from app.models.base import utcnow
from app.plans import entitlements, razorpay
from tests.test_student_auth import PASSWORD, auth, last_code, sign_up

Client = tuple[httpx.AsyncClient, dict[str, str], int]
AdminFactory = Callable[[str], Awaitable[httpx.AsyncClient]]

WEBHOOK_SECRET = "whsec-test-razorpay-secret"
RC_AUTH = "rc-test-authorization-value"


async def _student(client: httpx.AsyncClient, address: str, age: int) -> Client:
    assert (await sign_up(client, address, age=age)).status_code == 201
    verified = await client.post("/v1/auth/verify-email", json={"email": address, "code": last_code(address)})
    headers = auth(verified.json())
    user_id = (await client.get("/v1/me", headers=headers)).json()["id"]
    return client, headers, user_id


@pytest.fixture
async def student() -> AsyncIterator[Client]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield await _student(client, "riya@school.in", 15)


@pytest.fixture
async def child() -> AsyncIterator[Client]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield await _student(client, "kabir@school.in", 11)


@pytest.fixture
async def adult() -> AsyncIterator[Client]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield await _student(client, "meera@college.in", 19)


@pytest.fixture
def payments(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Razorpay and RevenueCat switched on, with Razorpay's API faked. Returns the calls made to it."""
    settings = get_settings()
    for name, value in {
        "razorpay_key_id": "rzp_test_key",
        "razorpay_key_secret": "rzp_test_secret",
        "razorpay_webhook_secret": WEBHOOK_SECRET,
        "razorpay_plan_chanakya_monthly": "plan_chanakya",
        "razorpay_plan_mun_monthly": "plan_mun",
        "revenuecat_webhook_auth": RC_AUTH,
    }.items():
        monkeypatch.setattr(settings, name, value)
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((path, payload))
        made = f"{path.strip('/').split('/')[0][:4]}_{len(calls)}"
        return {"id": made, "short_url": f"https://rzp.io/i/{made}", "status": "created"}

    monkeypatch.setattr(razorpay, "_post", fake_post)
    return calls


async def set_plans(admin: httpx.AsyncClient, **values: Any) -> None:
    response = await admin.put("/admin/api/settings/plans", json={"value": values})
    assert response.status_code == 200, response.text


async def mine(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get("/v1/me/entitlements", headers=headers)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


async def give_plan(user_id: int, plan: str, *, source: str = "promo", days: int = 30) -> None:
    async with SessionLocal() as session:
        session.add(
            Entitlement(
                user_id=user_id,
                plan=plan,
                status="active",
                source=source,
                renews_at=utcnow() + timedelta(days=days),
            )
        )
        await session.commit()


def yesterday() -> str:
    return (entitlements.today() - timedelta(days=1)).isoformat()


# ---------- Chanakya: free sessions and the fair-use cap ----------


async def test_free_student_gets_five_sessions_a_week_then_the_upgrade(student: Client) -> None:
    client, headers, user_id = student
    start = (await mine(client, headers))["features"]["chanakya_try"]
    assert start["allowed"] and start["remaining"] == 5 and start["limit"] == 5 and start["via"] == "free"
    assert start["period"] == "week" and not start["unlimited"]
    for left in (4, 3, 2, 1, 0):
        assert (await daily_limits.take(user_id, "scored_attempts")).remaining == left
    with pytest.raises(HTTPException) as refused:
        await daily_limits.take(user_id, "scored_attempts")
    detail = refused.value.detail
    assert refused.value.status_code == 429
    assert detail["code"] == "daily_limit" and detail["kind"] == "scored_attempts"
    assert detail["reason"] == "weekly_limit" and detail["upgrade"] is True and detail["limit"] == 5
    assert "Monday" in detail["message"] and "Chanakya Unlimited" in detail["message"]
    after = (await mine(client, headers))["features"]["chanakya_try"]
    assert not after["allowed"] and after["remaining"] == 0 and after["upgrade"]
    # Starts again next Monday at 00:00 India time.
    monday = entitlements.week_start(entitlements.today()) + timedelta(days=7)
    assert after["resets_at"] == f"{monday.isoformat()}T00:00:00+05:30"


async def test_translations_share_the_weekly_sessions(student: Client) -> None:
    _client, _headers, user_id = student
    await entitlements.use(user_id, "chanakya_translation")
    await daily_limits.take(user_id, "scored_attempts")
    status = await entitlements.can_use(user_id, "chanakya_try")
    assert status.used == 2 and status.remaining == 3


async def test_unlimited_has_a_quiet_fair_use_cap(student: Client, admin_client: AdminFactory) -> None:
    client, headers, user_id = student
    await set_plans(await admin_client("super_admin"), fair_use_daily_tries=5)
    await give_plan(user_id, "chanakya")
    data = await mine(client, headers)
    assert data["plan"] == "chanakya" and data["status"] == "active"
    assert data["features"]["chanakya_try"]["unlimited"] and data["features"]["chanakya_try"]["via"] == "plan"
    assert (
        data["features"]["shadow_mode"]["allowed"] and data["features"]["model_speech"]["remaining"] is None
    )
    for _ in range(5):
        await daily_limits.take(user_id, "scored_attempts")
    with pytest.raises(HTTPException) as refused:
        await daily_limits.take(user_id, "scored_attempts")
    detail = refused.value.detail
    assert detail["reason"] == "fair_use" and detail["upgrade"] is False
    assert detail["message"] == entitlements.FAIR_USE


async def test_founder_changes_free_tries_and_the_server_follows_at_once(
    student: Client, admin_client: AdminFactory
) -> None:
    client, headers, user_id = student
    for _ in range(5):
        await daily_limits.take(user_id, "scored_attempts")
    assert not (await entitlements.can_use(user_id, "chanakya_try")).allowed
    await set_plans(await admin_client("super_admin"), free_weekly_chanakya_sessions=7)
    status = (await mine(client, headers))["features"]["chanakya_try"]
    assert status["allowed"] and status["limit"] == 7 and status["remaining"] == 2
    assert (await daily_limits.take(user_id, "scored_attempts")).remaining == 1
    usage = (await client.get("/v1/chanakya/usage", headers=headers)).json()
    assert usage["scored_attempts"] == {"used": 6, "limit": 7, "remaining": 1, "period": "week"}


async def test_model_speech_once_a_day_and_shadow_mode_is_unlimited_only(student: Client) -> None:
    client, headers, _ = student
    first = await client.post("/v1/me/entitlements/use", headers=headers, json={"feature": "model_speech"})
    assert first.status_code == 200 and first.json()["status"]["remaining"] == 0
    second = await client.post("/v1/me/entitlements/use", headers=headers, json={"feature": "model_speech"})
    assert second.status_code == 402 and second.json()["detail"]["code"] == "limit_reached"
    shadow = (await mine(client, headers))["features"]["shadow_mode"]
    assert not shadow["allowed"] and shadow["reason"] == "plan_required" and shadow["upgrade"]


# ---------- The launch offer, Pro feedback and MUN sessions ----------


async def test_pro_feedback_counts_once_per_debate(student: Client) -> None:
    client, headers, _ = student

    async def open_report(ref: str) -> httpx.Response:
        return await client.post(
            "/v1/me/entitlements/use", headers=headers, json={"feature": "debate_pro_feedback", "ref": ref}
        )

    first = await open_report("debate-1")
    assert first.status_code == 200 and not first.json()["already"]
    assert first.json()["status"]["remaining"] == 2 and first.json()["status"]["period"] == "day"
    again = await open_report("debate-1")
    assert again.json()["already"] and again.json()["status"]["remaining"] == 2
    for ref in ("debate-2", "debate-3"):
        assert (await open_report(ref)).status_code == 200
    fourth = await open_report("debate-4")
    assert fourth.status_code == 402
    detail = fourth.json()["detail"]
    assert detail["reason"] == "daily_limit" and detail["upgrade"] is True and "tomorrow" in detail["message"]
    assert (await open_report("debate-3")).json()["already"]  # an opened report stays open
    missing_ref = await client.post(
        "/v1/me/entitlements/use", headers=headers, json={"feature": "debate_pro_feedback"}
    )
    assert missing_ref.status_code == 422


async def test_pro_feedback_is_included_in_plans(student: Client, admin_client: AdminFactory) -> None:
    _client, _headers, user_id = student
    await set_plans(await admin_client("super_admin"), free_daily_judge_reports=0)
    status = await entitlements.can_use(user_id, "debate_pro_feedback")
    assert not status.allowed and status.reason == "plan_required"
    await give_plan(user_id, "mun")
    ticket = await entitlements.use(user_id, "debate_pro_feedback", "debate-9")
    assert ticket.status.via == "plan" and ticket.counter is None  # included in the plan, nothing counted


async def test_launch_offer_switches_by_date(student: Client, admin_client: AdminFactory) -> None:
    client, headers, _ = student
    admin = await admin_client("super_admin")
    await set_plans(admin, launch_offer_ends=entitlements.today().isoformat())
    data = await mine(client, headers)
    assert data["launch_offer"]["active"] and data["features"]["mun_single_session"]["via"] == "launch_offer"
    start = await client.post(
        "/v1/me/entitlements/use", headers=headers, json={"feature": "mun_single_session", "ref": "run-1"}
    )
    assert start.status_code == 200
    await set_plans(admin, launch_offer_ends=yesterday())
    data = await mine(client, headers)
    assert not data["launch_offer"]["active"]
    # After the offer: the 5 free sessions for life, untouched by the sessions played during the offer.
    after = data["features"]["mun_single_session"]
    assert after["allowed"] and after["via"] == "free" and after["remaining"] == 5
    assert after["period"] == "lifetime" and after["resets_at"] is None


async def test_mun_sessions_count_at_start_then_packs(student: Client, admin_client: AdminFactory) -> None:
    client, headers, user_id = student
    admin = await admin_client("super_admin")
    await set_plans(admin, launch_offer_ends=yesterday(), mun_sessions_per_month=2)
    await give_plan(user_id, "mun")

    async def start(ref: str) -> httpx.Response:
        return await client.post(
            "/v1/me/entitlements/use", headers=headers, json={"feature": "mun_single_session", "ref": ref}
        )

    assert (await start("run-1")).json()["status"]["remaining"] == 1
    assert (await start("run-1")).json()["already"]  # resuming the same run never counts again
    assert (await start("run-2")).json()["status"]["remaining"] == 0
    full = await start("run-3")
    assert full.status_code == 402 and full.json()["detail"]["reason"] == "monthly_limit"
    granted = await admin.post(
        "/admin/api/plans/credits", json={"email": "riya@school.in", "kind": "mun_session", "quantity": 3}
    )
    assert granted.status_code == 201 and granted.json()["credits"]["mun_session"] == 3
    third = await start("run-3")
    assert third.status_code == 200 and third.json()["status"]["via"] == "pack"
    assert (await mine(client, headers))["credits"]["mun_session"] == 2


async def test_group_mun_waits_for_the_switch(student: Client, admin_client: AdminFactory) -> None:
    client, headers, user_id = student
    assert (await mine(client, headers))["features"]["group_mun"]["reason"] == "not_launched"
    await set_plans(await admin_client("super_admin"), group_mun_enabled=True)
    await give_plan(user_id, "mun")
    data = await mine(client, headers)
    assert data["group_mun_enabled"] and data["features"]["group_mun"]["allowed"]


# ---------- Webhooks ----------


def signed(body: dict[str, Any], secret: str = WEBHOOK_SECRET) -> tuple[bytes, str]:
    raw = json.dumps(body).encode()
    return raw, hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


async def razorpay_hook(
    client: httpx.AsyncClient, body: dict[str, Any], *, event_id: str, secret: str = WEBHOOK_SECRET
) -> httpx.Response:
    raw, signature = signed(body, secret)
    return await client.post(
        "/v1/payments/razorpay/webhook",
        content=raw,
        headers={
            "X-Razorpay-Signature": signature,
            "X-Razorpay-Event-Id": event_id,
            "Content-Type": "application/json",
        },
    )


def subscription_event(event: str, user_id: int, **entity: Any) -> dict[str, Any]:
    sub = {"id": "sub_web_1", "notes": {"user_id": str(user_id), "product": "sym_chanakya_monthly"}} | entity
    return {"event": event, "payload": {"subscription": {"entity": sub}}}


async def test_razorpay_webhook_needs_a_valid_signature(student: Client, payments: list[Any]) -> None:
    client, headers, user_id = student
    trial_end = int((utcnow() + timedelta(days=7)).timestamp())
    body = subscription_event("subscription.authenticated", user_id, start_at=trial_end)
    forged = await razorpay_hook(client, body, event_id="evt_1", secret="not-the-secret")
    assert forged.status_code == 401
    assert (await mine(client, headers))["plan"] == "free"
    unsigned = await client.post("/v1/payments/razorpay/webhook", json=body)
    assert unsigned.status_code == 401

    ok = await razorpay_hook(client, body, event_id="evt_1")
    assert ok.status_code == 200 and ok.json()["outcome"] == "chanakya trial"
    data = await mine(client, headers)
    assert data["plan"] == "chanakya" and data["status"] == "trialing" and data["trial_ends_at"]
    assert data["features"]["chanakya_try"]["unlimited"]
    assert (await razorpay_hook(client, body, event_id="evt_1")).json()["outcome"] == "already processed"

    period_end = int((utcnow() + timedelta(days=37)).timestamp())
    charged = subscription_event("subscription.charged", user_id, current_end=period_end) | {
        "payload": {
            "subscription": {
                "entity": {
                    "id": "sub_web_1",
                    "current_end": period_end,
                    "notes": {"user_id": str(user_id), "product": "sym_chanakya_monthly"},
                }
            },
            "payment": {"entity": {"id": "pay_1", "amount": 25000}},
        }
    }
    assert (await razorpay_hook(client, charged, event_id="evt_2")).json()["outcome"] == "chanakya active"
    data = await mine(client, headers)
    assert data["status"] == "active" and data["offers"][0]["trial_days"] == 0  # one trial per plan
    history = (await client.get("/v1/me/purchases", headers=headers)).json()
    assert {item["status"] for item in history} == {"trial", "paid"}
    assert next(item for item in history if item["status"] == "paid")["amount_inr"] == 250


async def test_pack_paid_by_link_adds_credits_once(student: Client, payments: list[Any]) -> None:
    client, headers, user_id = student
    notes = {"user_id": str(user_id), "product": "sym_pro_feedback_5pack", "parent": "1"}
    payment = {"entity": {"id": "pay_pack_1", "amount": 9900}}
    link = {
        "event": "payment_link.paid",
        "payload": {"payment_link": {"entity": {"id": "plink_1", "notes": notes}}, "payment": payment},
    }
    order = {
        "event": "order.paid",
        "payload": {"order": {"entity": {"id": "order_1", "notes": notes}}, "payment": payment},
    }
    assert (await razorpay_hook(client, link, event_id="evt_a")).json()["outcome"] == "credits added"
    assert (await razorpay_hook(client, order, event_id="evt_b")).json()["outcome"] == "credits already added"
    data = await mine(client, headers)
    assert data["credits"]["pro_feedback"] == 5
    assert data["features"]["debate_pro_feedback"]["remaining"] == 8  # 3 free today + 5 from the pack


async def test_revenuecat_webhook(student: Client, payments: list[Any]) -> None:
    client, headers, user_id = student
    expires = int((utcnow() + timedelta(days=7)).timestamp() * 1000)
    event = {
        "id": "rc_1",
        "type": "INITIAL_PURCHASE",
        "app_user_id": str(user_id),
        "product_id": "sym_chanakya_monthly:monthly",
        "period_type": "TRIAL",
        "expiration_at_ms": expires,
        "store": "PLAY_STORE",
        "environment": "SANDBOX",
        "transaction_id": "GPA.1",
        "price_in_purchased_currency": 0,
    }
    url = "/v1/payments/revenuecat/webhook"
    assert (await client.post(url, json={"event": event})).status_code == 401
    assert (
        await client.post(url, json={"event": event}, headers={"Authorization": "Bearer nope"})
    ).status_code == 401
    ok = await client.post(url, json={"event": event}, headers={"Authorization": RC_AUTH})
    assert ok.status_code == 200 and ok.json()["outcome"] == "chanakya trial"
    data = await mine(client, headers)
    assert data["plan"] == "chanakya" and data["status"] == "trialing"
    plan = data["plans"][0]
    assert plan["source"] == "play" and not plan["cancellable"] and "play.google.com" in plan["manage_url"]

    cancelled = event | {"id": "rc_2", "type": "CANCELLATION"}
    await client.post(url, json={"event": cancelled}, headers={"Authorization": f"Bearer {RC_AUTH}"})
    data = await mine(client, headers)
    assert data["plan"] == "chanakya" and data["status"] == "cancelled"  # stays on until the period ends
    expired = event | {"id": "rc_3", "type": "EXPIRATION", "expiration_at_ms": expires - 8 * 86_400_000}
    await client.post(url, json={"event": expired}, headers={"Authorization": RC_AUTH})
    assert (await mine(client, headers))["plan"] == "free"

    pack = {
        "id": "rc_4",
        "type": "NON_RENEWING_PURCHASE",
        "app_user_id": str(user_id),
        "product_id": "sym_mun_3pack",
        "transaction_id": "GPA.9",
        "price_in_purchased_currency": 149,
    }
    for _ in range(2):  # RevenueCat retries: counted once
        await client.post(url, json={"event": pack}, headers={"Authorization": RC_AUTH})
    assert (await mine(client, headers))["credits"]["mun_session"] == 3


# ---------- Buying, parents, cancelling ----------


async def test_without_keys_payments_are_coming_soon(adult: Client) -> None:
    client, headers, _ = adult
    data = await mine(client, headers)
    assert data["payments"] == {"play": False, "web": False, "parent_link": False}
    assert data["purchase_mode"] == "self"
    chanakya = next(item for item in data["offers"] if item["product_id"] == "sym_chanakya_monthly")
    assert chanakya["price_inr"] == 250 and chanakya["trial_days"] == 7
    assert chanakya["price_line"] == "7 days free, then ₹250 a month. Cancel anytime."
    refused = await client.post(
        "/v1/payments/checkout", headers=headers, json={"product_id": "sym_chanakya_monthly"}
    )
    assert refused.status_code == 503 and refused.json()["detail"]["code"] == "payments_unavailable"


async def test_under_13_cannot_buy_but_can_ask_a_parent(child: Client, payments: list[Any]) -> None:
    client, headers, user_id = child
    assert (await mine(client, headers))["purchase_mode"] == "parent_only"
    for path in ("/v1/payments/checkout", "/v1/payments/razorpay/subscription"):
        refused = await client.post(path, headers=headers, json={"product_id": "sym_chanakya_monthly"})
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "parent_required"
    order = await client.post(
        "/v1/payments/razorpay/order", headers=headers, json={"product_id": "sym_mun_3pack"}
    )
    assert order.status_code == 403
    assert payments == []  # Razorpay was never asked

    no_email = await client.post(
        "/v1/payments/parent-link", headers=headers, json={"product_id": "sym_chanakya_monthly"}
    )
    assert no_email.status_code == 422 and no_email.json()["detail"]["code"] == "parent_email_required"
    sent = await client.post(
        "/v1/payments/parent-link",
        headers=headers,
        json={"product_id": "sym_chanakya_monthly", "parent_email": "kabir.parent@home.in"},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["sent_to"].endswith("@home.in") and "kabir.parent" not in sent.json()["sent_to"]
    path, payload = payments[-1]
    assert path == "/subscriptions" and payload["notes"] == {
        "user_id": str(user_id),
        "product": "sym_chanakya_monthly",
        "parent": "1",
    }
    assert payload["start_at"] > utcnow().timestamp()  # the 7-day trial delays the first charge
    message = email.outbox[-1]
    assert message.to == "kabir.parent@home.in" and "https://rzp.io/i/" in message.text
    assert "7 days free, then ₹250 a month. Cancel anytime." in message.text
    async with SessionLocal() as session:
        purchase = await session.scalar(select(Purchase).where(Purchase.user_id == user_id))
        profile = await session.get(Profile, user_id)
    assert purchase is not None and purchase.status == "link_sent" and purchase.paid_by_parent
    assert profile is not None and profile.parent_email == "kabir.parent@home.in"


async def test_teen_buys_on_the_web_and_cancels_in_one_tap(student: Client, payments: list[Any]) -> None:
    client, headers, user_id = student
    assert (await mine(client, headers))["purchase_mode"] == "self_or_parent"
    checkout = await client.post(
        "/v1/payments/checkout", headers=headers, json={"product_id": "sym_mun_monthly"}
    )
    assert checkout.status_code == 200 and checkout.json()["url"].startswith("https://rzp.io/i/")
    pack = await client.post("/v1/payments/checkout", headers=headers, json={"product_id": "sym_mun_3pack"})
    assert pack.status_code == 200 and payments[-1][0] == "/payment_links"
    assert payments[-1][1]["amount"] == 14900

    period_end = int((utcnow() + timedelta(days=20)).timestamp())
    body = subscription_event(
        "subscription.activated",
        user_id,
        id="sub_mun_1",
        current_end=period_end,
        notes={"user_id": str(user_id), "product": "sym_mun_monthly"},
    )
    await razorpay_hook(client, body, event_id="evt_mun")
    plan = (await mine(client, headers))["plans"][0]
    assert plan["cancellable"] and plan["plan"] == "mun"
    cancelled = await client.post(f"/v1/me/plans/{plan['id']}/cancel", headers=headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["active_until"] is not None
    assert payments[-1] == ("/subscriptions/sub_mun_1/cancel", {"cancel_at_cycle_end": 1})
    data = await mine(client, headers)
    assert data["plan"] == "mun" and data["status"] == "cancelled"  # still on until the period ends


async def test_store_plans_are_cancelled_in_the_store(student: Client) -> None:
    client, headers, user_id = student
    async with SessionLocal() as session:
        row = Entitlement(
            user_id=user_id,
            plan="chanakya",
            status="active",
            source="play",
            external_id=f"rc:{user_id}:sym_chanakya_monthly",
            product_id="sym_chanakya_monthly:monthly",
            renews_at=utcnow() + timedelta(days=10),
        )
        session.add(row)
        await session.commit()
    answer = await client.post(f"/v1/me/plans/{row.id}/cancel", headers=headers)
    assert answer.json()["status"] == "manage_in_store"
    assert "sku=sym_chanakya_monthly&package=" in answer.json()["manage_url"]


# ---------- Admin ----------


async def test_admin_grants_and_revokes_a_school_plan(student: Client, admin_client: AdminFactory) -> None:
    client, headers, _ = student
    analyst = await admin_client("analyst")
    refused = await analyst.post(
        "/admin/api/plans/grants", json={"email": "riya@school.in", "plan": "bundle"}
    )
    assert refused.status_code == 403
    admin = await admin_client("super_admin")
    granted = await admin.post(
        "/admin/api/plans/grants", json={"email": "riya@school.in", "plan": "bundle", "source": "school"}
    )
    assert granted.status_code == 201, granted.text
    data = await mine(client, headers)
    assert data["plan"] == "bundle" and data["plans"][0]["source"] == "school"
    assert data["features"]["mun_single_session"]["allowed"]
    overview = (await analyst.get("/admin/api/plans/overview")).json()
    assert overview["school"] == 1 and overview["paying"]["bundle"] == 0
    listed = (await analyst.get("/admin/api/plans/entitlements", params={"q": "riya"})).json()
    assert listed["total"] == 1 and listed["items"][0]["live"]
    revoked = await admin.post(f"/admin/api/plans/entitlements/{granted.json()['id']}/revoke")
    assert revoked.status_code == 200 and not revoked.json()["live"]
    assert (await mine(client, headers))["plan"] == "free"
    log = (await admin.get("/admin/api/activity")).json()
    actions = {item["action"] for item in log["items"]}
    assert {"plan.granted", "plan.revoked"} <= actions


async def test_plan_settings_are_validated(admin_client: AdminFactory) -> None:
    admin = await admin_client("super_admin")
    bad = await admin.put(
        "/admin/api/settings/plans",
        json={"value": {"daily_chat_messages": 50, "unlimited_daily_chat_messages": 40}},
    )
    assert bad.status_code == 422
    blank = await admin.put("/admin/api/settings/plans", json={"value": {"launch_offer_ends": ""}})
    assert blank.status_code == 200 and blank.json()["value"]["launch_offer_ends"] is None


# ---------- Trial reminders ----------


async def test_trial_reminder_two_days_before_with_the_parent_emailed(student: Client) -> None:
    _client, _headers, user_id = student
    async with SessionLocal() as session:
        profile = await session.get(Profile, user_id)
        assert profile is not None
        profile.parent_email = "riya.parent@home.in"
        session.add(
            Entitlement(
                user_id=user_id,
                plan="chanakya",
                status="trialing",
                source="play",
                external_id="rc:trial",
                product_id="sym_chanakya_monthly:monthly",
                renews_at=utcnow() + timedelta(days=1),
                trial_ends_at=utcnow() + timedelta(days=1),
            )
        )
        session.add(
            Entitlement(
                user_id=user_id,
                plan="mun",
                status="trialing",
                source="play",
                external_id="rc:later",
                renews_at=utcnow() + timedelta(days=5),
                trial_ends_at=utcnow() + timedelta(days=5),
            )
        )
        await session.commit()
    first = await send_trial_reminders()
    assert first == {"reminded": 1, "parents_emailed": 1}
    message = email.outbox[-1]
    assert message.to == "riya.parent@home.in" and "Chanakya Unlimited" in message.subject
    assert "₹250 a month" in message.text
    assert await send_trial_reminders() == {"reminded": 0, "parents_emailed": 0}


async def test_deleting_the_account_removes_plans_and_counters(student: Client) -> None:
    client, headers, user_id = student
    await give_plan(user_id, "chanakya")
    await daily_limits.take(user_id, "scored_attempts")
    deleted = await client.request("DELETE", "/v1/me", headers=headers, json={"password": PASSWORD})
    assert deleted.status_code == 204, deleted.text
    async with SessionLocal() as session:
        assert await session.scalar(select(Entitlement).where(Entitlement.user_id == user_id)) is None
        assert await session.scalar(select(PlanCredit).where(PlanCredit.user_id == user_id)) is None
