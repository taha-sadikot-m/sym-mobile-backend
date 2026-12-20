"""Feedback by email (v3.2 part 6), run by the scheduled job every few minutes (app.jobs).

- `send_feedback_emails`: each scored session's report (Chanakya, Academy, a debate, MUN), a few minutes
  after it is saved, to students whose email is verified and who haven't switched "Email me my feedback
  reports" off.
- `send_parent_summaries`: from Monday 08:00 India time, last week's summary to the parent of each under-18
  whose parent asked for it.

Every report and every weekly summary gets one row in mobile.sent_emails (sent, skipped and why, or failed),
taken before sending, so two runs at once never send the same email twice. Sending goes through
app.core.email (Resend when configured; locally and in tests it's only logged and kept in `email.outbox`).
Both can be switched off in the admin console (Settings → Feedback emails).
"""

import logging
from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import Select, String, and_, cast, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.settings import EmailSettings
from app.core import email
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import AppSetting, FeedbackReport, Profile, SentEmail, UsageUnlock
from app.models.accounts import AppStatus
from app.models.base import utcnow
from app.modules.me.safety import needs_consent
from app.notify import feedback, links
from app.plans import entitlements
from app.web.users import users

log = logging.getLogger("sym.emails")

FEEDBACK = "feedback_report"
SUMMARY = "parent_summary"
# Reports older than this when the job first sees them (a phone's offline queue) get no email.
WINDOW = timedelta(hours=48)
# Wait a little after a session, so a debater who opens the full judge report straight away gets it emailed.
SETTLE = timedelta(minutes=2)
BATCH = 200
SUMMARY_FROM = time(8, 0)  # Monday, India time


async def load_settings(session: AsyncSession) -> EmailSettings:
    row = await session.get(AppSetting, "emails")
    return EmailSettings.model_validate(row.value if row else {})


def sender() -> str | None:
    return get_settings().feedback_from_email or None


async def _send(message: email.Email) -> bool:
    """Handed over to Resend (or, on a developer's machine without Resend, to the log). Never raises."""
    return (await email.send_many([message]))[0]


async def _claim(session: AsyncSession, user_id: int, kind: str, ref: str) -> bool:
    """Take the row for this email (status `sending`); False if another run already has it."""
    taken = await session.scalar(
        pg_insert(SentEmail)
        .values(user_id=user_id, kind=kind, ref=ref, status="sending")
        .on_conflict_do_nothing()
        .returning(SentEmail.id)
    )
    await session.commit()
    return taken is not None


async def _finish(
    session: AsyncSession, user_id: int, kind: str, ref: str, status: str, detail: str | None
) -> None:
    await session.execute(
        update(SentEmail)
        .where(SentEmail.user_id == user_id, SentEmail.kind == kind, SentEmail.ref == ref)
        .values(status=status, detail=detail)
    )
    await session.commit()


def _india_midnight(now: datetime) -> datetime:
    day = entitlements.india_day(now)
    return datetime.combine(day, time(), tzinfo=entitlements.INDIA)


async def _sent_today(session: AsyncSession, user_id: int, now: datetime) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(SentEmail)
            .where(
                SentEmail.user_id == user_id,
                SentEmail.kind == FEEDBACK,
                SentEmail.status == "sent",
                SentEmail.created_at >= _india_midnight(now),
            )
        )
        or 0
    )


async def _previous_score(session: AsyncSession, row: FeedbackReport) -> int | None:
    """The overall score of the student's report before this one, in the same kind of practice."""
    earlier = await session.scalars(
        select(FeedbackReport.scores)
        .where(
            FeedbackReport.user_id == row.user_id,
            FeedbackReport.source.in_(feedback.GROUPS[row.source]),
            FeedbackReport.created_at < row.created_at,
            FeedbackReport.id != row.id,
        )
        .order_by(FeedbackReport.created_at.desc())
        .limit(20)
    )
    for scores in earlier:
        value = (scores or {}).get("overall")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return round(value)
    return None


async def _full_report_open(session: AsyncSession, row: FeedbackReport) -> bool:
    """A debate's full judge report: included in a plan, or opened (counted) for this debate."""
    plans = {item.plan for item in await entitlements.live_entitlements(session, row.user_id)}
    if plans & entitlements.PRO_PLANS:
        return True
    if not row.ref_id:
        return False
    opened = await session.scalar(
        select(UsageUnlock.id).where(
            UsageUnlock.user_id == row.user_id,
            UsageUnlock.feature == "debate_pro_feedback",
            UsageUnlock.ref == row.ref_id,
        )
    )
    return opened is not None


def _due_reports(now: datetime) -> Select[Any]:
    handled = exists().where(
        SentEmail.user_id == FeedbackReport.user_id,
        SentEmail.kind == FEEDBACK,
        SentEmail.ref == cast(FeedbackReport.id, String),
    )
    return (
        select(
            FeedbackReport,
            users.c.email,
            users.c.full_name,
            users.c.is_email_verified,
            users.c.is_active,
            Profile.email_reports,
            Profile.app_status,
        )
        .join(users, users.c.id == FeedbackReport.user_id)
        .join(Profile, Profile.user_id == FeedbackReport.user_id)
        .where(
            FeedbackReport.source.in_(feedback.SCORED_SOURCES),
            FeedbackReport.created_at > now - WINDOW,
            FeedbackReport.created_at <= now - SETTLE,
            ~handled,
        )
        .order_by(FeedbackReport.created_at)
        .limit(BATCH)
    )


async def send_feedback_emails() -> dict[str, Any]:
    """Email each new scored report to its student (or record why not)."""
    now = utcnow()
    counts = {"sent": 0, "skipped": 0, "failed": 0}
    async with SessionLocal() as session:
        settings = await load_settings(session)
        if not settings.feedback_emails:
            return {"switched_off": True}
        judge_reports = (await entitlements.load_settings(session)).free_daily_judge_reports
        due = list(await session.execute(_due_reports(now)))
        for row, address, name, verified, active, wanted, app_status in due:
            ref = str(row.id)
            if not await _claim(session, row.user_id, FEEDBACK, ref):
                continue
            why: str | None = None
            if not verified or not active or app_status != AppStatus.ACTIVE:
                why = "unverified" if not verified else "inactive"
            elif not wanted:
                why = "opted_out"
            elif await _sent_today(session, row.user_id, now) >= settings.feedback_emails_per_day:
                why = "daily_cap"
            item = None
            if why is None:
                full = row.source not in ("debate", "debate_ai") or await _full_report_open(session, row)
                item = feedback.digest(
                    source=row.source,
                    topic=row.reason_or_motion,
                    scores=row.scores,
                    report=row.report,
                    model_speech=row.model_speech,
                    ref_id=row.ref_id,
                    full_report=full,
                    judge_reports_per_day=judge_reports,
                )
                if item is None:
                    why = "no_score"
            if why is not None or item is None:
                await _finish(session, row.user_id, FEEDBACK, ref, "skipped", why)
                counts["skipped"] += 1
                continue
            message = feedback.feedback_email(
                to=address,
                name=name,
                item=item,
                previous=await _previous_score(session, row),
                practise_url=links.open_url(item.practise_path, item.practise_params),
                report_url=links.open_url(links.report_path(row.client_id), {"serverId": ref}),
                unsubscribe_url=links.unsubscribe_url(row.user_id, "feedback"),
                sender=sender(),
            )
            ok = await _send(message)
            await _finish(session, row.user_id, FEEDBACK, ref, "sent" if ok else "failed", None)
            counts["sent" if ok else "failed"] += 1
    return counts


def summary_week(now: datetime) -> tuple[datetime, datetime] | None:
    """The week a summary is due for (Monday 00:00 to Monday 00:00, India time), or None before Monday
    08:00."""
    local = now.astimezone(entitlements.INDIA)
    monday = entitlements.week_start(local.date())
    if local.weekday() == 0 and local.time() < SUMMARY_FROM:
        return None
    end = datetime.combine(monday, time(), tzinfo=entitlements.INDIA)
    return end - timedelta(days=7), end


async def send_parent_summaries() -> dict[str, Any]:
    """Last week's summary to each parent who asked for one (under-18s only; nothing for a week without
    practice)."""
    now = utcnow()
    week = summary_week(now)
    if week is None:
        return {"waiting": "Monday 08:00"}
    start, end = week
    ref = start.astimezone(entitlements.INDIA).date().isoformat()
    counts = {"sent": 0, "skipped": 0, "failed": 0}
    async with SessionLocal() as session:
        if not (await load_settings(session)).parent_summaries:
            return {"switched_off": True}
        handled = exists().where(
            SentEmail.user_id == Profile.user_id, SentEmail.kind == SUMMARY, SentEmail.ref == ref
        )
        due = list(
            await session.execute(
                select(Profile, users.c.full_name, users.c.is_active)
                .join(users, users.c.id == Profile.user_id)
                .where(
                    Profile.parent_summary.is_(True),
                    Profile.parent_email.is_not(None),
                    Profile.app_status == AppStatus.ACTIVE,
                    ~handled,
                )
                .limit(BATCH)
            )
        )
        for profile, name, active in due:
            if not await _claim(session, profile.user_id, SUMMARY, ref):
                continue
            rows = [
                (source, topic, scores)
                for source, topic, scores in await session.execute(
                    select(
                        FeedbackReport.source, FeedbackReport.reason_or_motion, FeedbackReport.scores
                    ).where(
                        and_(
                            FeedbackReport.user_id == profile.user_id,
                            FeedbackReport.created_at >= start,
                            FeedbackReport.created_at < end,
                        )
                    )
                )
            ]
            summary = feedback.summarise_week(rows)
            why = (
                "inactive"
                if not active
                else "over_18"
                if not needs_consent(profile)
                else "no_sessions"
                if not summary.sessions
                else None
            )
            if why is not None or not profile.parent_email:
                await _finish(session, profile.user_id, SUMMARY, ref, "skipped", why)
                counts["skipped"] += 1
                continue
            ok = await _send(
                feedback.parent_summary_email(
                    to=profile.parent_email,
                    student=name,
                    week_of=start.astimezone(entitlements.INDIA).date(),
                    summary=summary,
                    unsubscribe_url=links.unsubscribe_url(profile.user_id, "parent_summary"),
                    sender=sender(),
                )
            )
            await _finish(session, profile.user_id, SUMMARY, ref, "sent" if ok else "failed", None)
            counts["sent" if ok else "failed"] += 1
    return counts
