"""Every feedback report, saved against the student's account: My Growth's history, skill charts and
before-and-after.

The app uploads each report the moment it's made (Chanakya, Academy, MUN, Debate vs AI), or later from its
offline queue; the client id makes a retried upload a no-op. Live debates are written by the server when they
are judged (app.modules.live.router), so both debaters have them whether or not they open the result.
"""

import base64
import binascii
import json
import math
import re
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, or_, select

from app.core import ratelimit
from app.models import REPORT_SOURCES, FeedbackReport
from app.models.base import utcnow
from app.modules.auth.deps import CurrentStudent, Session
from app.modules.reports import service, skills

router = APIRouter(prefix="/v1/reports", tags=["reports"])

DAY = 24 * 60 * 60
HOUR = 60 * 60
MAX_REPORT_CHARS = 120_000
MAX_MODEL_SPEECH_CHARS = 20_000
MAX_BATCH = 50
PROGRESS_REPORTS = 500
POINTS_PER_SKILL = 60

Source = Literal["chanakya", "debate", "debate_ai", "mun", "academy", "translate"]
assert set(get_args(Source)) == set(REPORT_SOURCES)


def _invalid(message: str) -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT, detail={"message": message, "code": "invalid_input"}
    )


def _not_found() -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND, detail={"message": "Report not found.", "code": "not_found"}
    )


# ---------- Saving ----------


class ReportIn(BaseModel):
    client_id: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[\w.:-]+$",
        description="The phone's id for this report (a MUN run, a debate, an attempt); unique per student",
    )
    source: Source
    ref_id: str | None = Field(None, max_length=100)
    reason_or_motion: str = Field("", max_length=300)
    scores: dict[str, float] = Field(
        default_factory=dict, description="Flat numbers, e.g. overall, confidence, voice, fillers"
    )
    report: dict[str, Any] = Field(default_factory=dict, description="The full report, as the app shows it")
    model_speech: dict[str, Any] | None = None
    audio_ref: str | None = Field(None, max_length=500)
    created_at: datetime | None = Field(None, description="When it was made; defaults to now")

    @field_validator("client_id")
    @classmethod
    def _not_live(cls, value: str) -> str:
        if value.startswith("live:"):
            raise ValueError("Live debate reports are saved by the server.")
        return value

    @field_validator("scores")
    @classmethod
    def _numbers(cls, value: dict[str, float]) -> dict[str, float]:
        if len(value) > 30 or any(not re.fullmatch(r"\w{1,32}", key) for key in value):
            raise ValueError("Too many scores.")
        if any(not math.isfinite(number) or not 0 <= number <= 100_000 for number in value.values()):
            raise ValueError("Scores must be numbers from 0.")
        return value

    @field_validator("report")
    @classmethod
    def _small_report(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value)) > MAX_REPORT_CHARS:
            raise ValueError("That report is too large.")
        return value

    @field_validator("model_speech")
    @classmethod
    def _small_speech(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and len(json.dumps(value)) > MAX_MODEL_SPEECH_CHARS:
            raise ValueError("That model speech is too large.")
        return value


class SavedOut(BaseModel):
    id: uuid.UUID
    client_id: str
    created: bool = Field(description="False when this client id was already saved (nothing changed)")


def _values(body: ReportIn) -> dict[str, Any]:
    now = utcnow()
    made = body.created_at
    # A phone's clock can run ahead; a report is never from the future.
    if made is None or made.tzinfo is None or made > now + timedelta(minutes=5):
        made = now
    return {
        "client_id": body.client_id,
        "source": body.source,
        "ref_id": body.ref_id,
        "reason_or_motion": body.reason_or_motion.strip(),
        "scores": body.scores,
        "report": body.report,
        "model_speech": body.model_speech,
        "audio_ref": body.audio_ref,
        "created_at": made,
    }


@router.post("")
async def save_report(body: ReportIn, student: CurrentStudent, session: Session) -> SavedOut:
    """Save one report. Saving the same client id again returns the first copy (safe to retry)."""
    await ratelimit.hit(f"report-save:{student.id}", limit=300, per_seconds=DAY)
    report_id, created = await service.store(session, student.id, _values(body))
    await session.commit()
    return SavedOut(id=report_id, client_id=body.client_id, created=created)


class BatchIn(BaseModel):
    reports: list[ReportIn] = Field(min_length=1, max_length=MAX_BATCH)


class BatchOut(BaseModel):
    saved: list[SavedOut]


@router.post("/batch")
async def save_batch(body: BatchIn, student: CurrentStudent, session: Session) -> BatchOut:
    """Up to 50 reports at once: the phone's offline queue, or reports it kept before this update."""
    await ratelimit.hit(f"report-batch:{student.id}", limit=60, per_seconds=DAY)
    saved: dict[str, SavedOut] = {}
    for item in body.reports:
        if item.client_id in saved:
            continue
        report_id, created = await service.store(session, student.id, _values(item))
        saved[item.client_id] = SavedOut(id=report_id, client_id=item.client_id, created=created)
    await session.commit()
    return BatchOut(saved=list(saved.values()))


# ---------- Reading ----------


class ReportListItem(BaseModel):
    id: uuid.UUID
    client_id: str
    source: Source
    ref_id: str | None
    reason_or_motion: str
    scores: dict[str, float]
    created_at: datetime


class ReportOut(ReportListItem):
    report: dict[str, Any]
    model_speech: dict[str, Any] | None
    audio_ref: str | None


class ListOut(BaseModel):
    items: list[ReportListItem]
    next_before: str | None = Field(description="Pass as `before` for the next (older) page; null at the end")


def _cursor(row: FeedbackReport) -> str:
    raw = f"{row.created_at.isoformat()}|{row.id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _read_cursor(value: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
        when, _, row_id = raw.partition("|")
        return datetime.fromisoformat(when), uuid.UUID(row_id)
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise _invalid("That page link isn't valid.") from error


def _item(row: FeedbackReport) -> ReportListItem:
    return ReportListItem(
        id=row.id,
        client_id=row.client_id,
        source=row.source,
        ref_id=row.ref_id,
        reason_or_motion=row.reason_or_motion,
        scores=row.scores,
        created_at=row.created_at,
    )


async def _read_limit(student_id: int) -> None:
    await ratelimit.hit(f"report-read:{student_id}", limit=600, per_seconds=HOUR)


@router.get("")
async def list_reports(
    student: CurrentStudent,
    session: Session,
    source: Annotated[
        str | None, Query(max_length=120, description="One source, or several joined by commas")
    ] = None,
    ref_id: Annotated[
        str | None, Query(max_length=100, description="Only reports for this run, debate or challenge")
    ] = None,
    before: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> ListOut:
    """The student's reports, newest first, a page at a time."""
    await _read_limit(student.id)
    stmt = select(FeedbackReport).where(FeedbackReport.user_id == student.id)
    if ref_id:
        stmt = stmt.where(FeedbackReport.ref_id == ref_id)
    if source:
        wanted = {part.strip() for part in source.split(",") if part.strip()}
        if not wanted or not wanted <= set(REPORT_SOURCES):
            raise _invalid("Unknown report source.")
        stmt = stmt.where(FeedbackReport.source.in_(wanted))
    if before:
        when, row_id = _read_cursor(before)
        stmt = stmt.where(
            or_(
                FeedbackReport.created_at < when,
                and_(FeedbackReport.created_at == when, FeedbackReport.id < row_id),
            )
        )
    rows = list(
        await session.scalars(
            stmt.order_by(FeedbackReport.created_at.desc(), FeedbackReport.id.desc()).limit(limit + 1)
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    return ListOut(items=[_item(row) for row in rows], next_before=_cursor(rows[-1]) if more else None)


class PointOut(BaseModel):
    at: datetime
    value: int
    source: Source
    report_id: uuid.UUID


class SkillOut(BaseModel):
    skill: skills.Skill
    label: str
    points: list[PointOut] = Field(description="Oldest first, the latest 60")


class AttemptOut(BaseModel):
    id: uuid.UUID
    at: datetime
    scores: dict[str, float]


class RepeatOut(BaseModel):
    source: Source = Field(description="The latest attempt's source")
    topic: str
    attempts: int
    first: AttemptOut
    latest: AttemptOut


class ProgressOut(BaseModel):
    skills: list[SkillOut]
    repeats: list[RepeatOut] = Field(description="Topics tried more than once, most recent first")


# Sources that count as the same kind of practice when a topic is tried again.
_GROUP = {"chanakya": "speech", "academy": "speech", "debate": "debate", "debate_ai": "debate"}


def _topic_key(source: str, topic: str) -> tuple[str, str] | None:
    words = " ".join(re.sub(r"[^\w\s]", " ", topic.lower()).split())
    return (_GROUP.get(source, source), words) if words else None


@router.get("/progress")
async def progress(student: CurrentStudent, session: Session) -> ProgressOut:
    """Each skill over time (from the latest 500 reports; mapping in app.modules.reports.skills), and
    the change on every topic tried more than once."""
    await _read_limit(student.id)
    rows = list(
        await session.execute(
            select(
                FeedbackReport.id,
                FeedbackReport.source,
                FeedbackReport.reason_or_motion,
                FeedbackReport.scores,
                FeedbackReport.created_at,
            )
            .where(FeedbackReport.user_id == student.id)
            .order_by(FeedbackReport.created_at.desc(), FeedbackReport.id.desc())
            .limit(PROGRESS_REPORTS)
        )
    )
    rows.reverse()  # oldest first
    points: dict[skills.Skill, list[PointOut]] = {skill: [] for skill in skills.SKILLS}
    topics: dict[tuple[str, str], list[Any]] = {}
    for row in rows:
        for skill, value in skills.skill_values(row.source, row.scores).items():
            points[skill].append(
                PointOut(at=row.created_at, value=value, source=row.source, report_id=row.id)
            )
        key = _topic_key(row.source, row.reason_or_motion)
        if key is not None:
            topics.setdefault(key, []).append(row)
    repeats = [
        RepeatOut(
            source=tries[-1].source,
            topic=tries[-1].reason_or_motion,
            attempts=len(tries),
            first=AttemptOut(id=tries[0].id, at=tries[0].created_at, scores=tries[0].scores),
            latest=AttemptOut(id=tries[-1].id, at=tries[-1].created_at, scores=tries[-1].scores),
        )
        for tries in topics.values()
        if len(tries) > 1
    ]
    repeats.sort(key=lambda item: item.latest.at, reverse=True)
    return ProgressOut(
        skills=[
            SkillOut(skill=skill, label=skills.LABELS[skill], points=points[skill][-POINTS_PER_SKILL:])
            for skill in skills.SKILLS
        ],
        repeats=repeats[:12],
    )


@router.get("/{report_id}")
async def get_report(report_id: uuid.UUID, student: CurrentStudent, session: Session) -> ReportOut:
    """One full report. Only the student's own (anyone else's is 'not found')."""
    await _read_limit(student.id)
    row = await session.scalar(
        select(FeedbackReport).where(FeedbackReport.id == report_id, FeedbackReport.user_id == student.id)
    )
    if row is None:
        raise _not_found()
    return ReportOut(
        **_item(row).model_dump(), report=row.report, model_speech=row.model_speech, audio_ref=row.audio_ref
    )
