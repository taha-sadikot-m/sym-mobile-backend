"""My Growth (spec 7): skill profile, milestones, My Plan with its Monday update, and the report card."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.main import app
from app.models import GrowthPlan, PlanTask, Profile
from app.modules.growth import ai as growth_ai
from app.modules.growth import planner
from app.modules.growth.profile import Profile as SkillProfile
from app.modules.growth.profile import Row, build, milestones
from app.plans import entitlements
from app.plans.entitlements import INDIA
from tests.test_student_auth import auth, signed_up_and_verified

Student = tuple[httpx.AsyncClient, dict[str, str]]
# A Wednesday, so "this week" started two days before.
TODAY = date(2026, 11, 18)


@pytest.fixture
async def student(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Student]:
    monkeypatch.setattr(entitlements, "today", lambda: TODAY)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        tokens = await signed_up_and_verified(client)
        yield client, auth(tokens)


def at(day: date, hour: int = 17) -> str:
    return datetime.combine(day, time(hour), tzinfo=INDIA).astimezone(UTC).isoformat()


def speech(n: int, day: date, **scores: float) -> dict[str, Any]:
    return {
        "client_id": f"speech-{n}-{day}",
        "source": "chanakya",
        "reason_or_motion": "Why sport matters",
        "scores": {
            "overall": 62,
            "confidence": 58,
            "voice": 64,
            "content": 55,
            "english": 80,
            "fillersPerMin": 6,
            "wpm": 120,
        }
        | scores,
        "report": {"kind": "speech", "metrics": {"durationMs": 60_000}},
        "created_at": at(day),
    }


def debate(n: int, day: date, *, won: bool) -> dict[str, Any]:
    return {
        "client_id": f"debate-{n}",
        "source": "debate_ai",
        "reason_or_motion": "This house would ban homework",
        "scores": {
            "overall": 70 if won else 50,
            "opponent": 60,
            "delivery": 66,
            "argument": 60,
            "evidence": 58,
            "structure": 62,
        },
        "report": {"kind": "debate_ai"},
        "created_at": at(day),
    }


def mun(day: date) -> dict[str, Any]:
    return {
        "client_id": "mun-1",
        "source": "mun",
        "reason_or_motion": "Climate refugees",
        "scores": {"overall": 64, "confidence": 60, "tone": 63, "diction": 70, "content": 61},
        "report": {"kind": "mun"},
        "created_at": at(day),
    }


async def save(client: httpx.AsyncClient, headers: dict[str, str], *reports: dict[str, Any]) -> None:
    response = await client.post("/v1/reports/batch", headers=headers, json={"reports": list(reports)})
    assert response.status_code == 200, response.text


async def test_all_seven_skills_after_five_takes_two_debates_and_a_mun(student: Student) -> None:
    client, headers = student
    days = [TODAY - timedelta(days=offset) for offset in range(5)]
    await save(
        client,
        headers,
        *[speech(n, day, fillersPerMin=2.5 if n == 4 else 6) for n, day in enumerate(days)],
        debate(1, days[1], won=False),
        debate(2, days[0], won=True),
        mun(days[2]),
    )
    body = (await client.get("/v1/growth/overview", headers=headers)).json()
    scores = {item["skill"]: item["score"] for item in body["skills"]}
    assert list(scores) == ["confidence", "voice", "content", "english", "debate", "mun", "consistency"]
    assert all(isinstance(value, int) and 0 <= value <= 100 for value in scores.values()), scores
    assert scores["english"] > scores["content"]  # 80s in English, 50s to 60s in content
    assert body["streak"] == 5 and body["practice_days_28"] == 5 and body["minutes_this_week"] == 3
    assert body["strongest"]["skill"] == "english" and body["weakest"]["skill"] in ("content", "confidence")
    assert body["level"] == "Building"
    labels = [item["label"] for item in body["milestones"]]
    for expected in (
        "First practice with Chanakya",
        "First MUN",
        "First debate",
        "First debate win",
        "Fillers under 3 a minute",
    ):
        assert expected in labels


async def test_the_strongest_and_weakest_lines_follow_the_comfort_language(student: Student) -> None:
    client, headers = student
    await client.patch("/v1/me", headers=headers, json={"comfort_language": "ta"})
    await save(client, headers, speech(1, TODAY), debate(1, TODAY, won=True))
    body = (await client.get("/v1/growth/overview", headers=headers)).json()
    assert body["strongest"]["line"]["en"].endswith("Keep leaning on it in every speech.")
    assert "திறன்" in body["strongest"]["line"]["comfort"]


async def test_a_mun_in_ten_days_gives_a_mun_plan_with_a_countdown(student: Student) -> None:
    client, headers = student
    assert (await client.get("/v1/growth/plan", headers=headers)).json() == {"plan": None}
    event = {
        "name": "Chennai MUN",
        "date": (TODAY + timedelta(days=10)).isoformat(),
        "topic": "Climate refugees",
    }
    made = await client.post(
        "/v1/growth/plan",
        headers=headers,
        json={"goals": ["confidence"], "event": event, "minutes_per_day": 20},
    )
    assert made.status_code == 200, made.text
    plan = made.json()
    assert plan["mode"] == "event" and plan["event"]["kind"] == "mun" and plan["event"]["days_to_event"] == 10
    assert plan["weeks"][0]["focus"] == "mun"
    assert "Chennai MUN is in 10 days" in plan["message"]["en"]
    assert all(task["day"] <= event["date"] for task in plan["tasks"])
    first_days = [task for task in plan["tasks"] if task["day"] == TODAY.isoformat()]
    assert len(first_days) == 2  # 20 minutes a day: two tasks
    assert any(task["deep_link"] == "/mun" for task in plan["tasks"])
    assert plan["tasks"][-1]["title"].startswith("Chennai MUN is today")


async def test_a_regular_plan_has_four_weeks_of_measurable_targets(student: Student) -> None:
    client, headers = student
    await save(client, headers, speech(1, TODAY - timedelta(days=1)))
    plan = (
        await client.post(
            "/v1/growth/plan", headers=headers, json={"goals": ["debate"], "minutes_per_day": 10}
        )
    ).json()
    assert plan["mode"] == "regular" and len(plan["weeks"]) == 4
    for week in plan["weeks"]:
        assert week["target"]["metric"] and week["target"]["label"]
    # Monday to Sunday of this week from today (Wednesday) on, one task a day, then three more weeks.
    assert plan["tasks"][0]["day"] == TODAY.isoformat()
    assert len(plan["tasks"]) == 5 + 21
    assert all(task["deep_link"].startswith("/") for task in plan["tasks"])


async def test_completing_a_week_then_monday_updates_the_plan_with_chanakyas_note(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    # Last week: about 9 fillers a minute.
    last_week = TODAY - timedelta(days=7)
    await save(
        client,
        headers,
        *[
            speech(n, last_week + timedelta(days=n), fillersPerMin=9, confidence=45, content=75)
            for n in range(2)
        ],
    )
    plan = (
        await client.post(
            "/v1/growth/plan", headers=headers, json={"goals": ["confidence"], "minutes_per_day": 10}
        )
    ).json()
    week = plan["weeks"][0]
    assert week["focus"] == "confidence" and week["target"]["metric"] == "fillersPerMin"
    target = week["target"]["value"]
    # This week: practise every remaining day, fillers well under the target, and tick a task by hand.
    await save(
        client, headers, *[speech(10 + n, TODAY + timedelta(days=n), fillersPerMin=5) for n in range(5)]
    )
    manual = next(task for task in plan["tasks"] if task["type"] != "chanakya_practice")
    ticked = await client.post(f"/v1/growth/plan/tasks/{manual['id']}", headers=headers, json={"done": True})
    assert ticked.json()["done"] is True

    next_monday = TODAY + timedelta(days=5)
    monkeypatch.setattr(entitlements, "today", lambda: next_monday)
    updated = (await client.get("/v1/growth/plan", headers=headers)).json()["plan"]
    assert updated["week_start"] == next_monday.isoformat() and updated["id"] != plan["id"]
    assert updated["last_week"]["met"] is True and updated["last_week"]["actual"] == 5
    assert "your fillers dropped from 9 to 5 a minute" in updated["message"]["en"]
    assert "Target met" in updated["message"]["en"]
    # The focus moves on, and confidence comes back later with a harder target.
    assert updated["weeks"][0]["focus"] != "confidence"
    later = next(item for item in updated["weeks"] if item["focus"] == "confidence")
    assert later["target"]["value"] == target - 1
    async with SessionLocal() as session:
        statuses = sorted(row.status for row in await session.scalars(select(GrowthPlan)))
    assert statuses == ["active", "replaced"]


async def test_a_missed_target_gets_easier_and_skipped_tasks_move_forward(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    plan = (
        await client.post(
            "/v1/growth/plan", headers=headers, json={"goals": ["voice"], "minutes_per_day": 10}
        )
    ).json()
    first = plan["weeks"][0]
    next_monday = TODAY + timedelta(days=5)
    monkeypatch.setattr(entitlements, "today", lambda: next_monday)
    updated = (await client.get("/v1/growth/plan", headers=headers)).json()["plan"]
    assert updated["last_week"]["met"] is False
    assert updated["weeks"][0]["focus"] == first["focus"]
    assert "a little easier" in updated["message"]["en"]
    carried = [task for task in updated["tasks"] if task["carried"]]
    assert len(carried) == 2 and carried[0]["day"] == next_monday.isoformat()


async def test_the_comfort_language_note_comes_from_chanakya(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    await client.patch("/v1/me", headers=headers, json={"comfort_language": "hi_latn"})

    async def note(english: str, language: str, *, user_id: int) -> str:
        assert language == "hi_latn" and "This week" in english
        return "Is hafte: confidence."

    monkeypatch.setattr(growth_ai, "plan_note", note)
    plan = (await client.post("/v1/growth/plan", headers=headers, json={"minutes_per_day": 30})).json()
    assert plan["message"]["comfort"] == "Is hafte: confidence."


async def test_tasks_belong_to_their_owner(student: Student) -> None:
    client, headers = student
    plan = (await client.post("/v1/growth/plan", headers=headers, json={})).json()
    other = auth(await signed_up_and_verified(client, "other@school.in"))
    response = await client.post(
        f"/v1/growth/plan/tasks/{plan['tasks'][0]['id']}", headers=other, json={"done": True}
    )
    assert response.status_code == 404


async def test_the_monthly_report_card_has_skills_moments_and_a_comfort_language_note(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    await client.patch("/v1/me", headers=headers, json={"comfort_language": "ta"})
    await save(
        client,
        headers,
        speech(1, date(2026, 10, 20), confidence=40, overall=45),
        speech(2, date(2026, 11, 3), confidence=70, overall=78),
        speech(3, date(2026, 11, 4), confidence=72, overall=74),
        debate(1, date(2026, 11, 5), won=True),
    )
    calls: list[str] = []

    async def note(facts: str, language: str, *, user_id: int) -> tuple[str, str]:
        calls.append(facts)
        return (
            "You practised on 3 days and your confidence grew a lot. Next month, work on content.",
            "நல்ல முன்னேற்றம்.",
        )

    monkeypatch.setattr(growth_ai, "report_card_note", note)
    card = (await client.get("/v1/growth/report-card?month=2026-11", headers=headers)).json()
    assert card["month_label"] == "November 2026" and card["student"] == "Riya Mehta"
    confidence = next(item for item in card["skills"] if item["skill"] == "confidence")
    assert confidence["start"] == 40 and confidence["end"] > 40
    assert card["practice_days"] == 3 and card["reports"] == 3
    assert [item["label"] for item in card["best_moments"]] == ["Best score", "Biggest improvement"]
    assert card["coach_note"]["en"].startswith("You practised on 3 days")
    assert card["coach_note"]["comfort"] == "நல்ல முன்னேற்றம்."
    assert card["coach_note_by"] == "ai" and "Confidence 40 →" in calls[0]
    assert "First debate win" in [item["label"] for item in card["milestones"]]
    # Written once and kept.
    await client.get("/v1/growth/report-card?month=2026-11", headers=headers)
    assert len(calls) == 1


async def test_the_report_card_falls_back_to_chanakyas_template(student: Student) -> None:
    client, headers = student
    await save(client, headers, speech(1, date(2026, 11, 2)), speech(2, date(2026, 11, 9), content=75))
    card = (await client.get("/v1/growth/report-card", headers=headers)).json()
    assert card["coach_note_by"] == "template"
    assert card["coach_note"]["en"].startswith("Riya practised on 2 days this month.")
    assert (await client.get("/v1/growth/report-card?month=2027-01", headers=headers)).status_code == 422


async def test_deleting_the_account_removes_plans(student: Student) -> None:
    client, headers = student
    await client.post("/v1/growth/plan", headers=headers, json={})
    from tests.test_student_auth import PASSWORD

    assert (
        await client.request("DELETE", "/v1/me", headers=headers, json={"password": PASSWORD})
    ).status_code == 204
    async with SessionLocal() as session:
        assert list(await session.scalars(select(GrowthPlan))) == []
        assert list(await session.scalars(select(PlanTask))) == []
        assert list(await session.scalars(select(Profile))) == []


# ---------- Pure rules ----------


def test_targets_get_harder_when_met_and_easier_when_missed() -> None:
    fillers = planner.target_for("confidence", 4)
    assert (planner.adjusted(fillers, True), planner.adjusted(fillers, False)) == (3, 5)
    days = planner.target_for("consistency", 7)
    assert planner.adjusted(days, True) == 7 and days["label"] == "Practise on 7 of 7 days"
    score = planner.target_for("voice", 65)
    assert (planner.adjusted(score, True), planner.adjusted(score, False)) == (68, 62)
    assert planner.target_for("mun", 1)["label"] == "Finish 1 MUN session"


def test_event_kinds() -> None:
    day = date(2026, 12, 1)
    assert planner.Event("SYM MUN 2026", day).kind == "mun"
    assert planner.Event("College interview", day).kind == "interview"
    assert planner.Event("Inter-school debate", day).kind == "debate"
    assert planner.Event("Annual day", day).kind == "speech"


def test_a_profile_with_no_reports_has_no_scores() -> None:
    empty = build([], TODAY)
    assert set(empty.scores.values()) == {None} and empty.level == "Starter" and empty.strongest is None
    assert milestones([]) == []


def test_a_seven_day_streak_is_a_milestone() -> None:
    rows = [
        Row(
            id=str(n),
            source="chanakya",
            topic="t",
            scores={"overall": 50},
            report={},
            created_at=datetime.combine(TODAY - timedelta(days=n), time(12), tzinfo=INDIA),
        )
        for n in range(7)
    ]
    assert "streak_7" in [item.id for item in milestones(rows)]
    profile: SkillProfile = build(rows, TODAY)
    assert profile.streak == 7 and profile.scores["consistency"] == round(7 / 20 * 70 + 30)
