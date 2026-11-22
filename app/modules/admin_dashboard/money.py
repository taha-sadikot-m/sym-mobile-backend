"""Money on the founder's dashboard (founder C13, section 6).

Reads the plans and payments tables (founder C6, `app/models/plans.py`): who is paying, who is in a free
trial, and revenue this month by provider (amounts in paise; prices include GST; sandbox purchases left
out). Events (founder C7) aren't built yet, so `set_up` lists them as missing and their numbers stay zero.
Test users are left out like everywhere else (app.core.real_users).
"""

from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.real_users import real_user
from app.models.base import utcnow
from app.models.plans import Entitlement, Purchase
from app.modules.admin_dashboard.metrics import AiCostOut, ai_cost, month_start

PROVIDERS = ("play", "apple", "razorpay")


class MoneyOut(BaseModel):
    set_up: bool
    missing: list[str]  # parts not built yet (events); empty when everything is set up
    paying_by_plan: dict[str, int]
    trials_running: int
    # By provider: play (Google Play), apple (App Store), razorpay (web).
    revenue_this_month_inr: dict[str, float]
    revenue_total_this_month_inr: float
    event_registrations_this_month: int
    event_fees_this_month_inr: float
    ai: AiCostOut


async def money_summary(session: AsyncSession, now: datetime | None = None) -> MoneyOut:
    start = month_start(now)
    moment = now or utcnow()
    # Paying: active plans, and cancelled ones still running until their end date (school/promo grants count).
    still_on = (Entitlement.status == "active") | (
        (Entitlement.status == "cancelled") & (func.coalesce(Entitlement.renews_at, moment) > moment)
    )
    paying = {
        plan: count
        for plan, count in await session.execute(
            select(Entitlement.plan, func.count(func.distinct(Entitlement.user_id)))
            .where(still_on, real_user(Entitlement.user_id))
            .group_by(Entitlement.plan)
        )
    }
    trials = int(
        await session.scalar(
            select(func.count(func.distinct(Entitlement.user_id))).where(
                Entitlement.status == "trialing", real_user(Entitlement.user_id)
            )
        )
        or 0
    )
    revenue = dict.fromkeys(PROVIDERS, 0.0)
    for provider, paise in await session.execute(
        select(Purchase.provider, func.coalesce(func.sum(Purchase.amount_paise), 0))
        .where(
            Purchase.status == "paid",
            Purchase.test.is_(False),
            Purchase.created_at >= start,
            real_user(Purchase.user_id),
        )
        .group_by(Purchase.provider)
    ):
        revenue[provider] = revenue.get(provider, 0.0) + float(paise) / 100
    missing = ["event_registrations"]
    registrations, fees = 0, 0.0

    return MoneyOut(
        set_up=not missing,
        missing=missing,
        paying_by_plan=paying,
        trials_running=trials,
        revenue_this_month_inr=revenue,
        revenue_total_this_month_inr=round(sum(revenue.values()), 2),
        event_registrations_this_month=registrations,
        event_fees_this_month_inr=round(fees, 2),
        ai=await ai_cost(session),
    )
