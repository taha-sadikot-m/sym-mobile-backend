"""Debate standings and leaderboards (v3.2 part 5): Elo from 1000 with K = 32, the 3-a-day fair-use rule,
completed debates for levels, and boards that show usernames only."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from app.core.db import SessionLocal
from app.main import app
from app.models import Profile
from app.models.base import utcnow
from app.models.live import Challenge, ChallengeStatus, LiveEvent, LiveResult
from app.modules.live.leaderboard import (
    BOARD_SIZE,
    Bout,
    board,
    replay,
    spoke_in_every_round,
    week_start,
)
from tests.test_student_auth import auth, signed_up_and_verified

MONDAY = datetime(2026, 12, 14, 0, 0, tzinfo=UTC) - timedelta(hours=5, minutes=30)  # Mon 14 Dec, 00:00 India
SCHEDULE = {
    "slots": [
        {"index": 0, "phase": "opening", "side": "for", "duration_ms": 60_000},
        {"index": 1, "phase": "opening", "side": "against", "duration_ms": 60_000},
        {"index": 2, "phase": "crossex", "side": "for", "duration_ms": 60_000},
        {"index": 3, "phase": "closing", "side": "against", "duration_ms": 60_000},
        {"index": 4, "phase": "closing", "side": "for", "duration_ms": 60_000},
    ]
}
EVERY_ROUND = [(0, "for"), (1, "against"), (3, "against"), (4, "for")]

_count = 0


def bout(
    a: int, b: int, winner: int | None, at: datetime, *, completed: bool = True, scores: Any = None
) -> Bout:
    global _count
    _count += 1
    return Bout(
        id=f"d{_count:03}",
        at=at,
        debaters=(a, b),
        winner=winner,
        completed=completed,
        scores=scores or {a: 70, b: 60},
    )


# ---------- The rules, without a database ----------


def test_rating_starts_at_1000_and_beating_a_stronger_opponent_earns_more() -> None:
    table = replay([bout(1, 2, 1, MONDAY)], MONDAY)
    assert (table[1].rating, table[2].rating) == (1016, 984)

    # 3 beats 1 (now 1016): an upset earns 17, more than the 16 for beating an equal.
    win, upset = bout(1, 2, 1, MONDAY), bout(3, 1, 3, MONDAY + timedelta(hours=1))
    table = replay([win, upset], MONDAY)
    assert table[3].rating == 1017 and table[1].rating == 999
    assert table[1].changes == {win.id: 16, upset.id: -17}


def test_only_three_debates_a_day_against_the_same_opponent_change_the_rating() -> None:
    day = MONDAY + timedelta(hours=10)
    fourth = bout(1, 2, 1, day + timedelta(hours=3))
    # 18:31 UTC is already the next day in India, so that one is rated again.
    next_day = bout(1, 2, 1, datetime(2026, 12, 14, 18, 31, tzinfo=UTC))
    first_three = [bout(1, 2, 1, day + timedelta(minutes=minute)) for minute in (0, 30, 60)]
    table = replay([*first_three, fourth, next_day], MONDAY)
    assert table[1].changes[fourth.id] == 0 and table[2].changes[fourth.id] == 0
    assert table[1].changes[next_day.id] > 0
    assert (table[1].wins, table[1].losses, table[2].losses) == (5, 0, 5)  # every debate counts in the record
    assert table[1].rating + table[2].rating == 2000


def test_walk_outs_are_losses_but_not_completed_debates() -> None:
    walk_out = bout(1, 2, 1, MONDAY, completed=False)
    table = replay([walk_out, bout(1, 2, 2, MONDAY + timedelta(hours=1))], MONDAY)
    assert (table[1].wins, table[1].losses, table[1].completed) == (1, 1, 1)
    assert table[2].completed == 1 and table[2].average == 60  # the walk-out's scores don't count


def test_a_debate_is_completed_when_both_spoke_in_every_round() -> None:
    assert spoke_in_every_round(SCHEDULE, EVERY_ROUND)
    assert not spoke_in_every_round(SCHEDULE, EVERY_ROUND[:-1])
    assert not spoke_in_every_round(None, EVERY_ROUND)


def test_the_week_starts_on_monday_in_india() -> None:
    assert week_start(datetime(2026, 12, 20, 12, tzinfo=UTC)) == MONDAY
    # Sunday 19:00 UTC is already Monday in India: a new week.
    assert week_start(datetime(2026, 12, 20, 19, tzinfo=UTC)) == MONDAY + timedelta(days=7)


def test_boards_rank_each_period_and_pin_your_own_row() -> None:
    last_week = MONDAY - timedelta(days=2)
    table = replay(
        [
            bout(1, 2, 1, last_week),
            bout(1, 3, 1, last_week + timedelta(hours=1)),
            bout(2, 3, 2, MONDAY + timedelta(hours=9)),
            bout(3, 4, 3, MONDAY + timedelta(hours=10)),
        ],
        MONDAY,
    )
    listed = {1: "SilverTongue", 2: "AryaSpeaks", 3: "RebuttalRani"}  # 4 has no username yet

    everyone = board(table, "all", listed=listed, me=4, my_username=None, since=MONDAY)
    assert [row["username"] for row in everyone["rows"]] == ["SilverTongue", "AryaSpeaks", "RebuttalRani"]
    assert [row["rank"] for row in everyone["rows"]] == [1, 2, 3]
    assert everyone["me"] == {
        "rank": None,
        "username": None,
        "isMe": True,
        "completed": 1,
        "wins": 0,
        "losses": 1,
        "rating": table[4].rating,
        "value": table[4].rating,
    }
    assert everyone["standing"]["changes"] == table[4].changes

    week = board(table, "week", listed=listed, me=2, my_username="AryaSpeaks", since=MONDAY)
    # SilverTongue didn't debate this week; the week ranks rating won since Monday.
    assert [(row["username"], row["wins"], row["losses"]) for row in week["rows"]] == [
        ("AryaSpeaks", 1, 0),
        ("RebuttalRani", 1, 1),
    ]
    assert week["me"]["rank"] == 1 and week["me"]["isMe"] and week["rows"][0]["isMe"]
    assert week["since"] == MONDAY.isoformat()
    assert week["standing"]["wins"] == 1 and week["standing"]["losses"] == 1  # all time

    top = board(table, "top", listed=listed, me=1, my_username="SilverTongue", since=MONDAY)
    assert top["rows"] == [] and top["minDebates"] == 5 and top["me"]["value"] is None


def test_top_scorers_need_five_completed_debates_and_rank_by_average() -> None:
    bouts = [
        bout(1, 2, 1, MONDAY + timedelta(days=day), scores={1: 80, 2: 75})
        for day in range(5)  # one a day, so every one is rated
    ]
    bouts.append(bout(1, 3, 3, MONDAY + timedelta(days=5), scores={1: 70, 3: 90}))
    table = replay(bouts, MONDAY)
    top = board(table, "top", listed={1: "a1", 2: "b2", 3: "c3"}, me=3, my_username="c3", since=MONDAY)
    assert [(row["username"], row["value"]) for row in top["rows"]] == [("a1", 78), ("b2", 75)]
    assert top["me"]["rank"] is None and top["me"]["completed"] == 1


def test_a_board_shows_the_top_50_without_ids_or_names() -> None:
    bouts = [bout(100 + n, 200 + n, 100 + n, MONDAY + timedelta(minutes=n)) for n in range(40)]
    table = replay(bouts, MONDAY)
    listed = {user_id: f"user{user_id}" for user_id in table}
    shown = board(table, "all", listed=listed, me=239, my_username="user239", since=MONDAY)
    assert len(shown["rows"]) == BOARD_SIZE
    assert shown["me"]["rank"] == 80
    assert all(
        set(row) == {"rank", "username", "isMe", "completed", "wins", "losses", "rating", "value"}
        for row in shown["rows"]
    )


# ---------- The endpoint ----------


class Students:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.headers: dict[str, dict[str, str]] = {}
        self.ids: dict[str, int] = {}

    async def add(self, key: str, username: str | None) -> int:
        headers = auth(await signed_up_and_verified(self.client, f"{key}@school.in"))
        if username:
            assert (
                await self.client.patch("/v1/me", headers=headers, json={"username": username})
            ).status_code == 200
        self.headers[key] = headers
        self.ids[key] = (await self.client.get("/v1/me", headers=headers)).json()["id"]
        return self.ids[key]


@pytest.fixture
async def students() -> AsyncIterator[Students]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield Students(client)


async def judged(
    a: int, b: int, *, winner: int, at: datetime, scores: tuple[int, int], walked_out: bool = False
) -> str:
    """A finished debate as the room stores it: the challenge, every turn, and the verdict."""
    challenge_id = uuid.uuid4()
    async with SessionLocal() as session:
        session.add(
            Challenge(
                id=challenge_id,
                code=uuid.uuid4().hex[:6].upper(),
                challenger_id=a,
                opponent_id=b,
                topic={
                    "id": "phones",
                    "title": "This house would ban phones in schools",
                    "category": "education",
                },
                format="quick",
                side_preference="for",
                challenger_side="for",
                scheduled_at=at,
                status=ChallengeStatus.COMPLETED,
                expires_at=at + timedelta(days=1),
                started_at=at,
                ended_at=at,
                schedule=SCHEDULE,
            )
        )
        await session.flush()
        spoken = EVERY_ROUND[:2] if walked_out else EVERY_ROUND
        for seq, (slot, side) in enumerate(spoken):
            session.add(
                LiveEvent(
                    challenge_id=challenge_id,
                    seq=seq,
                    kind="turn",
                    user_id=a if side == "for" else b,
                    slot=slot,
                    payload={"slotIndex": slot, "side": side, "text": "…"},
                )
            )
        session.add(
            LiveResult(
                challenge_id=challenge_id,
                judge={
                    "winnerId": str(winner),
                    "margin": abs(scores[0] - scores[1]),
                    **({"forfeit": True} if walked_out else {}),
                    "scores": [
                        {"userId": str(a), "total": scores[0], "categories": []},
                        {"userId": str(b), "total": scores[1], "categories": []},
                    ],
                    "reasons": [],
                    "clashes": [],
                },
                reports={},
                sides={str(a): "for", str(b): "against"},
                judged_by="app",
                completed_at=at,
            )
        )
        await session.commit()
    return str(challenge_id)


async def test_leaderboard_endpoint(students: Students) -> None:
    riya = await students.add("riya", "riya_m")
    kabir = await students.add("kabir", "kabir_s")
    tester = await students.add("tester", "qa_bot")
    shy = await students.add("shy", None)
    async with SessionLocal() as session:
        await session.execute(update(Profile).where(Profile.user_id == tester).values(is_test=True))
        await session.commit()

    now = utcnow()
    first = await judged(riya, kabir, winner=riya, at=now - timedelta(days=30), scores=(81, 74))
    await judged(kabir, riya, winner=kabir, at=now - timedelta(days=29), scores=(77, 70), walked_out=True)
    await judged(riya, tester, winner=riya, at=now - timedelta(days=28), scores=(80, 60))
    last = await judged(shy, riya, winner=shy, at=now, scores=(72, 68))

    response = await students.client.get("/v1/live/leaderboard", headers=students.headers["riya"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["period"] == "all" and body["since"] is None
    # The test user and the student without a username are left out; their debates still count. Kabir's one
    # win was an upset (984 beat 1016), so he's ahead of Riya's 2 wins and 2 losses.
    assert [(row["username"], row["wins"], row["losses"], row["rating"]) for row in body["rows"]] == [
        ("kabir_s", 1, 1, 1001),
        ("riya_m", 2, 2, 998),
    ]
    assert body["me"]["rank"] == 2 and body["rows"][1]["isMe"] and not body["rows"][0]["isMe"]
    assert body["standing"]["completed"] == 3  # the walk-out isn't a completed debate
    assert body["standing"]["changes"][first] == 16
    assert body["standing"]["changes"][last] < 0
    assert body["standing"]["rating"] == 998
    assert (
        "Riya Mehta" not in response.text and "DPS" not in response.text and "@school.in" not in response.text
    )

    week = (
        await students.client.get("/v1/live/leaderboard?period=week", headers=students.headers["shy"])
    ).json()
    assert [row["username"] for row in week["rows"]] == ["riya_m"]  # shy won, but has no username yet
    assert week["me"]["username"] is None and week["me"]["rank"] is None and week["me"]["wins"] == 1
    assert week["standing"]["weekChange"] > 0

    top = (
        await students.client.get("/v1/live/leaderboard?period=top", headers=students.headers["riya"])
    ).json()
    assert top["rows"] == [] and top["me"]["completed"] == 3

    bad = await students.client.get("/v1/live/leaderboard?period=month", headers=students.headers["riya"])
    assert bad.status_code == 422
    assert (await students.client.get("/v1/live/leaderboard")).status_code == 401
