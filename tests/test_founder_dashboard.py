"""The founder's dashboard (founder C13) on fixture data: every number, test users left out, CSV export and
who may see it. Every name and email here is made up."""

import csv
import io
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text, update

from app.core.db import SessionLocal
from app.main import app
from app.models import AiCall, FeedbackReport, MunSession, Profile
from app.models.base import utcnow
from app.models.plans import Entitlement, Purchase
from app.web import debates as web_debates
from tests.test_student_auth import AdminClient, auth, signed_up_and_verified
from tests.test_student_import import load, synthetic_csv

World = dict[str, Any]


async def report(
    user_id: int, source: str, scores: dict[str, float], *, days_ago: int, **report: Any
) -> None:
    async with SessionLocal() as session:
        session.add(
            FeedbackReport(
                user_id=user_id,
                client_id=f"{source}-{uuid.uuid4()}",
                source=source,
                reason_or_motion="Practice",
                scores=scores,
                report=report,
                created_at=utcnow() - timedelta(days=days_ago),
            )
        )
        await session.commit()


async def debate(creator: int, opponent: int | None, seconds: int) -> None:
    now = utcnow()
    async with SessionLocal() as session:
        await web_debates.record_debate(
            session,
            debate_id=uuid.uuid4(),
            mode="PRACTICE" if opponent is None else "PVP",
            creator_id=creator,
            opponent_id=opponent,
            topic="Homework should be optional",
            creator_for=True,
            difficulty="MEDIUM",
            started_at=now - timedelta(minutes=10),
            ended_at=now,
            messages=[
                {"round": 1, "sender_id": creator, "text": "Opening", "duration_ms": seconds * 500},
                {"round": 1, "sender_id": creator, "text": "Closing", "duration_ms": seconds * 500},
            ],
            metadata={},
        )
        await session.commit()


@pytest.fixture
async def world() -> World:
    """Real: R1 (signed up alone), R2 (also SYM's imported student A), imported B and C. Test: TU and T1."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await signed_up_and_verified(client, "r1@example.com")
        await signed_up_and_verified(client, "r2@example.com")
        await signed_up_and_verified(client, "tu@example.com")
    async with SessionLocal() as session:
        found = await session.execute(text("SELECT email, id FROM public.users ORDER BY id"))
        ids = {address: user_id for address, user_id in found}
        r1, r2, tu = ids["r1@example.com"], ids["r2@example.com"], ids["tu@example.com"]
        await session.execute(update(Profile).where(Profile.user_id == tu).values(is_test=True))
        await session.execute(update(Profile).values(last_seen_at=utcnow()))
        session.add_all(
            [
                MunSession(
                    id=uuid.uuid4(),
                    user_id=r2,
                    committee="UNSC",
                    agenda="Peace",
                    country="India",
                    overall_score=70,
                    speech_seconds=120,
                ),
                MunSession(
                    id=uuid.uuid4(),
                    user_id=tu,
                    committee="WHO",
                    agenda="Health",
                    country="Chile",
                    overall_score=90,
                    speech_seconds=6000,
                ),
                AiCall(
                    provider="gemini", feature="chanakya.score", model="m", user_id=r1, input_tokens=1_000_000
                ),
                AiCall(
                    provider="gemini", feature="chanakya.score", model="m", user_id=tu, input_tokens=9_000_000
                ),
            ]
        )
        await session.commit()
    await load(
        synthetic_csv(
            "SYM-0201,Ananya Pillai,9,Lotus Public School,r2@example.com,,3,"
            '"SYM MUN 2025; Chennai MUN 2026",,',
            "SYM-0202,Bala Murugan,11,lotus public school ,bala@example.com,,1,SYM MUN 2025,,",
            "SYM-0203,Chitra Nair,10,Banyan Academy,,98765 00002,2,,,",
            '"SYM-0204","=HYPERLINK(""http://x"")",10,Banyan Academy,,,0,,,',
        )
    )
    await load(
        synthetic_csv("SYM-T001,Test Student 001,9,Lotus Public School,t1@example.com,,9,SYM MUN 2025,,"),
        is_test=True,
    )
    # Improvement: R1 confidence 50→70 (+20), voice 60→64 (+4): +12. R2 MUN 60→80: +20. TU +80, left out.
    await report(r1, "chanakya", {"confidence": 50, "voice": 60}, days_ago=3, metrics={"durationMs": 60_000})
    await report(r1, "chanakya", {"confidence": 70, "voice": 64}, days_ago=1, metrics={"durationMs": 60_000})
    await report(r2, "mun", {"overall": 60}, days_ago=2)
    await report(r2, "mun", {"overall": 80}, days_ago=1)
    await report(tu, "chanakya", {"confidence": 10}, days_ago=2, metrics={"durationMs": 600_000})
    await report(tu, "chanakya", {"confidence": 90}, days_ago=1)
    await debate(r1, None, 60)  # vs AI, one spoken minute
    await debate(r1, r2, 0)  # live
    await debate(tu, None, 600)
    return {"r1": r1, "r2": r2, "tu": tu}


async def test_dashboard_numbers_leave_out_test_users(world: World, admin_client: AdminClient) -> None:
    admin = await admin_client("super_admin")

    users = (await admin.get("/admin/api/dashboard/users")).json()
    # People: imported A (= R2, active), B, C, the formula-named row, and R1 who signed up alone.
    assert users["total"] == 5
    assert users["by_status"] == {
        "invite_pending": 3,
        "invited": 0,
        "consent_pending": 0,
        "active": 2,
        "declined": 0,
    }
    assert (users["invitable_now"], users["email_needed"], users["no_contact"]) == (1, 1, 1)
    assert users["in_two_plus_muns"] == 2
    assert sum(day["count"] for day in users["new_active_per_day"]) == 2

    practice = (await admin.get("/admin/api/dashboard/practice")).json()
    assert (practice["debates_live"], practice["debates_vs_ai"]) == (1, 1)
    assert practice["reports_by_source"]["chanakya"] == 2 and practice["reports_by_source"]["mun"] == 2
    assert practice["reports_total"] == 4
    assert practice["average_improvement"] == 16.0 and practice["students_improving"] == 2
    # 2 min of Chanakya recordings + 2 min of MUN speeches + 1 min of spoken debate turns.
    assert practice["practice_minutes"] == 5

    sources = (await admin.get("/admin/api/dashboard/sources")).json()
    schools = {item["label"]: item["count"] for item in sources["by_school"]}
    # Spelled differently but the same school: counted together.
    assert schools == {"Lotus Public School": 2, "Banyan Academy": 2, "DPS": 1}
    assert {item["label"]: item["count"] for item in sources["by_mun"]} == {
        "SYM MUN 2025": 2,
        "Chennai MUN 2026": 1,
    }
    assert sources["by_committee"] == [{"label": "UNSC", "count": 1}]

    mun = (await admin.get("/admin/api/dashboard/leaderboard?board=mun")).json()
    assert [(item["name"], item["value"]) for item in mun["leaders"]] == [
        ("Ananya Pillai", 3),
        ("Chitra Nair", 2),
        ("Bala Murugan", 1),
    ]
    lotus = (await admin.get("/admin/api/dashboard/leaderboard?board=mun&school=Lotus Public School")).json()
    assert [item["name"] for item in lotus["leaders"]] == ["Ananya Pillai", "Bala Murugan"]
    assert mun["schools"] == ["Banyan Academy", "DPS", "Lotus Public School"]
    debates = (await admin.get("/admin/api/dashboard/leaderboard?board=debates")).json()
    assert [(item["name"], item["value"]) for item in debates["leaders"]] == [
        ("Riya Mehta", 2),
        ("Ananya Pillai", 1),
    ]
    gains = (await admin.get("/admin/api/dashboard/leaderboard?board=improvement")).json()
    assert [(item["name"], item["value"]) for item in gains["leaders"]] == [
        ("Ananya Pillai", 20),
        ("Riya Mehta", 12),
    ]

    money = (await admin.get("/admin/api/dashboard/money")).json()
    assert money["set_up"] is False and money["missing"] == ["event_registrations"]
    assert money["revenue_total_this_month_inr"] == 0 and money["paying_by_plan"] == {}
    # R1's 1M input tokens at $0.30; TU's 9M are left out. Two real students were active this month.
    assert money["ai"]["cost_this_month_usd"] == 0.3
    assert money["ai"]["active_users_this_month"] == 2 and money["ai"]["cost_per_active_user_usd"] == 0.15

    # The older screens leave test users out too.
    assert (await admin.get("/admin/api/students/stats")).json()["total"] == 2
    insights = (await admin.get("/admin/api/insights")).json()
    assert insights["practice"]["sessions_total"] == 1


async def test_students_table_filters_and_read_only_profile(world: World, admin_client: AdminClient) -> None:
    admin = await admin_client("super_admin")
    page = (await admin.get("/admin/api/dashboard/students")).json()
    assert page["total"] == 5
    assert "Test Student 001" not in {row["name"] for row in page["items"]}
    ananya = next(row for row in page["items"] if row["name"] == "Ananya Pillai")
    assert (ananya["mun_count"], ananya["debates"], ananya["feedback"], ananya["improvement"]) == (
        3,
        1,
        2,
        20.0,
    )
    assert ananya["status"] == "active" and ananya["invite_blocker"] == "Already joined"
    chitra = next(row for row in page["items"] if row["name"] == "Chitra Nair")
    assert chitra["invite_blocker"] == "Email needed" and chitra["under_18"] is True

    lotus = (await admin.get("/admin/api/dashboard/students?school=LOTUS PUBLIC SCHOOL")).json()
    assert {row["name"] for row in lotus["items"]} == {"Ananya Pillai", "Bala Murugan"}
    assert (await admin.get("/admin/api/dashboard/students?mun=chennai")).json()["total"] == 1
    assert (await admin.get("/admin/api/dashboard/students?status=invite_pending")).json()["total"] == 3
    assert (await admin.get("/admin/api/dashboard/students?min_muns=2")).json()["total"] == 2
    assert (await admin.get("/admin/api/dashboard/students?q=sym-0202")).json()["total"] == 1

    riya = next(row for row in page["items"] if row["name"] == "Riya Mehta")
    detail = (await admin.get(f"/admin/api/dashboard/students/{riya['key']}")).json()
    assert detail["email"] == "r1@example.com" and len(detail["reports"]) == 2
    assert detail["reports"][0]["source"] == "chanakya"
    assert (await admin.get(f"/admin/api/dashboard/students/u:{world['tu']}")).status_code == 404


async def test_csv_export(world: World, admin_client: AdminClient) -> None:
    admin = await admin_client("super_admin")
    response = await admin.get("/admin/api/dashboard/export?table=students")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text.lstrip("﻿"))))
    assert rows[0][:3] == ["student_id", "name", "school"] and len(rows) == 6
    names = {row[1] for row in rows[1:]}
    assert "Test Student 001" not in names
    # A name a spreadsheet would run as a formula is written as plain text.
    assert '\'=HYPERLINK("http://x")' in names

    board = await admin.get("/admin/api/dashboard/export?table=leaderboard&board=mun&school=Banyan Academy")
    assert list(csv.reader(io.StringIO(board.text.lstrip("﻿"))))[1:] == [
        ["1", "Chitra Nair", "Banyan Academy", "2.0"]
    ]
    for table in (
        "users_by_status",
        "new_active_per_day",
        "practice",
        "reports_by_source",
        "schools",
        "muns",
        "grades",
        "committees",
        "money",
    ):
        assert (await admin.get(f"/admin/api/dashboard/export?table={table}")).status_code == 200, table
    assert (await admin.get("/admin/api/dashboard/export?table=passwords")).status_code == 422
    activity = (await admin.get("/admin/api/activity?area=dashboard")).json()
    assert activity["total"] >= 1


async def test_money_reads_the_plan_tables(world: World, admin_client: AdminClient) -> None:
    admin = await admin_client("super_admin")
    async with SessionLocal() as session:
        session.add_all(
            [
                Entitlement(user_id=world["r1"], plan="chanakya", status="active", source="play"),
                Entitlement(user_id=world["r2"], plan="mun", status="trialing", source="web"),
                Entitlement(
                    user_id=world["tu"], plan="chanakya", status="active", source="promo"
                ),  # test user
                Purchase(
                    user_id=world["r1"],
                    provider="play",
                    external_id="GPA.1",
                    product_id="sym_chanakya_monthly",
                    status="paid",
                    amount_paise=25000,
                ),
                Purchase(
                    user_id=world["r1"],
                    provider="play",
                    external_id="GPA.2",
                    product_id="sym_chanakya_monthly",
                    status="paid",
                    amount_paise=25000,
                    test=True,  # sandbox: never revenue
                ),
            ]
        )
        await session.commit()
    money = (await admin.get("/admin/api/dashboard/money")).json()
    assert money["paying_by_plan"] == {"chanakya": 1} and money["trials_running"] == 1
    assert money["revenue_this_month_inr"]["play"] == 250 and money["revenue_total_this_month_inr"] == 250
    assert money["missing"] == ["event_registrations"]


async def test_dashboard_needs_a_signed_in_super_admin(admin_client: AdminClient) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as anonymous:
        for path in (
            "users",
            "practice",
            "sources",
            "leaderboard",
            "students",
            "money",
            "export?table=students",
        ):
            assert (await anonymous.get(f"/admin/api/dashboard/{path}")).status_code == 401, path
    analyst = await admin_client("analyst")
    assert (await analyst.get("/admin/api/dashboard/users")).status_code == 403
    assert (await analyst.get("/admin/api/dashboard/export?table=students")).status_code == 403


async def test_real_students_never_find_test_users_in_the_app() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        real = auth(await signed_up_and_verified(client, "real@example.com"))
        await signed_up_and_verified(client, "classmate@example.com")
        test_user = auth(await signed_up_and_verified(client, "test@example.com"))
        async with SessionLocal() as session:
            test_id = await session.scalar(
                text("SELECT id FROM public.users WHERE email = 'test@example.com'")
            )
            await session.execute(update(Profile).where(Profile.user_id == test_id).values(is_test=True))
            await session.commit()
        # Search is retired (A-17), so nobody, real or test, can look anyone up.
        assert (await client.get("/v1/users/search", headers=real, params={"q": "riya"})).json() == []
        assert (await client.get("/v1/users/search", headers=test_user, params={"q": "riya"})).json() == []
