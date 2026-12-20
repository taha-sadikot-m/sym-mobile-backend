"""Chanakya's allowance (spec 8), kept for the endpoints that already use it (the name is older than v3.2).

The counting itself lives in app.plans.entitlements (one system for every limit, founder C6b): scored attempts
are the `chanakya_try` feature (5 free a week from Monday 00:00 India time, a daily fair-use cap on Chanakya
Unlimited) and chat messages `chanakya_chat` (a day). The Academy and Resources are unlimited and never come
here.
"""

from typing import Literal

from app.core.db import SessionLocal
from app.plans import entitlements
from app.plans.entitlements import Ticket, today

Kind = Literal["scored_attempts", "chat_messages"]

FEATURE: dict[Kind, entitlements.Feature] = {
    "scored_attempts": "chanakya_try",
    "chat_messages": "chanakya_chat",
}

__all__ = ["FEATURE", "Kind", "Ticket", "allowance", "give_back", "take", "today", "used_today"]


async def take(user_id: int, kind: Kind) -> Ticket:
    """Count one use; raise 429 `daily_limit` once the limit is reached (counting nothing; `reason` says
    which limit it was)."""
    return await entitlements.use(user_id, FEATURE[kind])


async def give_back(ticket: Ticket) -> None:
    """Undo `take` (the AI couldn't answer, so the attempt didn't happen on the server)."""
    await entitlements.give_back(ticket)


async def allowance(user_id: int) -> dict[Kind, entitlements.FeatureStatus]:
    async with SessionLocal() as session:
        snap = await entitlements.snapshot(session, user_id, list(FEATURE.values()))
    return {kind: snap.features[feature] for kind, feature in FEATURE.items()}


async def used_today(user_id: int) -> dict[Kind, int]:
    return {kind: status.used for kind, status in (await allowance(user_id)).items()}
