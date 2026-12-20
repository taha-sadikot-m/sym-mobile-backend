"""The one place that decides what a student may use (founder C6b): `can_use()` to ask, `use()` to count.

Every gated endpoint goes through here, so the app never decides on its own. Free limits follow v3.2 part 7:
- Chanakya: scored tries and translations share one weekly counter (5 free a week, starting again every
  Monday 00:00 India time; a quiet daily fair-use cap of 30 on Chanakya Unlimited). Chat messages have their
  own daily counter. The model speech plays once a day for free; Shadow mode is Unlimited-only.
- The full judge report of a debate (1 vs 1 or against the AI): 3 free a day, counted once per debate;
  included in every paid plan; a Pro feedback 5-pack adds more.
- Debate the AI: 5 free debates for life, counted once per debate when it starts; unlimited on a paid plan.
- MUN Single Player: 5 free sessions for life, then a 3-session pack; 10 a month on the MUN Plan. During a
  launch offer (if the admin sets one) it's free without counting. Counted when the session starts (once per
  run id), so a started session always finishes.

Counting is one atomic upsert that only increments below the limit, so two requests at once can never both
take the last one. Each call uses its own short transaction (like rate limits); when the work then fails,
`give_back()` returns the unit. All limits come from the admin's "plans" settings, read on every call, so a
change applies at once.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Literal

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.settings import PlanSettings
from app.core.db import SessionLocal
from app.models import AppSetting, Entitlement, PlanCredit, UsageCounter, UsageUnlock
from app.models.base import utcnow

Feature = Literal[
    "chanakya_try",
    "chanakya_translation",
    "chanakya_chat",
    "model_speech",
    "shadow_mode",
    "debate_pro_feedback",
    "debate_ai_session",
    "mun_single_session",
    "group_mun",
]
FEATURES: tuple[Feature, ...] = (
    "chanakya_try",
    "chanakya_translation",
    "chanakya_chat",
    "model_speech",
    "shadow_mode",
    "debate_pro_feedback",
    "debate_ai_session",
    "mun_single_session",
    "group_mun",
)
Via = Literal["free", "plan", "launch_offer", "pack"]
Reason = Literal[
    "daily_limit",
    "weekly_limit",
    "monthly_limit",
    "lifetime_limit",
    "fair_use",
    "plan_required",
    "not_launched",
]
# Days and months start at midnight India time, a week on Monday at 00:00 India time; lifetime never resets.
Period = Literal["day", "week", "month", "lifetime"]

CHANAKYA_PLANS = frozenset({"chanakya", "bundle"})
MUN_PLANS = frozenset({"mun", "bundle"})
PRO_PLANS = frozenset({"chanakya", "mun", "bundle"})
LIVE_STATUSES = ("active", "trialing", "cancelled")

INDIA = timezone(timedelta(hours=5, minutes=30), "IST")  # no daylight saving
EVER = date(2000, 1, 1)  # period_start of lifetime counters


def india_day(at: datetime) -> date:
    """The date in India at this moment."""
    return at.astimezone(INDIA).date()


def today() -> date:
    return india_day(datetime.now(UTC))


def week_start(day: date) -> date:
    """The Monday of the week `day` is in (the weekly limits start again on Monday at 00:00 India time)."""
    return day - timedelta(days=day.weekday())


def month_start(day: date) -> date:
    return day.replace(day=1)


def next_reset(period: Period | None, day: date) -> datetime | None:
    """When a counter starts again (midnight India time). Lifetime counters never do."""
    if period == "day":
        start = day + timedelta(days=1)
    elif period == "week":
        start = week_start(day) + timedelta(days=7)
    elif period == "month":
        start = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
    else:
        return None
    return datetime(start.year, start.month, start.day, tzinfo=INDIA)


def launch_offer_on(settings: PlanSettings, day: date) -> bool:
    return settings.launch_offer_ends is not None and day <= settings.launch_offer_ends


async def load_settings(session: AsyncSession) -> PlanSettings:
    row = await session.get(AppSetting, "plans")
    return PlanSettings.model_validate(row.value if row else {})


def is_live(row: Entitlement, now: datetime) -> bool:
    return row.status in LIVE_STATUSES and (row.renews_at is None or row.renews_at > now)


async def live_entitlements(session: AsyncSession, user_id: int) -> list[Entitlement]:
    now = utcnow()
    rows = await session.scalars(
        select(Entitlement).where(Entitlement.user_id == user_id).order_by(Entitlement.created_at)
    )
    return [row for row in rows if is_live(row, now)]


# ---------- Rules ----------


@dataclass(frozen=True)
class Rule:
    """How one feature is allowed right now for one student."""

    via: Via
    counter: str | None = None
    period: Period | None = None
    period_start: date | None = None
    limit: int | None = None  # None: no limit (the counter, if any, only keeps count)
    credit: str | None = None  # pack credits usable once the counter is used up
    reason: Reason = "plan_required"  # why it's refused once nothing is left
    upgrade: bool = True  # whether a plan or pack would help when refused
    quiet: bool = False  # an "unlimited" plan's fair-use cap: the app shows no counter


def rule_for(feature: Feature, settings: PlanSettings, plans: Iterable[str], day: date) -> Rule:
    held = set(plans)
    month = month_start(day)
    if feature in ("chanakya_try", "chanakya_translation"):
        if held & CHANAKYA_PLANS:
            return Rule(
                "plan",
                "chanakya_tries_day",
                "day",
                day,
                settings.fair_use_daily_tries,
                reason="fair_use",
                upgrade=False,
                quiet=True,
            )
        return Rule(
            "free",
            "chanakya_tries_week",
            "week",
            week_start(day),
            settings.free_weekly_chanakya_sessions,
            reason="weekly_limit",
        )
    if feature == "chanakya_chat":
        if held & CHANAKYA_PLANS:
            return Rule(
                "plan",
                "chanakya_chat_day",
                "day",
                day,
                settings.unlimited_daily_chat_messages,
                reason="fair_use",
                upgrade=False,
                quiet=True,
            )
        return Rule(
            "free", "chanakya_chat_day", "day", day, settings.daily_chat_messages, reason="daily_limit"
        )
    if feature == "model_speech":
        if held & CHANAKYA_PLANS:
            return Rule("plan")
        return Rule(
            "free", "model_speech_day", "day", day, settings.free_model_speech_per_day, reason="daily_limit"
        )
    if feature == "shadow_mode":
        return Rule("plan") if held & CHANAKYA_PLANS else Rule("free", limit=0)
    if feature == "debate_pro_feedback":
        if held & PRO_PLANS:
            return Rule("plan")
        return Rule(
            "free",
            "debate_pro_feedback_day",
            "day",
            day,
            settings.free_daily_judge_reports,
            credit="pro_feedback",
            reason="daily_limit" if settings.free_daily_judge_reports else "plan_required",
        )
    if feature == "debate_ai_session":
        if held & PRO_PLANS:
            return Rule("plan")
        return Rule(
            "free",
            "debate_ai_lifetime",
            "lifetime",
            EVER,
            settings.free_ai_debates,
            reason="lifetime_limit" if settings.free_ai_debates else "plan_required",
        )
    if feature == "mun_single_session":
        if launch_offer_on(settings, day):
            return Rule("launch_offer", "mun_sessions_month", "month", month)
        if held & MUN_PLANS:
            return Rule(
                "plan",
                "mun_sessions_month",
                "month",
                month,
                settings.mun_sessions_per_month,
                credit="mun_session",
                reason="monthly_limit",
            )
        return Rule(
            "free",
            "mun_single_lifetime",
            "lifetime",
            EVER,
            settings.free_mun_single_sessions,
            credit="mun_session",
            reason="lifetime_limit" if settings.free_mun_single_sessions else "plan_required",
        )
    if feature == "group_mun":
        if not settings.group_mun_enabled:
            return Rule("free", limit=0, reason="not_launched", upgrade=False)
        return Rule("plan") if held & MUN_PLANS else Rule("free", limit=0)
    raise ValueError(f"Unknown feature {feature}")


# ---------- Status ----------


@dataclass(frozen=True)
class FeatureStatus:
    allowed: bool
    remaining: int | None  # None: no limit
    limit: int | None
    used: int
    reason: Reason | None  # why it's refused (None when allowed)
    via: Via | None  # what allows it: the free allowance, a plan, the launch offer or a pack
    period: Period | None
    resets_at: datetime | None
    credits: int  # pack credits left for this feature
    upgrade: bool  # whether a plan or pack would help
    unlimited: bool  # a plan or the launch offer: the app shows no counter


def evaluate(rule: Rule, used: int, credits: int, day: date) -> FeatureStatus:
    usable_credits = credits if rule.credit else 0
    if rule.limit is None:
        return FeatureStatus(
            allowed=True,
            remaining=None,
            limit=None,
            used=used,
            reason=None,
            via=rule.via,
            period=rule.period,
            resets_at=None,
            credits=usable_credits,
            upgrade=False,
            unlimited=True,
        )
    left = max(0, rule.limit - used)
    allowed = left + usable_credits > 0
    return FeatureStatus(
        allowed=allowed,
        remaining=left + usable_credits,
        limit=rule.limit,
        used=used,
        reason=None if allowed else rule.reason,
        via=(rule.via if left > 0 else "pack") if allowed else None,
        period=rule.period,
        resets_at=next_reset(rule.period, day) if rule.counter else None,
        credits=usable_credits,
        upgrade=rule.upgrade and not allowed,
        unlimited=rule.quiet,
    )


async def _used(
    session: AsyncSession, user_id: int, pairs: Iterable[tuple[str, date]]
) -> dict[tuple[str, date], int]:
    wanted = set(pairs)
    if not wanted:
        return {}
    rows = await session.execute(
        select(UsageCounter.counter, UsageCounter.period_start, UsageCounter.used).where(
            UsageCounter.user_id == user_id,
            UsageCounter.counter.in_({counter for counter, _ in wanted}),
            UsageCounter.period_start.in_({start for _, start in wanted}),
        )
    )
    return {(counter, start): used for counter, start, used in rows if (counter, start) in wanted}


async def credits_left(session: AsyncSession, user_id: int) -> dict[str, int]:
    rows = await session.execute(
        select(PlanCredit.kind, func.sum(PlanCredit.quantity - PlanCredit.used))
        .where(PlanCredit.user_id == user_id)
        .group_by(PlanCredit.kind)
    )
    return {kind: int(total or 0) for kind, total in rows}


@dataclass
class Snapshot:
    settings: PlanSettings
    day: date
    entitlements: list[Entitlement]
    features: dict[Feature, FeatureStatus]
    credits: dict[str, int] = field(default_factory=dict)

    @property
    def plans(self) -> set[str]:
        return {row.plan for row in self.entitlements}


async def snapshot(session: AsyncSession, user_id: int, features: Iterable[Feature] = FEATURES) -> Snapshot:
    settings = await load_settings(session)
    day = today()
    rows = await live_entitlements(session, user_id)
    plans = {row.plan for row in rows}
    rules = {feature: rule_for(feature, settings, plans, day) for feature in features}
    used = await _used(
        session,
        user_id,
        [(rule.counter, rule.period_start) for rule in rules.values() if rule.counter and rule.period_start],
    )
    credits = await credits_left(session, user_id)
    return Snapshot(
        settings=settings,
        day=day,
        entitlements=rows,
        credits=credits,
        features={
            feature: evaluate(
                rule,
                used.get((rule.counter, rule.period_start), 0) if rule.counter and rule.period_start else 0,
                credits.get(rule.credit, 0) if rule.credit else 0,
                day,
            )
            for feature, rule in rules.items()
        },
    )


async def can_use(user_id: int, feature: Feature) -> FeatureStatus:
    """Ask without counting (e.g. to show a counter, or before starting slow work)."""
    async with SessionLocal() as session:
        return (await snapshot(session, user_id, [feature])).features[feature]


# ---------- Counting ----------


@dataclass(frozen=True)
class Ticket:
    """One use, counted. `remaining` is what's left after it (None: no limit)."""

    user_id: int
    feature: Feature
    status: FeatureStatus
    counter: str | None = None
    period_start: date | None = None
    credit_id: str | None = None
    ref: str | None = None
    already: bool = False  # this ref was counted before; nothing was taken now

    @property
    def remaining(self) -> int | None:
        return self.status.remaining

    @property
    def day(self) -> date | None:
        return self.period_start


MESSAGES: dict[tuple[str, str], str] = {
    ("chanakya_try", "weekly_limit"): (
        "You’ve used this week’s {limit} free sessions. They come back on Monday, or practise as much as you "
        "like with Chanakya Unlimited."
    ),
    ("chanakya_translation", "weekly_limit"): (
        "You’ve used this week’s {limit} free sessions. They come back on Monday, or translate as much as "
        "you like with Chanakya Unlimited."
    ),
    ("chanakya_chat", "daily_limit"): (
        "You’ve sent Chanakya {limit} messages today. Come back tomorrow — the Academy and Resources are "
        "open any time."
    ),
    (
        "model_speech",
        "daily_limit",
    ): "You’ve played today’s free model speech. It’s included in Chanakya Unlimited.",
    ("shadow_mode", "plan_required"): "Shadow mode is included in Chanakya Unlimited.",
    ("debate_pro_feedback", "daily_limit"): (
        "You’ve opened today’s {limit} free full judge reports. Come back tomorrow, or get every report with "
        "Chanakya Unlimited or the MUN Plan."
    ),
    ("debate_pro_feedback", "plan_required"): (
        "Full judge reports are included in Chanakya Unlimited and the MUN Plan."
    ),
    ("debate_ai_session", "lifetime_limit"): (
        "You’ve used your {limit} free debates against the AI. Debating friends stays free, and Chanakya "
        "Unlimited or the MUN Plan let you keep debating the AI."
    ),
    ("debate_ai_session", "plan_required"): (
        "Debating the AI is included in Chanakya Unlimited and the MUN Plan. Debating friends is free."
    ),
    ("mun_single_session", "lifetime_limit"): (
        "You’ve used your {limit} free Single Player sessions. Get the MUN Plan or a 3-session pack to keep "
        "going."
    ),
    (
        "mun_single_session",
        "plan_required",
    ): "Get the MUN Plan or a 3-session pack to start a Single Player session.",
    ("mun_single_session", "monthly_limit"): (
        "You’ve used this month’s {limit} sessions. A 3-session pack adds more, or wait for next month."
    ),
    ("group_mun", "plan_required"): "Group MUN is included in the MUN Plan.",
    ("group_mun", "not_launched"): "Group MUN isn’t open yet.",
}
FAIR_USE = "That’s a lot of practice today! Rest your voice and come back tomorrow."
# Chanakya's limits keep the 429 `daily_limit` code (with `kind`) that every app version already understands,
# whatever the period; `reason` says which limit it was (weekly_limit for the v3.2 free sessions).
LEGACY_KIND = {
    "chanakya_try": "scored_attempts",
    "chanakya_translation": "scored_attempts",
    "chanakya_chat": "chat_messages",
}


def refusal(feature: Feature, result: FeatureStatus) -> HTTPException:
    """429 `daily_limit` for Chanakya's counters (as before), 402 `limit_reached` for the rest."""
    reason = result.reason or "plan_required"
    if reason == "fair_use":
        message = FAIR_USE
    else:
        message = MESSAGES.get((feature, reason), "This is included in a paid plan.").format(
            limit=result.limit
        )
    daily = feature in LEGACY_KIND
    detail: dict[str, object] = {
        "message": message,
        "code": "daily_limit" if daily else "limit_reached",
        "feature": feature,
        "reason": reason,
        "limit": result.limit,
        "remaining": 0,
        "upgrade": result.upgrade,
    }
    if daily:
        detail["kind"] = LEGACY_KIND[feature]
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS if daily else status.HTTP_402_PAYMENT_REQUIRED, detail=detail
    )


async def _count(session: AsyncSession, user_id: int, rule: Rule) -> int | None:
    """Add one to the rule's counter, only below its limit. The new count, or None when it was full."""
    assert rule.counter and rule.period_start
    values = {"user_id": user_id, "counter": rule.counter, "period_start": rule.period_start, "used": 1}
    stmt = pg_insert(UsageCounter).values(**values)
    if rule.limit is not None and rule.limit <= 0:
        return None
    stmt = stmt.on_conflict_do_update(
        index_elements=[UsageCounter.user_id, UsageCounter.counter, UsageCounter.period_start],
        set_={"used": UsageCounter.used + 1},
        where=(UsageCounter.used < rule.limit) if rule.limit is not None else None,
    )
    return await session.scalar(stmt.returning(UsageCounter.used))


async def _take_credit(session: AsyncSession, user_id: int, kind: str) -> str | None:
    """Use one pack credit, oldest pack first."""
    taken = await session.scalar(
        text(
            """
            UPDATE mobile.plan_credits SET used = used + 1
            WHERE id = (
                SELECT id FROM mobile.plan_credits
                WHERE user_id = :user_id AND kind = :kind AND used < quantity
                ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            RETURNING id
            """
        ),
        {"user_id": user_id, "kind": kind},
    )
    return str(taken) if taken else None


async def use(user_id: int, feature: Feature, ref: str | None = None) -> Ticket:
    """Count one use, or raise the refusal (counting nothing). With `ref`, the same thing counts once."""
    async with SessionLocal() as session:
        settings = await load_settings(session)
        day = today()
        plans = {row.plan for row in await live_entitlements(session, user_id)}
        rule = rule_for(feature, settings, plans, day)
        if ref is not None:
            seen = await session.scalar(
                select(UsageUnlock.id).where(
                    UsageUnlock.user_id == user_id, UsageUnlock.feature == feature, UsageUnlock.ref == ref
                )
            )
            if seen is not None:
                current = (await snapshot(session, user_id, [feature])).features[feature]
                return Ticket(user_id, feature, current, ref=ref, already=True)

        counted = credit_id = None
        via: Via | None = rule.via
        if rule.counter:
            counted = await _count(session, user_id, rule)
        if counted is None and rule.credit:
            credit_id = await _take_credit(session, user_id, rule.credit)
            via = "pack" if credit_id else None
        free_pass = rule.limit is None  # a plan or the launch offer with nothing to count against
        if counted is None and credit_id is None and not free_pass:
            await session.rollback()
            current = (await snapshot(session, user_id, [feature])).features[feature]
            raise refusal(feature, current)

        if ref is not None:
            inserted = await session.scalar(
                pg_insert(UsageUnlock)
                .values(user_id=user_id, feature=feature, ref=ref[:100], via=via or rule.via)
                .on_conflict_do_nothing()
                .returning(UsageUnlock.id)
            )
            if inserted is None:  # the same ref at the same moment: the other request counted it
                await session.rollback()
                current = (await snapshot(session, user_id, [feature])).features[feature]
                return Ticket(user_id, feature, current, ref=ref, already=True)
        await session.commit()
        after = (await snapshot(session, user_id, [feature])).features[feature]
    return Ticket(
        user_id,
        feature,
        after,
        counter=rule.counter if counted is not None else None,
        period_start=rule.period_start if counted is not None else None,
        credit_id=credit_id,
        ref=ref,
    )


async def give_back(ticket: Ticket) -> None:
    """Undo `use` (the work it paid for didn't happen)."""
    if ticket.already:
        return
    async with SessionLocal() as session:
        if ticket.counter and ticket.period_start:
            await session.execute(
                update(UsageCounter)
                .where(
                    UsageCounter.user_id == ticket.user_id,
                    UsageCounter.counter == ticket.counter,
                    UsageCounter.period_start == ticket.period_start,
                    UsageCounter.used > 0,
                )
                .values(used=UsageCounter.used - 1)
            )
        if ticket.credit_id:
            await session.execute(
                text(
                    "UPDATE mobile.plan_credits SET used = used - 1 WHERE id = CAST(:id AS uuid) AND used > 0"
                ),
                {"id": ticket.credit_id},
            )
        if ticket.ref is not None:
            await session.execute(
                delete(UsageUnlock).where(
                    UsageUnlock.user_id == ticket.user_id,
                    UsageUnlock.feature == ticket.feature,
                    UsageUnlock.ref == ticket.ref,
                )
            )
        await session.commit()
