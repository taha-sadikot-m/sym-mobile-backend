"""Money on the founder's dashboard (founder C13, section 6).

Plans and payments (founder C6) are being built separately. This module is the only place the dashboard reads
them, so when those tables land only the queries below change. Until a table exists its numbers are zero and
`set_up` says what is missing; a query that no longer matches the table's columns is reported the same way
instead of breaking the dashboard.

What the queries expect (mobile schema; amounts in paise, prices include GST):
- entitlements: user_id, plan ('free'|'chanakya'|'mun'|'bundle'), status ('active'|'trial'|…), source
  ('play'|'apple'|'web'|'school'|'promo') — C6b.
- payments: user_id, provider ('play'|'apple'|'razorpay'), amount_paise, status ('paid'), created_at.
- event_registrations: user_id, fee_paise, status ('paid'), created_at — C7.
Test users are left out like everywhere else (app.core.real_users).
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.admin_dashboard.metrics import AiCostOut, ai_cost, month_start

PROVIDERS = ("play", "apple", "razorpay")


class MoneyOut(BaseModel):
    set_up: bool
    missing: list[str]  # tables (or columns) not there yet; empty when everything is set up
    paying_by_plan: dict[str, int]
    trials_running: int
    # By provider: play (Google Play), apple (App Store), razorpay (web).
    revenue_this_month_inr: dict[str, float]
    revenue_total_this_month_inr: float
    event_registrations_this_month: int
    event_fees_this_month_inr: float
    ai: AiCostOut


async def _exists(session: AsyncSession, table: str) -> bool:
    found = await session.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": f"mobile.{table}"})
    return bool(found)


async def _rows(session: AsyncSession, sql: str, params: dict[str, Any]) -> list[Any] | None:
    """Run a read in a savepoint; None if the table's columns aren't what this module expects."""
    try:
        async with session.begin_nested():
            return list(await session.execute(text(sql), params))
    except (ProgrammingError, DBAPIError):
        return None


async def money_summary(session: AsyncSession, now: datetime | None = None) -> MoneyOut:
    start = month_start(now)
    missing: list[str] = []
    paying: dict[str, int] = {}
    trials = 0
    revenue = dict.fromkeys(PROVIDERS, 0.0)
    registrations, fees = 0, 0.0

    if await _exists(session, "entitlements"):
        rows = await _rows(
            session,
            "SELECT plan, status, count(*) FROM mobile.entitlements WHERE plan <> 'free' "
            "AND status IN ('active', 'trial', 'trialing') "
            "AND user_id NOT IN (SELECT user_id FROM mobile.profiles WHERE is_test) GROUP BY plan, status",
            {},
        )
        if rows is None:
            missing.append("entitlements (columns changed)")
        for plan, status, count in rows or []:
            if status == "active":
                paying[plan] = paying.get(plan, 0) + count
            else:
                trials += count
    else:
        missing.append("entitlements")

    if await _exists(session, "payments"):
        rows = await _rows(
            session,
            "SELECT provider, coalesce(sum(amount_paise), 0) FROM mobile.payments "
            "WHERE status = 'paid' AND created_at >= :start "
            "AND user_id NOT IN (SELECT user_id FROM mobile.profiles WHERE is_test) GROUP BY provider",
            {"start": start},
        )
        if rows is None:
            missing.append("payments (columns changed)")
        for provider, paise in rows or []:
            revenue[provider] = revenue.get(provider, 0.0) + float(paise) / 100
    else:
        missing.append("payments")

    if await _exists(session, "event_registrations"):
        rows = await _rows(
            session,
            "SELECT count(*), coalesce(sum(fee_paise), 0) FROM mobile.event_registrations "
            "WHERE status = 'paid' AND created_at >= :start "
            "AND user_id NOT IN (SELECT user_id FROM mobile.profiles WHERE is_test)",
            {"start": start},
        )
        if rows is None:
            missing.append("event_registrations (columns changed)")
        else:
            registrations, fees = int(rows[0][0]), float(rows[0][1]) / 100
    else:
        missing.append("event_registrations")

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
