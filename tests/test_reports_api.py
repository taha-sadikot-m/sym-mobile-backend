from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.main import app
from app.models import FeedbackReport
from app.models.base import utcnow
from app.modules.reports.skills import skill_values
from tests.test_live_api import make_pair, shift_start, start_room, turn
from tests.test_student_auth import PASSWORD, auth, signed_up_and_verified

Student = tuple[httpx.AsyncClient, dict[str, str]]


@pytest.fixture
async def student() -> AsyncIterator[Student]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        tokens = await signed_up_and_verified(client)
        yield client, auth(tokens)


def chanakya(client_id: str, topic: str = "Why sport matters", **scores: float) -> dict[str, Any]:
    return {
        "client_id": client_id,
        "source": "chanakya",
        "reason_or_motion": topic,
        "scores": {"overall": 60, "confidence": 58, "voice": 62, "content": 55, "fillers": 9} | scores,
        "report": {"kind": "speech", "transcript": "Sport teaches teamwork."},
        "model_speech": {"quote": "um sport is good", "rewrite": "Sport is good."},
    }


async def test_a_report_is_saved_once_and_only_its_owner_sees_it(student: Student) -> None:
    client, headers = student
    first = await client.post("/v1/reports", headers=headers, json=chanakya("chanakya-1"))
    assert first.status_code == 200, first.text
    assert first.json()["created"] is True
    # The offline queue retries: the same client id is stored once and keeps the first copy.
    retry = await client.post("/v1/reports", headers=headers, json=chanakya("chanakya-1", overall=99))
    assert retry.json() == first.json() | {"created": False}
    report_id = first.json()["id"]

    full = (await client.get(f"/v1/reports/{report_id}", headers=headers)).json()
    assert full["scores"]["overall"] == 60 and full["report"]["transcript"] == "Sport teaches teamwork."
    assert full["model_speech"] == {"quote": "um sport is good", "rewrite": "Sport is good."}
    assert full["source"] == "chanakya" and full["reason_or_motion"] == "Why sport matters"

    # A second phone signed in to the same account sees it.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as phone:
        again = await phone.post("/v1/auth/sign-in", json={"email": "riya@school.in", "password": PASSWORD})
        listed = (await phone.get("/v1/reports", headers=auth(again.json()))).json()
        assert [item["id"] for item in listed["items"]] == [report_id]
        assert "report" not in listed["items"][0]  # the list is the light shape

    other = auth(await signed_up_and_verified(client, "kabir@school.in"))
    assert (await client.get(f"/v1/reports/{report_id}", headers=other)).status_code == 404
    assert (await client.get("/v1/reports", headers=other)).json() == {"items": [], "next_before": None}
    # Kabir using the same client id gets his own report, not Riya's.
    theirs = await client.post("/v1/reports", headers=other, json=chanakya("chanakya-1"))
    assert theirs.json()["created"] is True and theirs.json()["id"] != report_id
    assert (await client.get("/v1/reports")).status_code == 401


async def test_reports_are_checked(student: Student) -> None:
    client, headers = student
    bad = [
        chanakya("x") | {"source": "poetry"},
        chanakya("live:abc") | {"source": "debate"},
        chanakya("has space"),
        chanakya("x") | {"scores": {f"s{i}": 1 for i in range(31)}},
        chanakya("x") | {"scores": {"overall": -1}},
        chanakya("x") | {"report": {"text": "a" * 130_000}},
        chanakya("x") | {"model_speech": {"text": "a" * 21_000}},
        chanakya("x") | {"reason_or_motion": "a" * 301},
    ]
    for body in bad:
        assert (await client.post("/v1/reports", headers=headers, json=body)).status_code == 422, body

    # A phone clock running ahead never puts a report in the future.
    ahead = chanakya("ahead") | {"created_at": (utcnow() + timedelta(days=3)).isoformat()}
    saved = (await client.post("/v1/reports", headers=headers, json=ahead)).json()
    stored = (await client.get(f"/v1/reports/{saved['id']}", headers=headers)).json()
    assert stored["created_at"] <= (utcnow() + timedelta(minutes=1)).isoformat()
    assert (await client.get("/v1/reports/not-a-uuid", headers=headers)).status_code == 422


async def test_batch_uploads_the_offline_queue_once(student: Student) -> None:
    client, headers = student
    await client.post("/v1/reports", headers=headers, json=chanakya("a"))
    week_ago = (utcnow() - timedelta(days=7)).isoformat()
    body = {
        "reports": [
            chanakya("a"),
            chanakya("b") | {"created_at": week_ago},
            chanakya("b"),
            {"client_id": "run-1", "source": "mun", "scores": {"overall": 70}, "report": {"runId": "run-1"}},
        ]
    }
    saved = (await client.post("/v1/reports/batch", headers=headers, json=body)).json()["saved"]
    assert [(item["client_id"], item["created"]) for item in saved] == [
        ("a", False),
        ("b", True),
        ("run-1", True),
    ]
    again = (await client.post("/v1/reports/batch", headers=headers, json=body)).json()["saved"]
    assert [item["created"] for item in again] == [False, False, False]
    async with SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(FeedbackReport)) == 3
        older = await session.scalar(select(FeedbackReport).where(FeedbackReport.client_id == "b"))
        assert older is not None and older.created_at < utcnow() - timedelta(days=6)

    too_many = {"reports": [chanakya(f"c{i}") for i in range(51)]}
    assert (await client.post("/v1/reports/batch", headers=headers, json=too_many)).status_code == 422
    assert (await client.post("/v1/reports/batch", headers=headers, json={"reports": []})).status_code == 422


async def test_history_is_newest_first_with_filters_and_pages(student: Student) -> None:
    client, headers = student
    now = utcnow()
    sources = ["chanakya", "mun", "debate_ai", "academy", "chanakya"]
    for index, source in enumerate(sources):
        body = chanakya(f"r{index}") | {
            "source": source,
            "created_at": (now - timedelta(hours=10 - index)).isoformat(),
        }
        assert (await client.post("/v1/reports", headers=headers, json=body)).status_code == 200

    first = (await client.get("/v1/reports", headers=headers, params={"limit": 2})).json()
    assert [item["client_id"] for item in first["items"]] == ["r4", "r3"]
    second = (
        await client.get("/v1/reports", headers=headers, params={"limit": 2, "before": first["next_before"]})
    ).json()
    assert [item["client_id"] for item in second["items"]] == ["r2", "r1"]
    third = (
        await client.get("/v1/reports", headers=headers, params={"limit": 2, "before": second["next_before"]})
    ).json()
    assert [item["client_id"] for item in third["items"]] == ["r0"] and third["next_before"] is None

    speech = (await client.get("/v1/reports", headers=headers, params={"source": "chanakya,academy"})).json()
    assert [item["client_id"] for item in speech["items"]] == ["r4", "r3", "r0"]
    mun = (await client.get("/v1/reports", headers=headers, params={"source": "mun"})).json()
    assert [item["client_id"] for item in mun["items"]] == ["r1"]
    await client.post("/v1/reports", headers=headers, json=chanakya("ref") | {"ref_id": "run-9"})
    by_ref = (await client.get("/v1/reports", headers=headers, params={"ref_id": "run-9"})).json()
    assert [item["client_id"] for item in by_ref["items"]] == ["ref"]
    assert (await client.get("/v1/reports", headers=headers, params={"source": "poetry"})).status_code == 422
    assert (await client.get("/v1/reports", headers=headers, params={"before": "!!"})).status_code == 422


def test_scores_map_onto_the_six_skills() -> None:
    assert skill_values("chanakya", {"overall": 60, "confidence": 58, "voice": 62, "content": 55}) == {
        "confidence": 58,
        "voice": 62,
        "content": 55,
    }
    assert skill_values("academy", {"confidence": 70, "english": 80})["english"] == 80
    debate = {"overall": 66, "argument": 70, "evidence": 60, "structure": 65, "delivery": 72, "rebuttal": 50}
    assert skill_values("debate_ai", debate) == {"voice": 72, "content": 65, "debate": 66}
    assert skill_values("debate", debate) == skill_values("debate_ai", debate)
    mun = {"overall": 74, "confidence": 61, "tone": 68, "diction": 77, "content": 70, "speechClarity": 50}
    assert skill_values("mun", mun) == {
        "confidence": 61,
        "voice": 68,
        "content": 70,
        "english": 77,
        "mun": 74,
    }
    # Older MUN reports only have the four categories.
    assert skill_values("mun", {"overall": 70, "speechClarity": 64, "research": 58}) == {
        "voice": 64,
        "content": 58,
        "mun": 70,
    }
    assert skill_values("translate", {"overall": 81}) == {"english": 81}
    assert skill_values("unknown", {"overall": 81}) == {}


async def test_progress_charts_each_skill_and_shows_before_and_after(student: Student) -> None:
    client, headers = student
    now = utcnow()
    reports = [
        chanakya("c1", "Why sport matters", fillers=9, content=58) | {"created_at": now - timedelta(days=3)},
        chanakya("c2", "why SPORT matters!", fillers=3, content=71) | {"created_at": now - timedelta(days=1)},
        chanakya("c3", "My school", fillers=4) | {"created_at": now - timedelta(days=2)},
        {
            "client_id": "d1",
            "source": "debate_ai",
            "reason_or_motion": "Homework should be banned",
            "scores": {"overall": 64, "argument": 70, "evidence": 60, "structure": 65, "delivery": 72},
            "created_at": now - timedelta(hours=5),
        },
    ]
    for report in reports:
        body = report | {"created_at": report["created_at"].isoformat()}
        assert (await client.post("/v1/reports", headers=headers, json=body)).status_code == 200

    progress = (await client.get("/v1/reports/progress", headers=headers)).json()
    charts = {item["skill"]: item for item in progress["skills"]}
    assert list(charts) == ["confidence", "voice", "content", "english", "debate", "mun"]
    assert [point["value"] for point in charts["content"]["points"]] == [58, 55, 71, 65]
    assert [point["source"] for point in charts["voice"]["points"]] == [
        "chanakya",
        "chanakya",
        "chanakya",
        "debate_ai",
    ]
    assert [point["value"] for point in charts["debate"]["points"]] == [64]
    assert charts["mun"]["points"] == [] and charts["english"]["points"] == []
    assert charts["confidence"]["label"] == "Confidence"

    # The same topic (ignoring case and punctuation) tried twice: first try → latest.
    [repeat] = progress["repeats"]
    assert (repeat["topic"], repeat["attempts"], repeat["source"]) == ("why SPORT matters!", 2, "chanakya")
    assert (repeat["first"]["scores"]["fillers"], repeat["latest"]["scores"]["fillers"]) == (9, 3)
    assert (repeat["first"]["scores"]["content"], repeat["latest"]["scores"]["content"]) == (58, 71)


async def test_live_debates_are_saved_for_both_debaters_when_judged() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        pair = await make_pair(client)
        room = await start_room(pair)
        await shift_start(room, seconds_ago=4)
        riya = turn(pair.a_id, 0, "Homework causes stress because it cuts sleep. For example, a study.")
        await client.post(f"/v1/live/{room}/turns", headers=pair.a, json=riya)
        await shift_start(room, seconds_ago=3600)
        verdict = (await client.post(f"/v1/live/{room}/judge", headers=pair.a)).json()
        assert verdict["judgedBy"] == "app"
        # Judging again (the other phone asks too) doesn't add another copy.
        await client.post(f"/v1/live/{room}/judge", headers=pair.b)

        for headers, uid, opponent in ((pair.a, pair.a_id, "Kabir Shah"), (pair.b, pair.b_id, None)):
            [item] = (await client.get("/v1/reports", headers=headers)).json()["items"]
            assert (item["source"], item["ref_id"], item["client_id"]) == ("debate", room, f"live:{room}")
            assert item["reason_or_motion"] == "Homework should be abolished in schools"
            assert set(item["scores"]) >= {"overall", "argument", "rebuttal", "delivery"}
            full = (await client.get(f"/v1/reports/{item['id']}", headers=headers)).json()
            assert full["report"]["won"] == (verdict["judge"]["winnerId"] == str(uid))
            assert full["report"]["report"] is None  # the phone writes it (built-in judge)
            if opponent:
                assert full["report"]["opponentName"] == opponent
            progress = (await client.get("/v1/reports/progress", headers=headers)).json()
            debate = next(chart for chart in progress["skills"] if chart["skill"] == "debate")
            assert [point["value"] for point in debate["points"]] == [round(item["scores"]["overall"])]

        # Riya's phone writes her private report; it reaches her saved report, and only hers.
        await client.put(f"/v1/live/{room}/my-report", headers=pair.a, json={"report": {"tip": "riya"}})
        [mine] = (await client.get("/v1/reports", headers=pair.a)).json()["items"]
        full = (await client.get(f"/v1/reports/{mine['id']}", headers=pair.a)).json()
        assert full["report"]["report"] == {"tip": "riya", "userId": str(pair.a_id)}
        [theirs] = (await client.get("/v1/reports", headers=pair.b)).json()["items"]
        assert (await client.get(f"/v1/reports/{theirs['id']}", headers=pair.b)).json()["report"][
            "report"
        ] is None


async def test_deleting_the_account_deletes_its_reports(student: Student) -> None:
    client, headers = student
    await client.post("/v1/reports", headers=headers, json=chanakya("mine"))
    other = auth(await signed_up_and_verified(client, "kabir@school.in"))
    await client.post("/v1/reports", headers=other, json=chanakya("theirs"))
    deleted = await client.request("DELETE", "/v1/me", headers=headers, json={"password": PASSWORD})
    assert deleted.status_code == 204
    async with SessionLocal() as session:
        left = list(await session.scalars(select(FeedbackReport.client_id)))
    assert left == ["theirs"]
