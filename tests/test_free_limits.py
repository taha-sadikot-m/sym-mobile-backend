"""The v3.2 free limits (part 7): Chanakya's 5 sessions a week from Monday 00:00 India time, 3 full
judge reports a day, and 5 free debates against the AI and 5 Single Player MUN sessions for life. Also: plan
settings saved before this change still load, and paying needs a verified account."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.content.settings import PlanSettings
from app.core import daily_limits
from app.core.db import SessionLocal
from app.main import app
from app.models import AppSetting, Profile
from app.modules.auth.deps import Student
from app.modules.plans import router as plans_router
from app.plans import entitlements
from app.web.users import WebUser
from tests.test_plans_api import give_plan, mine, set_plans
from tests.test_student_auth import auth, signed_up_and_verified

Client = tuple[httpx.AsyncClient, dict[str, str], int]
AdminFactory = Callable[[str], Awaitable[httpx.AsyncClient]]

SUNDAY = date(2026, 12, 20)
MONDAY = date(2026, 12, 21)


@pytest.fixture
async def student() -> AsyncIterator[Client]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        headers = auth(await signed_up_and_verified(client))
        user_id = (await client.get("/v1/me", headers=headers)).json()["id"]
        yield client, headers, user_id


def on_day(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    """Pretend today (India time) is `day` for every limit."""
    monkeypatch.setattr(entitlements, "today", lambda: day)


async def use(client: httpx.AsyncClient, headers: dict[str, str], feature: str, ref: str) -> httpx.Response:
    return await client.post(
        "/v1/me/entitlements/use", headers=headers, json={"feature": feature, "ref": ref}
    )


# ---------- The Monday boundary, India time ----------


def test_the_week_starts_on_monday_at_midnight_india_time() -> None:
    # 23:59:59 on Sunday in India is 18:29:59 UTC; a second later it's Monday.
    assert entitlements.india_day(datetime(2026, 12, 20, 18, 29, 59, tzinfo=UTC)) == SUNDAY
    assert entitlements.india_day(datetime(2026, 12, 20, 18, 30, 0, tzinfo=UTC)) == MONDAY
    assert entitlements.week_start(SUNDAY) == date(2026, 12, 14)
    assert entitlements.week_start(MONDAY) == MONDAY
    assert entitlements.week_start(date(2026, 12, 27)) == MONDAY  # the next Sunday is the same week
    # The counter starts again at Monday 00:00 India time = Sunday 18:30 UTC.
    reset = entitlements.next_reset("week", SUNDAY)
    assert reset is not None and reset.astimezone(UTC) == datetime(2026, 12, 20, 18, 30, tzinfo=UTC)
    assert entitlements.next_reset("week", MONDAY) == entitlements.next_reset("week", date(2026, 12, 27))
    assert entitlements.next_reset("lifetime", SUNDAY) is None


def test_defaults_match_the_founders_table() -> None:
    settings = PlanSettings()
    assert settings.free_weekly_chanakya_sessions == 5
    assert settings.free_daily_judge_reports == 3
    assert (settings.free_ai_debates, settings.free_mun_single_sessions) == (5, 5)
    assert settings.launch_offer_ends is None  # no launch offer unless the admin sets one


async def test_chanakya_sessions_come_back_on_monday(
    student: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, user_id = student
    on_day(monkeypatch, date(2026, 12, 15))  # Tuesday
    for _ in range(3):
        await daily_limits.take(user_id, "scored_attempts")
    on_day(monkeypatch, SUNDAY)  # the same week: still counted
    for _ in range(2):
        await daily_limits.take(user_id, "scored_attempts")
    with pytest.raises(HTTPException) as refused:
        await daily_limits.take(user_id, "scored_attempts")
    assert refused.value.detail["reason"] == "weekly_limit"
    sunday = (await mine(client, headers))["features"]["chanakya_try"]
    assert not sunday["allowed"] and sunday["resets_at"] == "2026-12-21T00:00:00+05:30"

    on_day(monkeypatch, MONDAY)
    monday = (await mine(client, headers))["features"]["chanakya_try"]
    assert monday["allowed"] and monday["used"] == 0 and monday["remaining"] == 5
    assert (await daily_limits.take(user_id, "scored_attempts")).remaining == 4


async def test_unlimited_keeps_a_daily_fair_use_cap(student: Client) -> None:
    _client, _headers, user_id = student
    await give_plan(user_id, "chanakya")
    status = await entitlements.can_use(user_id, "chanakya_try")
    assert status.period == "day" and status.unlimited and status.via == "plan"


# ---------- Full judge reports: 3 a day ----------


async def test_three_judge_reports_a_day_then_packs_then_tomorrow(
    student: Client, monkeypatch: pytest.MonkeyPatch, admin_client: AdminFactory
) -> None:
    client, headers, _ = student
    on_day(monkeypatch, SUNDAY)
    for ref in ("live-1", "ai-1", "live-2"):
        assert (await use(client, headers, "debate_pro_feedback", ref)).status_code == 200
    refused = await use(client, headers, "debate_pro_feedback", "live-3")
    assert refused.status_code == 402 and refused.json()["detail"]["reason"] == "daily_limit"
    # A Pro feedback pack (bought before v3.2) still opens more.
    admin = await admin_client("super_admin")
    granted = await admin.post(
        "/admin/api/plans/credits", json={"email": "riya@school.in", "kind": "pro_feedback", "quantity": 1}
    )
    assert granted.status_code == 201
    from_pack = await use(client, headers, "debate_pro_feedback", "live-3")
    assert from_pack.status_code == 200 and not from_pack.json()["already"]
    assert from_pack.json()["status"]["credits"] == 0  # the pack's one report is used
    on_day(monkeypatch, MONDAY)
    tomorrow = await use(client, headers, "debate_pro_feedback", "live-4")
    assert tomorrow.status_code == 200 and tomorrow.json()["status"]["remaining"] == 2


# ---------- Lifetime limits: Debate the AI and Single Player MUN ----------


async def test_five_free_ai_debates_for_life(student: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers, user_id = student
    start = (await mine(client, headers))["features"]["debate_ai_session"]
    assert start["remaining"] == 5 and start["period"] == "lifetime" and start["resets_at"] is None
    on_day(monkeypatch, SUNDAY)
    for number, left in zip(range(1, 6), (4, 3, 2, 1, 0), strict=True):
        started = await use(client, headers, "debate_ai_session", f"debate-{number}")
        assert started.status_code == 200 and started.json()["status"]["remaining"] == left
    assert (await use(client, headers, "debate_ai_session", "debate-2")).json()["already"]  # resuming is free
    on_day(monkeypatch, MONDAY)  # a new week or day changes nothing
    refused = await use(client, headers, "debate_ai_session", "debate-6")
    detail = refused.json()["detail"]
    assert refused.status_code == 402 and detail["code"] == "limit_reached"
    assert (
        detail["reason"] == "lifetime_limit" and detail["upgrade"] is True and "friends" in detail["message"]
    )
    await give_plan(user_id, "chanakya")
    with_plan = await use(client, headers, "debate_ai_session", "debate-6")
    assert with_plan.status_code == 200 and with_plan.json()["status"]["via"] == "plan"


async def test_five_free_mun_sessions_for_life_then_a_pack(
    student: Client, admin_client: AdminFactory
) -> None:
    client, headers, _ = student
    for number in range(1, 6):
        assert (await use(client, headers, "mun_single_session", f"run-{number}")).status_code == 200
    status = (await mine(client, headers))["features"]["mun_single_session"]
    assert not status["allowed"] and status["reason"] == "lifetime_limit" and status["upgrade"]
    refused = await use(client, headers, "mun_single_session", "run-6")
    assert (
        refused.status_code == 402 and "5 free Single Player sessions" in refused.json()["detail"]["message"]
    )
    admin = await admin_client("super_admin")
    await admin.post(
        "/admin/api/plans/credits", json={"email": "riya@school.in", "kind": "mun_session", "quantity": 3}
    )
    from_pack = await use(client, headers, "mun_single_session", "run-6")
    assert from_pack.status_code == 200 and from_pack.json()["status"]["via"] == "pack"
    assert from_pack.json()["status"]["remaining"] == 2


async def test_the_admin_can_change_the_free_counts(student: Client, admin_client: AdminFactory) -> None:
    client, headers, _ = student
    await set_plans(await admin_client("super_admin"), free_ai_debates=1, free_mun_single_sessions=0)
    features = (await mine(client, headers))["features"]
    assert features["debate_ai_session"]["limit"] == 1
    mun = features["mun_single_session"]
    assert not mun["allowed"] and mun["reason"] == "plan_required"


# ---------- Settings saved before v3.2 ----------


async def test_settings_saved_before_v32_still_load(student: Client, admin_client: AdminFactory) -> None:
    client, headers, _ = student
    old: dict[str, Any] = PlanSettings().model_dump(mode="json")
    for key in ("free_weekly_chanakya_sessions", "free_daily_judge_reports", "free_ai_debates"):
        old.pop(key)
    old.pop("free_mun_single_sessions")
    old |= {"free_daily_chanakya_tries": 3, "free_pro_feedbacks": 5, "launch_offer_ends": "2027-03-31"}
    async with SessionLocal() as session:
        session.add(AppSetting(key="plans", value=old))
        await session.commit()
    data = await mine(client, headers)
    assert data["features"]["chanakya_try"]["limit"] == 5  # the new weekly default
    assert data["launch_offer"]["active"]  # what the admin saved is kept
    admin = await admin_client("super_admin")
    shown = next(item for item in (await admin.get("/admin/api/settings")).json() if item["key"] == "plans")
    assert shown["value"]["free_weekly_chanakya_sessions"] == 5  # new fields can be edited
    assert "free_daily_chanakya_tries" not in shown["value"]
    saved = await admin.put("/admin/api/settings/plans", json={"value": shown["value"]})
    assert saved.status_code == 200 and "free_pro_feedbacks" not in saved.json()["value"]


# ---------- Paying needs a verified account ----------


async def test_paying_needs_a_verified_account(student: Client) -> None:
    client, headers, user_id = student
    assert (await mine(client, headers))["verified"] is True
    async with SessionLocal() as session:
        profile = await session.get(Profile, user_id)
    assert profile is not None
    guest = Student(
        user=WebUser(
            id=user_id,
            email="guest@example.com",
            full_name="Guest",
            password="!",
            user_type="PERSONAL",
            is_active=True,
            is_email_verified=False,
            organization_id=None,
            current_rank=1000,
            rank_tier="BEGINNER",
            created_at=datetime.now(UTC) - timedelta(days=1),
        ),
        profile=profile,
    )
    with pytest.raises(HTTPException) as refused:
        plans_router._self_pay_allowed(guest)
    assert refused.value.status_code == 403
    detail: Any = refused.value.detail
    assert detail["code"] == "verify_required"
