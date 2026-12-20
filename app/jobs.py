"""Scheduled work: debate reminders, free-trial reminders, feedback emails and data clean-up.

Run every 5 minutes by Render's cron job (`python -m app.jobs`), or from the admin console's System page.
Each job records a row in mobile.job_runs. The clean-up runs at most once a day.

What the clean-up removes (the retention rules in docs/DATA_AND_PRIVACY.md):
- sign-in codes a day after they expire; sign-in sessions 30 days after they end
- rate-limit counters after 2 days; admin sessions 30 days after they end
- notification log and the feedback-email log after 90 days; AI usage log after 400 days; daily usage
  counters after 30 days, weekly ones after 60 days and monthly ones after 400 days (lifetime counters, e.g.
  free AI debates used, are kept)
- unanswered challenges are marked expired once their 48 hours pass
- invited students with no answer 30 days after the last invite are marked declined and their contact
  details deleted; only the anonymous count stays (founder C12)
- students' own study guides when they expire (30 days); research packs nobody has opened for 180 days
No audio is ever stored, so there is none to delete.
"""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update

from app.core import email
from app.core.db import SessionLocal, engine
from app.models import (
    AdminSession,
    AiCall,
    EmailCode,
    Guide,
    JobRun,
    Notification,
    Profile,
    RateLimit,
    RefreshToken,
    ResearchPack,
    ResearchPackView,
    SentEmail,
    UsageCounter,
)
from app.models.base import utcnow
from app.models.live import Challenge, ChallengeStatus
from app.models.plans import Entitlement
from app.modules.live import alerts
from app.modules.me.safety import needs_consent
from app.notify import emails as feedback_emails
from app.notify.push import notify
from app.plans import entitlements
from app.plans.products import PRODUCTS
from app.students import invites
from app.web.users import users

log = logging.getLogger("sym.jobs")

REMIND_BEFORE = timedelta(minutes=15)
CLEANUP_EVERY = timedelta(hours=23)
TRIAL_REMIND_BEFORE = timedelta(days=2)


async def send_reminders() -> dict[str, Any]:
    """Remind both students 15 minutes before an accepted debate (once per scheduled time)."""
    now = utcnow()
    async with SessionLocal() as session:
        due = list(
            await session.scalars(
                select(Challenge)
                .where(
                    Challenge.status == ChallengeStatus.ACCEPTED,
                    Challenge.reminder.is_(True),
                    Challenge.reminded_at.is_(None),
                    Challenge.scheduled_at > now,
                    Challenge.scheduled_at <= now + REMIND_BEFORE,
                )
                .with_for_update(skip_locked=True)
            )
        )
        for challenge in due:
            challenge.reminded_at = now
        await session.commit()
    for challenge in due:
        title, body = alerts.message("challenge.reminder", challenge)
        await notify(
            [challenge.challenger_id, *([challenge.opponent_id] if challenge.opponent_id else [])],
            kind="challenge.reminder",
            title=title,
            body=body,
            data={"type": "challenge.reminder", "challengeId": str(challenge.id)},
        )
    return {"reminded": len(due)}


async def send_trial_reminders() -> dict[str, Any]:
    """Two days before a free trial ends: a push to the student, and an email to an under-18's parent."""
    now = utcnow()
    async with SessionLocal() as session:
        due = list(
            await session.scalars(
                select(Entitlement)
                .where(
                    Entitlement.status == "trialing",
                    Entitlement.trial_reminded_at.is_(None),
                    Entitlement.trial_ends_at > now,
                    Entitlement.trial_ends_at <= now + TRIAL_REMIND_BEFORE,
                )
                .with_for_update(skip_locked=True)
            )
        )
        for row in due:
            row.trial_reminded_at = now
        settings = await entitlements.load_settings(session)
        people = {
            user_id: (profile, name)
            for user_id, profile, name in await session.execute(
                select(Profile.user_id, Profile, users.c.full_name)
                .join(users, users.c.id == Profile.user_id)
                .where(Profile.user_id.in_([row.user_id for row in due]))
            )
        }
        await session.commit()
    parents = 0
    for row in due:
        assert row.trial_ends_at is not None
        product = PRODUCTS.get((row.product_id or "").split(":", 1)[0])
        plan = product.name if product else "your plan"
        local = row.trial_ends_at.astimezone(entitlements.INDIA)
        ends_on = f"{local.day} {local:%b}"
        price_line = product.price_line(settings, 0) if product else ""
        await notify(
            [row.user_id],
            kind="plan.trial_ending",
            title="Your free trial ends soon",
            body=f"{plan}: your free trial ends on {ends_on}. {price_line} Cancel in My Growth → Plans.",
            data={"type": "plan.trial_ending", "url": "/account/plans"},
        )
        profile, name = people.get(row.user_id, (None, ""))
        if profile is not None and profile.parent_email and needs_consent(profile):
            parents += 1
            await email.send(
                email.trial_reminder_email(
                    to=profile.parent_email, student=name, plan=plan, ends_on=ends_on, price_line=price_line
                )
            )
    return {"reminded": len(due), "parents_emailed": parents}


async def clean_up() -> dict[str, Any]:
    now = utcnow()
    counts: dict[str, Any] = {}
    async with SessionLocal() as session:
        steps = {
            "email_codes": delete(EmailCode).where(EmailCode.expires_at < now - timedelta(days=1)),
            "refresh_tokens": delete(RefreshToken).where(
                or_(
                    RefreshToken.expires_at < now - timedelta(days=30),
                    RefreshToken.revoked_at < now - timedelta(days=30),
                )
            ),
            "rate_limits": delete(RateLimit).where(RateLimit.window_start < now - timedelta(days=2)),
            "admin_sessions": delete(AdminSession).where(
                or_(
                    AdminSession.expires_at < now - timedelta(days=30),
                    AdminSession.revoked_at < now - timedelta(days=30),
                )
            ),
            "notifications": delete(Notification).where(Notification.created_at < now - timedelta(days=90)),
            "sent_emails": delete(SentEmail).where(SentEmail.created_at < now - timedelta(days=90)),
            "ai_calls": delete(AiCall).where(AiCall.created_at < now - timedelta(days=400)),
            "own_guides": delete(Guide).where(Guide.owner_user_id.is_not(None), Guide.expires_at < now),
            "research_packs": delete(ResearchPack).where(
                ResearchPack.generated_at < now - timedelta(days=180),
                ~select(ResearchPackView.pack_id)
                .where(
                    ResearchPackView.pack_id == ResearchPack.id,
                    ResearchPackView.opened_at > now - timedelta(days=180),
                )
                .exists(),
            ),
            "usage_counters": delete(UsageCounter).where(
                or_(
                    UsageCounter.counter.endswith("_day")
                    & (UsageCounter.period_start < (now - timedelta(days=30)).date()),
                    UsageCounter.counter.endswith("_week")
                    & (UsageCounter.period_start < (now - timedelta(days=60)).date()),
                    UsageCounter.counter.endswith("_month")
                    & (UsageCounter.period_start < (now - timedelta(days=400)).date()),
                )
            ),
            "challenges_expired": update(Challenge)
            .where(
                Challenge.status.in_([ChallengeStatus.PENDING, ChallengeStatus.COUNTERED]),
                Challenge.expires_at < now,
            )
            .values(status=ChallengeStatus.EXPIRED),
        }
        for name, stmt in steps.items():
            result = await session.execute(stmt)
            counts[name] = getattr(result, "rowcount", 0)
        counts["invites_declined"] = await invites.decline_stale(session, now)
        await session.commit()
    return counts


async def _record(name: str, work: Any) -> JobRun:
    async with SessionLocal() as session:
        run = JobRun(name=name)
        session.add(run)
        await session.commit()
        try:
            run.details = await work()
            run.ok = True
        except Exception as error:  # a failing job is recorded, then the next one still runs
            log.exception("Job %s failed", name)
            run.error = f"{type(error).__name__}: {str(error)[:500]}"
        run.finished_at = utcnow()
        await session.commit()
        await session.refresh(run)
        return run


async def run_due(*, force_cleanup: bool = False) -> list[JobRun]:
    runs = [
        await _record("reminders", send_reminders),
        await _record("trial_reminders", send_trial_reminders),
        await _record("feedback_emails", feedback_emails.send_feedback_emails),
        await _record("parent_summaries", feedback_emails.send_parent_summaries),
    ]
    async with SessionLocal() as session:
        last = await session.scalar(
            select(JobRun.started_at)
            .where(JobRun.name == "cleanup", JobRun.ok.is_(True))
            .order_by(JobRun.started_at.desc())
            .limit(1)
        )
    if force_cleanup or last is None or utcnow() - last >= CLEANUP_EVERY:
        runs.append(await _record("cleanup", clean_up))
    return runs


async def _main() -> list[JobRun]:
    try:
        return await run_due()
    finally:
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    runs = asyncio.run(_main())
    for run in runs:
        log.info("%s: %s %s", run.name, "ok" if run.ok else "FAILED", run.details or run.error)
    if not all(run.ok for run in runs):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
