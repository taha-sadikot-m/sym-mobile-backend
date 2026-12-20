"""1 vs 1 debate standings: the SYM Debate Rating, records, levels and the three leaderboards (v3.2 part 5).

Nothing here is stored. Every judged debate is replayed in order: ratings start at 1000 and move by Elo
with K = 32, so beating a stronger opponent earns more. Against the same opponent only the first 3 debates
of a day (India time) change the rating; later ones still count as wins and losses. A walk-out is a loss
for the one who left (the verdict already says so) and isn't a completed debate. A debate is completed when
both students spoke in every round, the same rule the room uses before judging. Levels and the Top scorers
average count completed debates only.

The replay reads every result on each request, which is fine at launch scale. When it gets slow, keep each
student's rating in a table updated as results are stored, and replay only to rebuild it.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from app.plans.entitlements import INDIA

START_RATING = 1000
K = 32
RATED_PER_PAIR_PER_DAY = 3
TOP_SCORERS_MIN_DEBATES = 5
BOARD_SIZE = 50

Period = Literal["week", "all", "top"]


@dataclass(frozen=True)
class Bout:
    """One judged debate between two students."""

    id: str
    at: datetime
    debaters: tuple[int, int]
    # The judge's winner; None only if the stored verdict names neither debater.
    winner: int | None
    completed: bool
    scores: Mapping[int, int]


@dataclass
class Standing:
    rating: int = START_RATING
    debates: int = 0
    wins: int = 0
    losses: int = 0
    completed: int = 0
    score_sum: int = 0
    week_debates: int = 0
    week_wins: int = 0
    week_losses: int = 0
    week_change: int = 0
    # Rating change from each debate, by challenge id (0 when the fair-use rule left it unrated).
    changes: dict[str, int] = field(default_factory=dict)

    @property
    def average(self) -> int | None:
        return round(self.score_sum / self.completed) if self.completed else None


def expected(rating: int, opponent: int) -> float:
    return 1 / (1 + 10 ** ((opponent - rating) / 400))


def week_start(now: datetime) -> datetime:
    """Monday 00:00 in India of the week `now` falls in."""
    local = now.astimezone(INDIA)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime(monday.year, monday.month, monday.day, tzinfo=INDIA)


def spoke_in_every_round(schedule: Mapping[str, Any] | None, turns: Iterable[tuple[int, str]]) -> bool:
    """Every speaking slot has its owner's turn (cross-examination slots have no single owner)."""
    if not schedule:
        return False
    owners = {
        (slot["index"], slot["side"]) for slot in schedule.get("slots", []) if slot["phase"] != "crossex"
    }
    return bool(owners) and owners <= set(turns)


def replay(bouts: Iterable[Bout], since: datetime) -> dict[int, Standing]:
    """Each student's standing after every debate, oldest first. `since` starts this week."""
    table: dict[int, Standing] = defaultdict(Standing)
    rated: Counter[tuple[int, int, date]] = Counter()
    for bout in sorted(bouts, key=lambda item: (item.at, item.id)):
        a, b = bout.debaters
        first, second = table[a], table[b]
        pair = (min(a, b), max(a, b), bout.at.astimezone(INDIA).date())
        rated[pair] += 1
        change = {a: 0, b: 0}
        if bout.winner is not None and rated[pair] <= RATED_PER_PAIR_PER_DAY:
            score = 1.0 if bout.winner == a else 0.0
            likely = expected(first.rating, second.rating)
            change[a] = round(first.rating + K * (score - likely)) - first.rating
            change[b] = round(second.rating + K * ((1 - score) - (1 - likely))) - second.rating
        this_week = bout.at >= since
        for user_id, standing in ((a, first), (b, second)):
            standing.rating += change[user_id]
            standing.changes[bout.id] = change[user_id]
            standing.debates += 1
            won = bout.winner == user_id
            lost = bout.winner is not None and not won
            standing.wins += won
            standing.losses += lost
            if this_week:
                standing.week_debates += 1
                standing.week_wins += won
                standing.week_losses += lost
                standing.week_change += change[user_id]
            if bout.completed:
                standing.completed += 1
                standing.score_sum += bout.scores.get(user_id, 0)
    return dict(table)


def _value(standing: Standing, period: Period) -> int | None:
    """What the period ranks by, or None when the student isn't on that board."""
    if period == "week":
        return standing.week_change if standing.week_debates else None
    if period == "top":
        return standing.average if standing.completed >= TOP_SCORERS_MIN_DEBATES else None
    return standing.rating if standing.debates else None


def _order(standing: Standing, period: Period) -> tuple[int, ...]:
    if period == "week":
        return (-standing.week_change, -standing.week_wins, -standing.rating)
    if period == "top":
        return (-(standing.average or 0), -standing.completed, -standing.rating)
    return (-standing.rating, -standing.wins, standing.losses)


def _row(
    standing: Standing, period: Period, *, rank: int | None, username: str | None, mine: bool
) -> dict[str, Any]:
    week = period == "week"
    return {
        "rank": rank,
        "username": username,
        "isMe": mine,
        # Levels come from completed debates, always all time.
        "completed": standing.completed,
        "wins": standing.week_wins if week else standing.wins,
        "losses": standing.week_losses if week else standing.losses,
        "rating": standing.rating,
        "value": _value(standing, period),
    }


def board(
    table: Mapping[int, Standing],
    period: Period,
    *,
    listed: Mapping[int, str],
    me: int,
    my_username: str | None,
    since: datetime,
) -> dict[str, Any]:
    """The top 50 for a period, your own row (ranked only if you're listed) and your all-time standing.

    `listed` maps each student who may appear to their username: students without a username, test users
    and paused accounts are left out of the rows (their debates still count for their opponents' ratings).
    Rows never carry an account id or a real name.
    """
    ranked = sorted(
        (
            (user_id, standing)
            for user_id, standing in table.items()
            if user_id in listed and _value(standing, period) is not None
        ),
        key=lambda item: (*_order(item[1], period), listed[item[0]].lower()),
    )
    ranks = {user_id: index + 1 for index, (user_id, _) in enumerate(ranked)}
    mine = table.get(me, Standing())
    return {
        "period": period,
        "since": since.isoformat() if period == "week" else None,
        "minDebates": TOP_SCORERS_MIN_DEBATES if period == "top" else None,
        "rows": [
            _row(standing, period, rank=ranks[user_id], username=listed[user_id], mine=user_id == me)
            for user_id, standing in ranked[:BOARD_SIZE]
        ],
        "me": _row(mine, period, rank=ranks.get(me), username=my_username, mine=True),
        "standing": {
            "rating": mine.rating,
            "debates": mine.debates,
            "completed": mine.completed,
            "wins": mine.wins,
            "losses": mine.losses,
            "weekChange": mine.week_change,
            "changes": mine.changes,
        },
    }
