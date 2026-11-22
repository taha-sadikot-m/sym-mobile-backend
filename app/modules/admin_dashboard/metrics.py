"""The founder's dashboard numbers (founder C13), all from the database; test users never count.

- Users: everyone in app.modules.admin_dashboard.people, by status, who can be invited now, who has 2+ SYM
  MUNs, and new active users per day (India time).
- Practice: debates played in the app (live and vs AI), feedback reports by source (mobile.reports), average
  improvement and practice minutes.
- Improvement: for each student and skill (app.modules.reports.skills), latest score minus first score when
  the skill has at least 2 scored tries; a student's improvement is the mean over those skills, and the
  dashboard's is the mean over students.
- Practice minutes: Chanakya and Academy recording time (each report's metrics.durationMs), MUN speaking
  time (mun_sessions.speech_seconds) and spoken debate turns (the website's debate_messages.audio_duration).
"""

import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import Float, Select, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.settings import AiCosts
from app.core.real_users import real_user
from app.models import (
    REPORT_SOURCES,
    AppSetting,
    FeedbackReport,
    ImportedStudent,
    InviteStatus,
    MunSession,
    Profile,
)
from app.models.base import utcnow
from app.models.usage import AiCall
from app.modules.admin_dashboard.people import debates_per_user, mobile_debate, people
from app.modules.reports.skills import skill_values
from app.plans.entitlements import INDIA
from app.students import invites
from app.web.debates import debate_messages, debate_sessions

STATUSES = [status.value for status in InviteStatus]
NEW_ACTIVE_DAYS = 30


def month_start(now: datetime | None = None) -> datetime:
    """The first moment of this month in India, as a UTC time."""
    local = (now or utcnow()).astimezone(INDIA)
    return datetime.combine(local.date().replace(day=1), time(), INDIA).astimezone(UTC)


def _india_day(column: Any) -> Any:
    return func.date(func.timezone("Asia/Kolkata", column))


# ---------- 1. Users ----------


class DayCount(BaseModel):
    day: date
    count: int


class UsersOut(BaseModel):
    total: int
    by_status: dict[str, int]
    invitable_now: int
    email_needed: int  # phone only: can't be invited until an email is added
    no_contact: int
    in_two_plus_muns: int
    new_active_per_day: list[DayCount]


def _invitable(p: Any, now: datetime) -> Any:
    return and_(
        p.c.import_id.is_not(None),
        p.c.status.in_([status.value for status in invites.INVITABLE]),
        p.c.user_id.is_(None),
    )


async def users_summary(session: AsyncSession) -> UsersOut:
    now = utcnow()
    p = people()
    open_row = _invitable(p, now)
    can_send = and_(
        open_row,
        p.c.email.is_not(None),
        p.c.invite_count < invites.MAX_INVITES,
        or_(p.c.last_invited_at.is_(None), p.c.last_invited_at <= now - invites.RESEND_AFTER),
    )
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(can_send),
                func.count().filter(open_row, p.c.email.is_(None), p.c.phone.is_not(None)),
                func.count().filter(open_row, p.c.email.is_(None), p.c.phone.is_(None)),
                func.count().filter(p.c.mun_count >= 2),
            )
        )
    ).one()
    statuses = {status: 0 for status in STATUSES}
    for status, count in await session.execute(select(p.c.status, func.count()).group_by(p.c.status)):
        statuses[status] = count
    since = now - timedelta(days=NEW_ACTIVE_DAYS)
    day = _india_day(p.c.active_since)
    per_day = await session.execute(
        select(day, func.count())
        .where(p.c.status == InviteStatus.ACTIVE, p.c.active_since >= since)
        .group_by(day)
        .order_by(day)
    )
    return UsersOut(
        total=row[0],
        by_status=statuses,
        invitable_now=row[1],
        email_needed=row[2],
        no_contact=row[3],
        in_two_plus_muns=row[4],
        new_active_per_day=[DayCount(day=when, count=count) for when, count in per_day],
    )


# ---------- 2. Practice ----------


class PracticeOut(BaseModel):
    debates_live: int
    debates_vs_ai: int
    reports_by_source: dict[str, int]
    reports_total: int
    average_improvement: float | None  # points out of 100
    students_improving: int  # students with at least 2 tries on some skill
    practice_minutes: int


async def improvements(session: AsyncSession, user_ids: list[int] | None = None) -> dict[int, float]:
    """Each student's improvement (see the module docstring); absent if no skill was tried twice."""
    stmt = (
        select(FeedbackReport.user_id, FeedbackReport.source, FeedbackReport.scores)
        .where(real_user(FeedbackReport.user_id))
        .order_by(FeedbackReport.user_id, FeedbackReport.created_at, FeedbackReport.id)
    )
    if user_ids is not None:
        if not user_ids:
            return {}
        stmt = stmt.where(FeedbackReport.user_id.in_(user_ids))
    points: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for user_id, source, scores in await session.execute(stmt):
        for skill, value in skill_values(source, scores or {}).items():
            points[user_id][skill].append(value)
    result: dict[int, float] = {}
    for user_id, skills in points.items():
        deltas = [values[-1] - values[0] for values in skills.values() if len(values) >= 2]
        if deltas:
            result[user_id] = round(sum(deltas) / len(deltas), 1)
    return result


async def practice_minutes(session: AsyncSession) -> int:
    duration = FeedbackReport.report["metrics"]["durationMs"]
    speech_ms = await session.scalar(
        select(func.coalesce(func.sum(cast(duration.astext, Float)), 0.0)).where(
            FeedbackReport.source.in_(["chanakya", "academy"]),
            func.jsonb_typeof(duration) == "number",
            real_user(FeedbackReport.user_id),
        )
    )
    mun_seconds = await session.scalar(
        select(func.coalesce(func.sum(MunSession.speech_seconds), 0)).where(real_user(MunSession.user_id))
    )
    debate_seconds = await session.scalar(
        select(func.coalesce(func.sum(debate_messages.c.audio_duration), 0)).where(
            mobile_debate(debate_messages),
            debate_messages.c.sender_id.is_not(None),
            real_user(debate_messages.c.sender_id),
        )
    )
    seconds = float(speech_ms or 0) / 1000 + float(mun_seconds or 0) + float(debate_seconds or 0)
    return round(seconds / 60)


async def practice_summary(session: AsyncSession) -> PracticeOut:
    debates = {
        bool(is_ai): count
        for is_ai, count in await session.execute(
            select(debate_sessions.c.is_ai_opponent, func.count())
            .where(mobile_debate(), real_user(debate_sessions.c.creator_id))
            .group_by(debate_sessions.c.is_ai_opponent)
        )
    }
    by_source = {source: 0 for source in REPORT_SOURCES}
    for source, count in await session.execute(
        select(FeedbackReport.source, func.count())
        .where(real_user(FeedbackReport.user_id))
        .group_by(FeedbackReport.source)
    ):
        by_source[source] = count
    gains = await improvements(session)
    return PracticeOut(
        debates_live=debates.get(False, 0),
        debates_vs_ai=debates.get(True, 0),
        reports_by_source=by_source,
        reports_total=sum(by_source.values()),
        average_improvement=round(sum(gains.values()) / len(gains), 1) if gains else None,
        students_improving=len(gains),
        practice_minutes=await practice_minutes(session),
    )


# ---------- 3. Where students come from ----------


class LabelCount(BaseModel):
    label: str
    count: int


class SourcesOut(BaseModel):
    by_school: list[LabelCount]
    by_mun: list[LabelCount]
    by_grade: list[LabelCount]
    by_committee: list[LabelCount]  # committees practised in Single Player MUN (students, not sessions)


NOT_GIVEN = "(not given)"


async def sources_summary(session: AsyncSession) -> SourcesOut:
    p = people()
    alive = p.c.status != InviteStatus.DECLINED

    async def grouped(column: Any) -> list[LabelCount]:
        """Counted case-insensitively ("Lotus School" and "lotus school" are one); shown as first spelled.

        "First" is byte order (the C collation), so the capitalised spelling wins on every database.
        """
        same = func.lower(func.trim(column))
        label = func.coalesce(func.nullif(func.min(func.trim(column).collate("C")), ""), NOT_GIVEN)
        rows = await session.execute(
            select(label, func.count()).where(alive).group_by(same).order_by(func.count().desc(), label)
        )
        return [LabelCount(label=name, count=count) for name, count in rows]

    events: Counter[str] = Counter()
    for (text_value,) in await session.execute(select(p.c.events).where(alive, p.c.events != "")):
        events.update(set(invites.events_list(text_value)))
    committees = await session.execute(
        select(MunSession.committee, func.count(func.distinct(MunSession.user_id)))
        .where(real_user(MunSession.user_id))
        .group_by(MunSession.committee)
        .order_by(func.count(func.distinct(MunSession.user_id)).desc(), MunSession.committee)
    )
    return SourcesOut(
        by_school=await grouped(p.c.school),
        by_mun=[
            LabelCount(label=name, count=count)
            for name, count in sorted(events.items(), key=lambda x: (-x[1], x[0]))
        ],
        by_grade=await grouped(p.c.grade),
        by_committee=[LabelCount(label=name, count=count) for name, count in committees],
    )


# ---------- 4. Leaderboard ----------

Board = Literal["mun", "debates", "improvement"]


class Leader(BaseModel):
    rank: int
    key: str
    name: str
    school: str
    value: float


class LeaderboardOut(BaseModel):
    board: Board
    school: str | None
    leaders: list[Leader]
    schools: list[str]


def _school_filter(p: Any, school: str | None) -> Any:
    return func.lower(func.trim(p.c.school)) == school.strip().lower() if school else True


async def leaderboard(
    session: AsyncSession, board: Board, school: str | None, limit: int = 10
) -> LeaderboardOut:
    p = people()
    base = select(p.c.key, p.c.full_name, p.c.school).where(
        p.c.status != InviteStatus.DECLINED, _school_filter(p, school)
    )
    rows: list[tuple[str, str, str, float]]
    if board == "mun":
        stmt = (
            base.add_columns(p.c.mun_count)
            .where(p.c.mun_count > 0)
            .order_by(p.c.mun_count.desc(), p.c.full_name)
        )
        rows = [tuple(row) for row in await session.execute(stmt.limit(limit))]
    elif board == "debates":
        d = debates_per_user()
        stmt = (
            base.add_columns(d.c.debates)
            .join(d, d.c.user_id == p.c.user_id)
            .order_by(d.c.debates.desc(), p.c.full_name)
        )
        rows = [tuple(row) for row in await session.execute(stmt.limit(limit))]
    else:
        gains = await improvements(session)
        found = await session.execute(base.add_columns(p.c.user_id).where(p.c.user_id.in_(list(gains))))
        ranked = sorted(
            ((key, name, place, gains[uid]) for key, name, place, uid in found),
            key=lambda item: (-item[3], item[1]),
        )
        rows = ranked[:limit]
    same = func.lower(func.trim(p.c.school))
    schools = [
        name
        for (name,) in await session.execute(
            select(func.min(func.trim(p.c.school).collate("C")))
            .where(p.c.status != InviteStatus.DECLINED, func.trim(p.c.school) != "")
            .group_by(same)
            .order_by(func.min(func.trim(p.c.school).collate("C")))
        )
    ]
    return LeaderboardOut(
        board=board,
        school=school or None,
        leaders=[
            Leader(rank=index, key=key, name=name, school=place, value=float(value))
            for index, (key, name, place, value) in enumerate(rows, start=1)
        ],
        schools=schools,
    )


# ---------- 5. Students ----------


class StudentRow(BaseModel):
    key: str
    student_id: str | None
    user_id: int | None
    name: str
    school: str
    grade: str
    mun_count: int
    events: list[str]
    debates: int
    feedback: int
    improvement: float | None
    status: str
    has_email: bool
    has_phone: bool
    invite_count: int
    last_invited_at: datetime | None
    # Why an invite can't go out now ("Email needed", "No contact yet", …), or None if it can.
    invite_blocker: str | None
    under_18: bool


def reports_per_user() -> Any:
    return (
        select(FeedbackReport.user_id, func.count().label("feedback"))
        .group_by(FeedbackReport.user_id)
        .subquery()
    )


def students_query(
    *,
    q: str | None = None,
    school: str | None = None,
    mun: str | None = None,
    status: str | None = None,
    min_muns: int | None = None,
    key: str | None = None,
) -> Select[Any]:
    p = people()
    d = debates_per_user()
    r = reports_per_user()
    stmt = (
        select(
            p.c.key,
            p.c.import_id,
            p.c.student_id,
            p.c.user_id,
            p.c.full_name,
            p.c.school,
            p.c.grade,
            p.c.mun_count,
            p.c.events,
            func.coalesce(d.c.debates, 0).label("debates"),
            func.coalesce(r.c.feedback, 0).label("feedback"),
            p.c.status,
            p.c.email,
            p.c.phone,
            p.c.invite_count,
            p.c.last_invited_at,
            p.c.active_since,
        )
        .outerjoin(d, d.c.user_id == p.c.user_id)
        .outerjoin(r, r.c.user_id == p.c.user_id)
    )
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                p.c.full_name.ilike(like),
                p.c.email.ilike(like),
                p.c.student_id.ilike(like),
                p.c.phone.ilike(like),
            )
        )
    if school:
        stmt = stmt.where(_school_filter(p, school))
    if mun:
        stmt = stmt.where(p.c.events.ilike(f"%{mun.strip()}%"))
    if status:
        stmt = stmt.where(p.c.status == status)
    if min_muns:
        stmt = stmt.where(p.c.mun_count >= min_muns)
    if key:
        stmt = stmt.where(p.c.key == key)
    return stmt.order_by(p.c.full_name, p.c.key)


async def student_rows(session: AsyncSession, stmt: Select[Any]) -> list[StudentRow]:
    rows = list(await session.execute(stmt))
    user_ids = [row.user_id for row in rows if row.user_id is not None]
    gains = await improvements(session, user_ids)
    import_ids = [row.import_id for row in rows if row.import_id is not None]
    imported: dict[uuid.UUID, ImportedStudent] = {}
    if import_ids:
        found_students = await session.scalars(
            select(ImportedStudent).where(ImportedStudent.id.in_(import_ids))
        )
        imported = {student.id: student for student in found_students}
    birth_years: dict[int, int | None] = {}
    if user_ids:
        found = await session.execute(
            select(Profile.user_id, Profile.birth_year).where(Profile.user_id.in_(user_ids))
        )
        birth_years = {user_id: year for user_id, year in found}
    now = utcnow()
    out: list[StudentRow] = []
    for row in rows:
        student = imported.get(row.import_id) if row.import_id else None
        reason = invites.blocker(student, now) if student is not None else "joined"
        out.append(
            StudentRow(
                key=row.key,
                student_id=row.student_id,
                user_id=row.user_id,
                name=row.full_name,
                school=row.school,
                grade=row.grade,
                mun_count=row.mun_count,
                events=invites.events_list(row.events),
                debates=row.debates,
                feedback=row.feedback,
                improvement=gains.get(row.user_id) if row.user_id else None,
                status=row.status,
                has_email=bool(row.email),
                has_phone=bool(row.phone),
                invite_count=row.invite_count,
                last_invited_at=row.last_invited_at,
                invite_blocker=invites.BLOCKER_LABELS[reason] if reason else None,
                under_18=invites.is_minor(row.grade, birth_years.get(row.user_id) if row.user_id else None),
            )
        )
    return out


class ReportItem(BaseModel):
    id: uuid.UUID
    source: str
    title: str
    overall: float | None
    created_at: datetime


class StudentDetail(BaseModel):
    student: StudentRow
    email: str | None
    phone: str | None
    joined_at: datetime | None
    last_seen_at: datetime | None
    reports: list[ReportItem]


async def student_detail(session: AsyncSession, key: str) -> StudentDetail | None:
    """Read-only: the row's numbers, contact details and report history (newest first)."""
    found = (await session.execute(students_query(key=key))).first()
    if found is None:
        return None
    (row,) = await student_rows(session, students_query(key=key))
    reports: list[ReportItem] = []
    last_seen = None
    if found.user_id is not None:
        last_seen = await session.scalar(select(Profile.last_seen_at).where(Profile.user_id == found.user_id))
        history = await session.execute(
            select(
                FeedbackReport.id,
                FeedbackReport.source,
                FeedbackReport.reason_or_motion,
                FeedbackReport.scores,
                FeedbackReport.created_at,
            )
            .where(FeedbackReport.user_id == found.user_id)
            .order_by(FeedbackReport.created_at.desc())
            .limit(100)
        )
        for item in history:
            overall = (item.scores or {}).get("overall")
            reports.append(
                ReportItem(
                    id=item.id,
                    source=item.source,
                    title=item.reason_or_motion,
                    overall=float(overall) if isinstance(overall, int | float) else None,
                    created_at=item.created_at,
                )
            )
    return StudentDetail(
        student=row,
        email=found.email,
        phone=found.phone,
        joined_at=found.active_since,
        last_seen_at=last_seen,
        reports=reports,
    )


# ---------- 6. AI cost ----------


class AiCostOut(BaseModel):
    month_start: datetime
    cost_this_month_usd: float
    active_users_this_month: int
    cost_per_active_user_usd: float | None


async def ai_cost(session: AsyncSession) -> AiCostOut:
    start = month_start()
    stored = await session.get(AppSetting, "ai_costs")
    rates = AiCosts.model_validate(stored.value if stored else {})
    tokens_in, tokens_out, seconds = (
        await session.execute(
            select(
                func.coalesce(func.sum(AiCall.input_tokens), 0),
                func.coalesce(func.sum(AiCall.output_tokens), 0),
                func.coalesce(func.sum(AiCall.audio_seconds), 0.0),
            ).where(AiCall.created_at >= start, real_user(AiCall.user_id))
        )
    ).one()
    cost = round(
        tokens_in / 1e6 * rates.gemini_input_per_million
        + tokens_out / 1e6 * rates.gemini_output_per_million
        + seconds / 60 * rates.deepgram_per_minute,
        2,
    )
    active = (
        await session.scalar(
            select(func.count()).where(Profile.last_seen_at >= start, real_user(Profile.user_id))
        )
        or 0
    )
    return AiCostOut(
        month_start=start,
        cost_this_month_usd=cost,
        active_users_this_month=active,
        cost_per_active_user_usd=round(cost / active, 3) if active else None,
    )
