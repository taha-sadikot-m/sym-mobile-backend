"""Storing reports: the app's uploads (once per client id) and the server's own copy of each live debate."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Challenge, FeedbackReport


async def store(session: AsyncSession, user_id: int, values: dict[str, Any]) -> tuple[uuid.UUID, bool]:
    """Insert one report; a client id the student already used returns the stored one unchanged.

    Returns (id, created). Doesn't commit.
    """
    inserted = await session.execute(
        insert(FeedbackReport)
        .values(id=uuid.uuid4(), user_id=user_id, **values)
        .on_conflict_do_nothing(index_elements=[FeedbackReport.user_id, FeedbackReport.client_id])
        .returning(FeedbackReport.id)
    )
    new_id = inserted.scalar_one_or_none()
    if new_id is not None:
        return new_id, True
    existing = await session.scalar(
        select(FeedbackReport.id).where(
            FeedbackReport.user_id == user_id, FeedbackReport.client_id == values["client_id"]
        )
    )
    assert existing is not None
    return existing, False


def live_client_id(challenge_id: uuid.UUID) -> str:
    return f"live:{challenge_id}"


async def store_live(
    session: AsyncSession,
    challenge: Challenge,
    *,
    judge: dict[str, Any],
    reports: dict[str, Any],
    sides: dict[str, str],
    judged_by: str,
    names: dict[str, str],
    completed_at: datetime,
) -> None:
    """A 'debate' report for each debater when a live debate is judged (doesn't commit).

    Written here rather than uploaded by the phones, so it exists even if a debater never opens the result.
    The private report is filled in later by `attach_live_report` when the phones' built-in judge wrote it.
    """
    scores_by_user = {str(entry.get("userId")): entry for entry in judge.get("scores", [])}
    for uid, side in sides.items():
        entry = scores_by_user.get(uid, {})
        categories = [item for item in entry.get("categories", []) if isinstance(item, dict)]
        scores: dict[str, float] = {
            str(item["id"]): float(item["score"])
            for item in categories
            if "id" in item and isinstance(item.get("score"), int | float)
        }
        if isinstance(entry.get("total"), int | float):
            scores["overall"] = float(entry["total"])
        opponent = next((name for other, name in names.items() if other != uid), "your opponent")
        values = {
            "client_id": live_client_id(challenge.id),
            "source": "debate",
            "ref_id": str(challenge.id),
            "reason_or_motion": str(challenge.topic.get("title", "Live debate"))[:300],
            "scores": scores,
            "report": {
                "kind": "live",
                "challengeId": str(challenge.id),
                "side": side,
                "won": str(judge.get("winnerId")) == uid,
                "forfeit": bool(judge.get("forfeit")),
                "opponentName": opponent,
                "judgedBy": judged_by,
                "reasons": list(judge.get("reasons", []))[:6],
                "categories": categories,
                "report": reports.get(uid),
            },
            "created_at": completed_at,
        }
        stmt = insert(FeedbackReport).values(id=uuid.uuid4(), user_id=int(uid), **values)
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=[FeedbackReport.user_id, FeedbackReport.client_id],
                set_={"scores": stmt.excluded.scores, "report": stmt.excluded.report},
            )
        )


async def attach_live_report(
    session: AsyncSession, challenge_id: uuid.UUID, user_id: int, report: dict[str, Any]
) -> None:
    """The debater's private report, written on their phone when the built-in judge decided (no commit)."""
    row = await session.scalar(
        select(FeedbackReport).where(
            FeedbackReport.user_id == user_id, FeedbackReport.client_id == live_client_id(challenge_id)
        )
    )
    if row is not None and not row.report.get("report"):
        row.report = {**row.report, "report": report}
