"""My Growth (spec 7): the skill profile and milestones, My Plan, and the monthly report card.

Everything is worked out from the student's saved reports (`mobile.reports`), so scores are current after
every attempt. The plan is rebuilt each Monday when it is first opened: last week's target is checked
against the reports, and Chanakya says what changed.
"""

import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select, update

from app.ai.comfort import ComfortLanguage, normalise
from app.core import ratelimit
from app.models import FeedbackReport, GrowthPlan, PlanTask, Profile, ReportCard
from app.models.base import utcnow
from app.modules.auth.deps import CurrentStudent, Session
from app.modules.growth import ai, planner
from app.modules.growth import profile as growth
from app.modules.growth.profile import GROWTH_SKILLS, SKILL_NAMES, GrowthSkill, Row
from app.plans import entitlements
from app.plans.products import PRODUCTS
from app.web import users

router = APIRouter(prefix="/v1/growth", tags=["my growth"])

REPORTS_READ = 500
NOTE_REFRESH = timedelta(days=3)

# Which saved report completes which kind of task (tasks without one are ticked by the student).
TASK_SOURCES: dict[str, tuple[str, ...]] = {
    "chanakya_practice": ("chanakya",),
    "academy": ("academy",),
    "mun": ("mun",),
    "debate_ai": ("debate_ai", "debate"),
    "translate": ("translate",),
}


async def _rows(session: Session, user_id: int) -> list[Row]:
    """The student's latest reports, oldest first."""
    result = await session.execute(
        select(
            FeedbackReport.id,
            FeedbackReport.source,
            FeedbackReport.reason_or_motion,
            FeedbackReport.scores,
            FeedbackReport.report,
            FeedbackReport.created_at,
        )
        .where(FeedbackReport.user_id == user_id)
        .order_by(FeedbackReport.created_at.desc(), FeedbackReport.id.desc())
        .limit(REPORTS_READ)
    )
    rows = [
        Row(
            id=str(item.id),
            source=item.source,
            topic=item.reason_or_motion,
            scores=item.scores or {},
            report=item.report or {},
            created_at=item.created_at,
        )
        for item in result
    ]
    rows.reverse()
    return rows


async def _language(session: Session, user_id: int) -> ComfortLanguage:
    profile = await session.get(Profile, user_id)
    return normalise(profile.comfort_language if profile else None)


# ---------- Overview ----------


class Line(BaseModel):
    en: str
    comfort: str | None = None


class SkillScore(BaseModel):
    skill: GrowthSkill
    label: str
    score: int | None = Field(description="0–100, the average of the latest 10 points; null before any")
    attempts: int


class Highlight(BaseModel):
    skill: GrowthSkill
    label: str
    line: Line


class MilestoneOut(BaseModel):
    id: str
    label: str
    at: datetime
    report_id: str | None


class OverviewOut(BaseModel):
    skills: list[SkillScore]
    level: growth.Level
    streak: int
    practice_days_28: int
    minutes_this_week: int = Field(description="Minutes of recorded speaking since Monday")
    strongest: Highlight | None
    weakest: Highlight | None
    milestones: list[MilestoneOut]
    habits: dict[str, float]


def _highlight(
    kind: Literal["strongest", "weakest"], skill: GrowthSkill | None, language: str
) -> Highlight | None:
    if skill is None:
        return None
    line = growth.sentence(kind, skill, language)
    return Highlight(skill=skill, label=SKILL_NAMES["en"][skill], line=Line(**line))


@router.get("/overview")
async def overview(student: CurrentStudent, session: Session) -> OverviewOut:
    """The skill profile (spec 7a): seven skills for the radar, strongest and weakest with a line in the
    comfort language, level, streak, speaking minutes this week, and milestones."""
    await ratelimit.hit(f"growth:user:{student.id}", limit=120, per_seconds=60)
    rows = await _rows(session, student.id)
    language = await _language(session, student.id)
    built = growth.build(rows, entitlements.today())
    return OverviewOut(
        skills=[
            SkillScore(
                skill=skill,
                label=SKILL_NAMES["en"][skill],
                score=built.scores[skill],
                attempts=built.attempts[skill],
            )
            for skill in GROWTH_SKILLS
        ],
        level=built.level,
        streak=built.streak,
        practice_days_28=built.practice_days_28,
        minutes_this_week=built.minutes_this_week,
        strongest=_highlight("strongest", built.strongest, language),
        weakest=_highlight("weakest", built.weakest, language),
        milestones=[MilestoneOut(**vars(item)) for item in growth.milestones(rows)],
        habits=built.habits,
    )


# ---------- My Plan ----------


class EventIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    date: date
    topic: str = Field("", max_length=200)


class PlanIn(BaseModel):
    """The student's answers (from setup and Chanakya): goals, an upcoming event, and time a day."""

    goals: list[str] = Field(default_factory=list, max_length=8)
    event: EventIn | None = None
    minutes_per_day: Literal[10, 20, 30] = 10

    @field_validator("goals")
    @classmethod
    def _goals(cls, value: list[str]) -> list[str]:
        return [goal for goal in dict.fromkeys(value) if goal in planner.GOAL_SKILLS]


class TaskOut(BaseModel):
    id: uuid.UUID
    day: date
    type: str
    title: str
    deep_link: str
    minutes: int
    skill: GrowthSkill
    done: bool
    carried: bool = False


class WeekOut(BaseModel):
    index: int
    start: date
    focus: GrowthSkill
    focus_label: str
    target: dict[str, Any]
    result: dict[str, Any] | None = Field(
        None, description="For weeks under way: what the reports show so far"
    )


class PlanEventOut(BaseModel):
    name: str
    date: date
    kind: planner.EventKind
    topic: str
    days_to_event: int


class PlanOut(BaseModel):
    id: uuid.UUID
    week_start: date
    mode: planner.Mode
    event: PlanEventOut | None
    weeks: list[WeekOut]
    message: Line
    last_week: dict[str, Any] | None
    minutes_per_day: int
    goals: list[str]
    tasks: list[TaskOut]


class MaybePlanOut(BaseModel):
    plan: PlanOut | None


def _week_rows(rows: list[Row], start: date) -> list[Row]:
    end = start + timedelta(days=7)
    return [row for row in rows if start <= row.day < end]


async def _tasks(session: Session, plan_id: uuid.UUID) -> list[PlanTask]:
    return list(
        await session.scalars(
            select(PlanTask).where(PlanTask.plan_id == plan_id).order_by(PlanTask.day, PlanTask.position)
        )
    )


def _tick_from_reports(tasks: list[PlanTask], rows: list[Row], today: date) -> bool:
    """Mark tasks done when a report of the right kind was saved that day (one report, one task)."""
    by_day: dict[tuple[date, str], int] = {}
    for row in rows:
        by_day[(row.day, row.source)] = by_day.get((row.day, row.source), 0) + 1
    changed = False
    for task in tasks:
        if task.done_at is not None or task.day > today:
            continue
        for source in TASK_SOURCES.get(str(task.task.get("type")), ()):
            if by_day.get((task.day, source), 0) > 0:
                by_day[(task.day, source)] -= 1
                task.done_at = utcnow()
                changed = True
                break
    return changed


def _plan_out(plan: GrowthPlan, tasks: list[PlanTask], rows: list[Row], today: date) -> PlanOut:
    body = plan.plan
    event = body.get("event")
    weeks: list[WeekOut] = []
    for week in body.get("weeks", []):
        start = date.fromisoformat(week["start"])
        result = None
        if start <= today:
            actual = planner.measure(week["target"], _week_rows(rows, start))
            result = {"actual": actual, "met": planner.is_met(week["target"], actual)}
        weeks.append(WeekOut(**week, result=result))
    inputs = planner.Inputs.from_json(plan.inputs)
    return PlanOut(
        id=plan.id,
        week_start=plan.week_start,
        mode=body.get("mode", "regular"),
        event=PlanEventOut(**event, days_to_event=(date.fromisoformat(event["date"]) - today).days)
        if event
        else None,
        weeks=weeks,
        message=Line(en=plan.message, comfort=plan.message_comfort),
        last_week=body.get("last_week"),
        minutes_per_day=inputs.minutes_per_day,
        goals=list(inputs.goals),
        tasks=[
            TaskOut(
                id=task.id,
                day=task.day,
                type=str(task.task.get("type")),
                title=str(task.task.get("title")),
                deep_link=str(task.task.get("deep_link")),
                minutes=int(task.task.get("minutes") or 10),
                skill=task.task.get("skill", "consistency"),
                done=task.done_at is not None,
                carried=bool(task.task.get("carried")),
            )
            for task in tasks
        ],
    )


async def _save(
    session: Session,
    student_id: int,
    inputs: planner.Inputs,
    built: planner.Built,
    week_start: date,
    existing: GrowthPlan | None = None,
) -> GrowthPlan:
    plan = existing or GrowthPlan(user_id=student_id, week_start=week_start)
    plan.inputs = inputs.to_json()
    plan.plan = built.plan
    plan.message = built.message
    plan.message_comfort = await ai.plan_note(built.message, inputs.language, user_id=student_id)
    plan.status = "active"
    plan.created_at = utcnow()
    if existing is None:
        session.add(plan)
    await session.flush()
    await session.execute(delete(PlanTask).where(PlanTask.plan_id == plan.id))
    positions: dict[date, int] = {}
    for day, task in built.tasks:
        positions[day] = positions.get(day, -1) + 1
        session.add(PlanTask(plan_id=plan.id, day=day, position=positions[day], task=task))
    await session.flush()
    return plan


def _last_week(
    previous: GrowthPlan, tasks: list[PlanTask], rows: list[Row], this_monday: date
) -> planner.LastWeek:
    """Last week's target (from the old plan) against the reports, and the tasks left undone."""
    last_monday = this_monday - timedelta(days=7)
    weeks = previous.plan.get("weeks", [])
    week = next(
        (item for item in weeks if item["start"] == last_monday.isoformat()), weeks[0] if weeks else None
    )
    target = week["target"] if week else planner.target_for("consistency", 5)
    actual = planner.measure(target, _week_rows(rows, last_monday))
    before = planner.measure(target, _week_rows(rows, last_monday - timedelta(days=7)))
    undone = [
        {key: value for key, value in task.task.items() if key != "carried"}
        for task in tasks
        if task.done_at is None and last_monday <= task.day < this_monday
    ]
    return planner.LastWeek(
        target=target, actual=actual, before=before, met=planner.is_met(target, actual), undone=undone
    )


@router.get("/plan")
async def get_plan(student: CurrentStudent, session: Session) -> MaybePlanOut:
    """This week's plan; on the first open after Monday it is rebuilt from last week's results."""
    await ratelimit.hit(f"growth:user:{student.id}", limit=120, per_seconds=60)
    today = entitlements.today()
    monday = planner.monday_of(today)
    plan = await session.scalar(
        select(GrowthPlan)
        .where(GrowthPlan.user_id == student.id, GrowthPlan.status == "active")
        .order_by(GrowthPlan.week_start.desc())
        .limit(1)
        .with_for_update()
    )
    if plan is None:
        return MaybePlanOut(plan=None)
    rows = await _rows(session, student.id)
    tasks = await _tasks(session, plan.id)
    _tick_from_reports(tasks, rows, today)
    if plan.week_start < monday:
        inputs = planner.Inputs.from_json(plan.inputs)
        inputs = planner.Inputs(
            inputs.goals, inputs.event, inputs.minutes_per_day, await _language(session, student.id)
        )
        last = _last_week(plan, tasks, rows, monday)
        built = planner.build_plan(
            inputs,
            growth.build(rows, today),
            today,
            targets_state=plan.plan.get("targets_state"),
            last_week=last,
        )
        plan.status = "replaced"
        await session.flush()
        plan = await _save(session, student.id, inputs, built, monday)
        tasks = await _tasks(session, plan.id)
    await session.commit()
    return MaybePlanOut(plan=_plan_out(plan, tasks, rows, today))


@router.post("/plan")
async def make_plan(body: PlanIn, student: CurrentStudent, session: Session) -> PlanOut:
    """Make (or remake, after new answers) this week's plan. Targets already earned are kept."""
    await ratelimit.hit(f"growth-plan:user:{student.id}", limit=20, per_seconds=60 * 60)
    today = entitlements.today()
    monday = planner.monday_of(today)
    inputs = planner.Inputs(
        goals=tuple(body.goals),
        event=planner.Event(name=body.event.name.strip(), day=body.event.date, topic=body.event.topic.strip())
        if body.event and body.event.date >= today
        else None,
        minutes_per_day=body.minutes_per_day,
        language=await _language(session, student.id),
    )
    rows = await _rows(session, student.id)
    current = await session.scalar(
        select(GrowthPlan)
        .where(GrowthPlan.user_id == student.id, GrowthPlan.week_start == monday)
        .with_for_update()
    )
    earlier = await session.scalar(
        select(GrowthPlan)
        .where(GrowthPlan.user_id == student.id, GrowthPlan.week_start < monday)
        .order_by(GrowthPlan.week_start.desc())
        .limit(1)
    )
    source = current or earlier
    state = source.plan.get("targets_state") if source is not None else None
    done_before: set[tuple[date, str]] = set()
    if current is not None:
        done_before = {
            (task.day, str(task.task.get("title")))
            for task in await _tasks(session, current.id)
            if task.done_at
        }
    built = planner.build_plan(inputs, growth.build(rows, today), today, targets_state=state)
    if current is not None and current.plan.get("last_week"):
        built.plan["last_week"] = current.plan["last_week"]
    await session.execute(
        update(GrowthPlan)
        .where(
            GrowthPlan.user_id == student.id, GrowthPlan.status == "active", GrowthPlan.week_start < monday
        )
        .values(status="replaced")
    )
    plan = await _save(session, student.id, inputs, built, monday, existing=current)
    tasks = await _tasks(session, plan.id)
    for task in tasks:
        if (task.day, str(task.task.get("title"))) in done_before:
            task.done_at = utcnow()
    _tick_from_reports(tasks, rows, today)
    await session.commit()
    return _plan_out(plan, tasks, rows, today)


class DoneIn(BaseModel):
    done: bool = True


@router.post("/plan/tasks/{task_id}")
async def mark_task(task_id: uuid.UUID, body: DoneIn, student: CurrentStudent, session: Session) -> TaskOut:
    """Tick (or untick) a task in the student's own plan."""
    await ratelimit.hit(f"growth:user:{student.id}", limit=120, per_seconds=60)
    found = (
        await session.execute(
            select(PlanTask, GrowthPlan.user_id)
            .join(GrowthPlan, GrowthPlan.id == PlanTask.plan_id)
            .where(PlanTask.id == task_id)
        )
    ).first()
    if found is None or found[1] != student.id:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail={"message": "That task isn’t in your plan.", "code": "not_found"},
        )
    task: PlanTask = found[0]
    task.done_at = utcnow() if body.done else None
    await session.commit()
    return TaskOut(
        id=task.id,
        day=task.day,
        type=str(task.task.get("type")),
        title=str(task.task.get("title")),
        deep_link=str(task.task.get("deep_link")),
        minutes=int(task.task.get("minutes") or 10),
        skill=task.task.get("skill", "consistency"),
        done=task.done_at is not None,
        carried=bool(task.task.get("carried")),
    )


# ---------- Report card ----------


class SkillChange(BaseModel):
    skill: GrowthSkill
    label: str
    start: int | None
    end: int | None


class Moment(BaseModel):
    label: str
    detail: str
    report_id: str | None = None


class PlanLine(BaseModel):
    name: str
    status: str
    renews_at: datetime | None


class ReportCardOut(BaseModel):
    month: str
    month_label: str
    student: str
    school: str
    language: ComfortLanguage
    level: growth.Level
    skills: list[SkillChange]
    reports: int
    practice_days: int
    minutes: int
    streak_best: int
    best_moments: list[Moment]
    milestones: list[MilestoneOut]
    coach_note: Line
    coach_note_by: Literal["ai", "template"]
    next_focus: Highlight | None
    next_target: str | None
    plan: PlanLine | None


MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _month_bounds(value: str | None, today: date) -> tuple[date, date]:
    if value is None:
        start = today.replace(day=1)
    elif MONTH.match(value):
        start = date(int(value[:4]), int(value[5:]), 1)
    else:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "Use a month like 2026-11.", "code": "bad_month"},
        )
    end = (start + timedelta(days=32)).replace(day=1)
    if start > today:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "That month hasn’t started.", "code": "bad_month"},
        )
    return start, end


def _or_dash(value: int | None) -> str:
    return "–" if value is None else str(value)


def _best_run(days: set[date]) -> int:
    best = run = 0
    previous: date | None = None
    for day in sorted(days):
        run = run + 1 if previous and day == previous + timedelta(days=1) else 1
        best = max(best, run)
        previous = day
    return best


def _template_note(name: str, skills: list[SkillChange], practice_days: int, focus: str | None) -> str:
    first = name.split(" ")[0] if name else "You"
    improved = [
        item for item in skills if item.start is not None and item.end is not None and item.end > item.start
    ]
    best = max(improved, key=lambda item: (item.end or 0) - (item.start or 0), default=None)
    parts = [f"{first} practised on {practice_days} day{'s' if practice_days != 1 else ''} this month."]
    if best:
        parts.append(
            f"The biggest step forward was {best.label.lower()}, up from {best.start} to {best.end}."
        )
    strongest = max(
        (item for item in skills if item.end is not None), key=lambda item: item.end or 0, default=None
    )
    if strongest:
        parts.append(f"{strongest.label} is the strongest skill right now.")
    if focus:
        parts.append(f"Next month, the focus is {focus.lower()}.")
    return " ".join(parts)


@router.get("/report-card")
async def report_card(
    student: CurrentStudent,
    session: Session,
    month: str | None = Query(None, description="yyyy-mm; this month when left out"),
) -> ReportCardOut:
    """The monthly report card (spec 7b-5) as data: the phone turns it into a PDF to share. The coach's
    note is written once (English and the comfort language) and kept."""
    await ratelimit.hit(f"growth-card:user:{student.id}", limit=30, per_seconds=60 * 60)
    today = entitlements.today()
    start, end = _month_bounds(month, today)
    last_day = min(today, end - timedelta(days=1))
    language = await _language(session, student.id)
    profile_row = await session.get(Profile, student.id)
    account = await users.by_id(session, student.id)
    rows = await _rows(session, student.id)
    before = [row for row in rows if row.day < start]
    upto = [row for row in rows if row.day < end]
    month_rows = [row for row in upto if row.day >= start]
    first = growth.build(before, start - timedelta(days=1))
    last = growth.build(upto, last_day)
    skills = [
        SkillChange(
            skill=skill, label=SKILL_NAMES["en"][skill], start=first.scores[skill], end=last.scores[skill]
        )
        for skill in GROWTH_SKILLS
    ]
    days = growth.practice_days(month_rows)
    moments: list[Moment] = []
    scored = [row for row in month_rows if isinstance(row.scores.get("overall"), int | float)]
    if scored:
        top = max(scored, key=lambda row: row.scores["overall"])
        moments.append(
            Moment(
                label="Best score",
                detail=f"{round(top.scores['overall'])} on “{top.topic[:80]}”",
                report_id=top.id,
            )
        )
    changes = [
        item for item in skills if item.start is not None and item.end is not None and item.end != item.start
    ]
    if changes:
        biggest = max(changes, key=lambda item: (item.end or 0) - (item.start or 0))
        if (biggest.end or 0) > (biggest.start or 0):
            moments.append(
                Moment(
                    label="Biggest improvement", detail=f"{biggest.label}: {biggest.start} → {biggest.end}"
                )
            )
    month_milestones = [
        item
        for item in growth.milestones(rows)
        if start <= item.at.astimezone(entitlements.INDIA).date() < end
    ]
    focus_skill = last.weakest
    next_target = (
        planner.target_for(focus_skill, planner.starting_value(focus_skill, last))["label"]
        if focus_skill
        else None
    )
    name = account.full_name if account else ""

    # The coach's note: kept once written; this month's is refreshed every few days as the month goes on.
    card = await session.get(ReportCard, (student.id, start))
    current_month = start <= today < end
    stale = (
        card is None
        or card.language != language
        or (current_month and utcnow() - card.created_at > NOTE_REFRESH)
    )
    if stale:
        facts = "\n".join(
            [
                f"Student first name: {name.split(' ')[0] if name else 'the student'}",
                f"Month: {start:%B %Y}",
                f"Practice days: {len(days)}; reports: {len(month_rows)}",
                "Skills (start of month → end): "
                + "; ".join(f"{item.label} {_or_dash(item.start)} → {_or_dash(item.end)}" for item in skills),
                "Best moments: " + "; ".join(f"{item.label}: {item.detail}" for item in moments),
                "Milestones this month: " + ", ".join(item.label for item in month_milestones),
                f"Next month's focus: {SKILL_NAMES['en'][focus_skill] if focus_skill else 'keep practising'}",
            ]
        )
        written = await ai.report_card_note(facts, language, user_id=student.id) if month_rows else None
        fresh: dict[str, Any] = (
            {"en": written[0], "comfort": written[1], "by": "ai"}
            if written
            else {
                "en": _template_note(
                    name, skills, len(days), SKILL_NAMES["en"][focus_skill] if focus_skill else None
                ),
                "comfort": None,
                "by": "template",
            }
        )
        if card is None:
            card = ReportCard(user_id=student.id, month=start)
            session.add(card)
        card.language = language
        card.note = fresh
        card.created_at = utcnow()
        await session.commit()
    assert card is not None
    note = card.note

    plan_line = None
    live = await entitlements.live_entitlements(session, student.id)
    paid = next((row for row in live if row.plan in ("chanakya", "mun")), None)
    if paid is not None:
        product = next((item for item in PRODUCTS.values() if item.plan == paid.plan), None)
        plan_line = PlanLine(
            name=product.name if product else paid.plan, status=paid.status, renews_at=paid.renews_at
        )

    return ReportCardOut(
        month=f"{start:%Y-%m}",
        month_label=f"{start:%B %Y}",
        student=name,
        school=profile_row.institution if profile_row else "",
        language=language,
        level=last.level,
        skills=skills,
        reports=len(month_rows),
        practice_days=len(days),
        minutes=growth.speaking_minutes(month_rows, start),
        streak_best=_best_run(days),
        best_moments=moments,
        milestones=[MilestoneOut(**vars(item)) for item in month_milestones],
        coach_note=Line(en=note.get("en", ""), comfort=note.get("comfort")),
        coach_note_by="ai" if note.get("by") == "ai" else "template",
        next_focus=_highlight("weakest", focus_skill, language),
        next_target=next_target,
        plan=plan_line,
    )
