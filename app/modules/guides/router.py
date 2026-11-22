"""MUN preparation for the app, grounded in the study-guide library (founder C10, spec 5a-4, 5a-5).

- POST /v1/mun/caucus-topics: four moderated caucus topics from the agenda, each with its sources
- POST /v1/mun/agenda/suggest, /v1/mun/agenda/tidy: the agenda helper
- POST /v1/mun/research-pack, /v1/mun/research-packs/{id}/summary: the research pack (spec 5a-5)
- GET/DELETE /v1/mun/research-packs: Resources → "My research"
- POST/GET/DELETE /v1/mun/guides: the student's own conference guide, private to them, kept 30 days

AI endpoints answer 503 "ai_unavailable" when the AI can't help; the app then uses its on-phone version.
Sources are only ever guides in the library (or the student's own guide): links come from stored guides,
never from the model, and a reference-only guide's text never leaves the server.
"""

import asyncio
import hashlib
import re
import uuid
from datetime import datetime, timedelta
from pathlib import PurePath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.ai import comfort
from app.ai.gemini import AiUnavailable
from app.core import ratelimit
from app.models import Agenda, Committee, ContentStatus, Guide, GuideSection, ResearchPack, ResearchPackView
from app.models.base import utcnow
from app.modules.auth.deps import CurrentStudent, Session
from app.modules.guides import ai, retrieval
from app.modules.guides.library import GuideFileError, GuideInput, add_guide, pdf_text

router = APIRouter(prefix="/v1/mun", tags=["mun prep"])

DAY = 24 * 60 * 60
PACK_DAYS = 30
OWN_GUIDE_DAYS = 30
OWN_GUIDES_KEPT = 3
MAX_PDF_BYTES = 10 * 1024 * 1024


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "message": "The AI coach is busy right now; using the built-in coach.",
            "code": "ai_unavailable",
        },
    )


def _not_found(what: str) -> HTTPException:
    return HTTPException(
        status.HTTP_404_NOT_FOUND, detail={"message": f"{what} not found.", "code": "not_found"}
    )


async def _limit(student_id: int, feature: str, per_day: int) -> None:
    await ratelimit.hit(f"ai:{feature}:{student_id}", limit=per_day, per_seconds=DAY)


async def _committee(session: Session, slug: str | None) -> Committee | None:
    if not slug:
        return None
    return await session.scalar(select(Committee).where(Committee.slug == slug.lower()))


def _powers(committee: Committee | None) -> str:
    if committee is None:
        return ""
    parts = [committee.description, committee.binding, committee.decision_rule]
    return " ".join(part.strip() for part in parts if part and part.strip())


async def _own_guide(session: Session, student_id: int, guide_id: uuid.UUID | None) -> Guide | None:
    """The student's own, unexpired guide, or 404 (another student's guide is simply not found)."""
    if guide_id is None:
        return None
    guide = await session.get(Guide, guide_id)
    if (
        guide is None
        or guide.owner_user_id != student_id
        or (guide.expires_at is not None and guide.expires_at <= utcnow())
    ):
        raise _not_found("That study guide")
    return guide


class Prep(BaseModel):
    committee: str = Field(min_length=2, max_length=160)
    committee_slug: str | None = Field(None, max_length=64)
    agenda: str = Field(min_length=3, max_length=300)
    country: str = Field(min_length=2, max_length=120)
    session_guide_id: uuid.UUID | None = Field(
        None, description="The student's own study guide for this session"
    )


class BasedOnOut(BaseModel):
    guide_id: uuid.UUID
    section_id: uuid.UUID | None
    guide_title: str
    url: str | None = Field(description="The original's link; null for the student's own uploaded guide")


# ---------- Caucus topics ----------


class TopicOut(BaseModel):
    title: str
    why: str
    angle: ai.Angle
    based_on: list[BasedOnOut]


class CaucusTopicsOut(BaseModel):
    topics: list[TopicOut]
    grounded: Literal["guides", "un", "none"] = Field(
        description="guides: matching guide sections; un: UN documents found by keyword; none: no source"
    )


@router.post("/caucus-topics")
async def caucus_topics(body: Prep, student: CurrentStudent, session: Session) -> CaucusTopicsOut:
    await _limit(student.id, "caucus_topics", 40)
    await _own_guide(session, student.id, body.session_guide_id)
    hits = await retrieval.search(
        session,
        committee=body.committee,
        agenda=body.agenda,
        committee_slug=body.committee_slug,
        user_id=student.id,
        guide_id=body.session_guide_id,
        limit=8,
        feature="mun.caucus_topics.search",
    )
    grounded: Literal["guides", "un", "none"] = "guides"
    if not hits:
        hits = await retrieval.un_sources(session, agenda=body.agenda)
        grounded = "un" if hits else "none"
    try:
        topics = await ai.caucus_topics(
            committee=body.committee,
            agenda=body.agenda,
            country=body.country,
            hits=hits,
            powers=_powers(await _committee(session, body.committee_slug)),
            user_id=student.id,
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    runs = retrieval.protected_runs(hits)
    out = []
    for topic in topics:
        if retrieval.strip_copied(topic.title, runs) != topic.title:
            raise _unavailable()  # a topic copied from a reference-only guide: use the phone's version
        out.append(
            TopicOut(
                title=topic.title,
                why=retrieval.strip_copied(topic.why, runs),
                angle=topic.angle,
                based_on=[
                    BasedOnOut.model_validate(retrieval.reference(hit))
                    for hit in retrieval.cited(topic.based_on, hits)
                ],
            )
        )
    return CaucusTopicsOut(topics=out, grounded=grounded)


# ---------- Agenda helper ----------


class SuggestIn(BaseModel):
    committee: str = Field(min_length=2, max_length=160)
    committee_slug: str | None = Field(None, max_length=64)
    country: str | None = Field(None, max_length=120)


class AgendaOptionOut(BaseModel):
    title: str
    why: str


class SuggestOut(BaseModel):
    options: list[AgendaOptionOut]


async def _known_agendas(session: Session, committee: Committee | None, name: str) -> list[str]:
    """Agendas from the catalogue (featured first) and from library guides for this committee."""
    known: list[str] = []
    if committee is not None:
        known += list(
            await session.scalars(
                select(Agenda.title)
                .where(Agenda.committee_id == committee.id, Agenda.status == ContentStatus.PUBLISHED)
                .order_by(Agenda.is_featured.desc(), Agenda.sort_order)
                .limit(15)
            )
        )
    match = (
        Guide.committee_slug == committee.slug if committee else func.lower(Guide.committee) == name.lower()
    )
    known += list(
        await session.scalars(
            select(Guide.agenda).where(Guide.owner_user_id.is_(None), Guide.agenda != "", match).limit(10)
        )
    )
    return list(dict.fromkeys(known))


@router.post("/agenda/suggest")
async def suggest_agenda(body: SuggestIn, student: CurrentStudent, session: Session) -> SuggestOut:
    await _limit(student.id, "agenda_suggest", 40)
    committee = await _committee(session, body.committee_slug)
    try:
        options = await ai.suggest_agendas(
            committee=body.committee,
            country=body.country,
            known=await _known_agendas(session, committee, body.committee),
            powers=_powers(committee),
            user_id=student.id,
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    return SuggestOut(options=[AgendaOptionOut(title=item.title, why=item.why) for item in options])


class TidyIn(BaseModel):
    committee: str = Field(min_length=2, max_length=160)
    committee_slug: str | None = Field(None, max_length=64)
    agenda: str = Field(min_length=3, max_length=300)


class TidyOut(BaseModel):
    agenda: str = Field(description="Worded like a chair announces it")
    changed: bool
    outside_powers: bool
    reason: str | None = Field(description="Why it's outside the committee's powers, and what to change")


@router.post("/agenda/tidy")
async def tidy_agenda(body: TidyIn, student: CurrentStudent, session: Session) -> TidyOut:
    await _limit(student.id, "agenda_tidy", 100)
    try:
        result = await ai.tidy_agenda(
            committee=body.committee,
            agenda=body.agenda,
            powers=_powers(await _committee(session, body.committee_slug)),
            user_id=student.id,
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    return TidyOut(
        agenda=result.agenda,
        changed=result.agenda != " ".join(body.agenda.split()).rstrip("."),
        outside_powers=result.outside_powers,
        reason=result.reason if result.outside_powers else None,
    )


# ---------- Research pack ----------


class SourceOut(BaseModel):
    title: str
    url: str | None = Field(description="Only links stored in the library; null for the student's own guide")
    kind: str


class CitedOut(BaseModel):
    text: str
    source: int | None = Field(description="Index into `sources`, or null")


class ResearchPackOut(BaseModel):
    id: uuid.UUID
    committee: str
    agenda: str
    country: str
    guide_id: uuid.UUID | None
    background: str
    key_facts: list[CitedOut]
    country_position: str
    stakeholder_role: str
    past_un_action: list[CitedOut]
    blocs: list[str]
    questions_to_expect: list[str]
    questions_to_ask: list[str]
    sources: list[SourceOut]
    generated_at: datetime
    opened_at: datetime | None = None
    cached: bool = False
    summary_language: comfort.ComfortLanguage | None = Field(
        description="The comfort language a 'Read in …' summary is available in; null for English students"
    )


def _norm(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text.lower()).strip()


def cache_key(committee: str, agenda: str, country: str, guide_id: uuid.UUID | None) -> str:
    raw = "|".join([_norm(committee), _norm(agenda), _norm(country), str(guide_id or "")])
    return hashlib.sha256(raw.encode()).hexdigest()


def _pack_out(
    pack: ResearchPack, language: str, *, cached: bool, opened_at: datetime | None
) -> ResearchPackOut:
    content = pack.content
    language = comfort.normalise(language)
    return ResearchPackOut(
        id=pack.id,
        committee=pack.committee,
        agenda=pack.agenda,
        country=pack.country,
        guide_id=pack.guide_id,
        background=content.get("background", ""),
        key_facts=[CitedOut.model_validate(item) for item in content.get("key_facts", [])],
        country_position=content.get("country_position", ""),
        stakeholder_role=content.get("stakeholder_role", ""),
        past_un_action=[CitedOut.model_validate(item) for item in content.get("past_un_action", [])],
        blocs=content.get("blocs", []),
        questions_to_expect=content.get("questions_to_expect", []),
        questions_to_ask=content.get("questions_to_ask", []),
        sources=[
            SourceOut(title=item["title"], url=item.get("url"), kind=item.get("kind", ""))
            for item in pack.sources
        ],
        generated_at=pack.generated_at,
        opened_at=opened_at,
        cached=cached,
        summary_language=None if language == "en" else language,
    )


def build_pack(shape: ai.PackShape, hits: list[retrieval.Hit]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The stored content and sources: ids mapped to library guides, copied sentences removed."""
    runs = retrieval.protected_runs(hits)
    sources: list[dict[str, Any]] = []
    index_of: dict[uuid.UUID, int] = {}

    def source_for(ref: str) -> int | None:
        found = retrieval.cited([ref], hits)
        if not found:
            return None
        hit = found[0]
        if hit.guide_id not in index_of:
            index_of[hit.guide_id] = len(sources)
            title = f"Your study guide: {hit.guide_title}" if hit.own else hit.guide_title
            sources.append({"guide_id": str(hit.guide_id), "title": title, "url": hit.url, "kind": hit.kind})
        return index_of[hit.guide_id]

    def clean(text: str) -> str:
        return retrieval.strip_copied(" ".join(text.split()), runs)

    def cited(items: list[ai.CitedShape]) -> list[dict[str, Any]]:
        out = []
        for item in items:
            text = clean(item.text)
            if text:
                out.append({"text": text, "source": source_for(item.source) if item.source else None})
        return out

    content = {
        "key_facts": cited(shape.key_facts),
        "past_un_action": cited(shape.past_un_action),
        "background": clean(shape.background),
        "country_position": clean(shape.country_position),
        "stakeholder_role": clean(shape.stakeholder_role),
        "blocs": [text for text in map(clean, shape.blocs) if text],
        "questions_to_expect": [text for text in map(clean, shape.questions_to_expect) if text],
        "questions_to_ask": [text for text in map(clean, shape.questions_to_ask) if text],
    }
    if not sources:
        # Nothing cited by id: list the library sources it was written from (links only, never their text).
        for hit in hits:
            if hit.url and hit.guide_id not in index_of:
                index_of[hit.guide_id] = len(sources)
                sources.append(
                    {
                        "guide_id": str(hit.guide_id),
                        "title": hit.guide_title,
                        "url": hit.url,
                        "kind": hit.kind,
                    }
                )
    return content, sources[:8]


async def _record_view(session: Session, student_id: int, pack_id: uuid.UUID) -> datetime:
    now = utcnow()
    stmt = insert(ResearchPackView).values(user_id=student_id, pack_id=pack_id, opened_at=now)
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["user_id", "pack_id"], set_={"opened_at": now})
    )
    return now


@router.post("/research-pack")
async def research_pack(body: Prep, student: CurrentStudent, session: Session) -> ResearchPackOut:
    """The pack for this committee, agenda and country: cached for 30 days, and saved to the student's
    "My research"."""
    await _limit(student.id, "research_pack_open", 300)
    await _own_guide(session, student.id, body.session_guide_id)
    language = student.profile.comfort_language
    key = cache_key(body.committee, body.agenda, body.country, body.session_guide_id)
    pack = await session.scalar(select(ResearchPack).where(ResearchPack.cache_key == key))
    fresh = pack is not None and pack.generated_at > utcnow() - timedelta(days=PACK_DAYS)
    if pack is not None and fresh:
        opened_at = await _record_view(session, student.id, pack.id)
        await session.commit()
        return _pack_out(pack, language, cached=True, opened_at=opened_at)

    await _limit(student.id, "research_pack", 40)
    hits = await retrieval.search(
        session,
        committee=body.committee,
        agenda=body.agenda,
        committee_slug=body.committee_slug,
        user_id=student.id,
        guide_id=body.session_guide_id,
        limit=8,
        feature="mun.research_pack.search",
    )
    if not hits:
        hits = await retrieval.un_sources(session, agenda=body.agenda)
    try:
        shape = await ai.research_pack(
            committee=body.committee, agenda=body.agenda, country=body.country, hits=hits, user_id=student.id
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    content, sources = build_pack(shape, hits)
    values = {
        "committee": body.committee.strip(),
        "agenda": body.agenda.strip(),
        "country": body.country.strip(),
        "guide_id": body.session_guide_id,
        "content": content,
        "sources": sources,
        "summaries": {},
        "generated_at": utcnow(),
    }
    stmt = insert(ResearchPack).values(id=uuid.uuid4(), cache_key=key, **values)
    pack_id = await session.scalar(
        stmt.on_conflict_do_update(index_elements=["cache_key"], set_=values).returning(ResearchPack.id)
    )
    assert pack_id is not None
    opened_at = await _record_view(session, student.id, pack_id)
    await session.commit()
    saved = await session.get(ResearchPack, pack_id, populate_existing=True)
    assert saved is not None
    return _pack_out(saved, language, cached=False, opened_at=opened_at)


async def _viewed_pack(session: Session, student_id: int, pack_id: uuid.UUID) -> ResearchPack:
    pack = await session.scalar(
        select(ResearchPack)
        .join(ResearchPackView, ResearchPackView.pack_id == ResearchPack.id)
        .where(ResearchPack.id == pack_id, ResearchPackView.user_id == student_id)
    )
    if pack is None:
        raise _not_found("That research pack")
    return pack


class SummaryOut(BaseModel):
    language: comfort.ComfortLanguage
    background: str
    key_facts: list[str]


@router.post("/research-packs/{pack_id}/summary")
async def research_summary(pack_id: uuid.UUID, student: CurrentStudent, session: Session) -> SummaryOut:
    """ "Read in Tamil / Hindi": the background and key facts in the student's comfort language (made once
    per language, then kept with the pack). English students get the English text back."""
    pack = await _viewed_pack(session, student.id, pack_id)
    language = comfort.normalise(student.profile.comfort_language)
    background = pack.content.get("background", "")
    facts = [item["text"] for item in pack.content.get("key_facts", [])]
    if language == "en":
        return SummaryOut(language="en", background=background, key_facts=facts)
    saved = pack.summaries.get(language)
    if saved:
        return SummaryOut(language=language, background=saved["background"], key_facts=saved["key_facts"])
    await _limit(student.id, "research_summary", 40)
    try:
        result = await ai.research_summary(
            background=background, key_facts=facts, language=language, user_id=student.id
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    pack.summaries = {**pack.summaries, language: result.model_dump()}
    await session.commit()
    return SummaryOut(language=language, background=result.background, key_facts=result.key_facts)


@router.get("/research-packs")
async def my_research(
    student: CurrentStudent, session: Session, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> list[ResearchPackOut]:
    """Resources → My research: every pack the student opened, newest first."""
    rows = await session.execute(
        select(ResearchPack, ResearchPackView.opened_at)
        .join(ResearchPackView, ResearchPackView.pack_id == ResearchPack.id)
        .where(ResearchPackView.user_id == student.id)
        .order_by(ResearchPackView.opened_at.desc())
        .limit(limit)
    )
    language = student.profile.comfort_language
    return [_pack_out(pack, language, cached=True, opened_at=opened_at) for pack, opened_at in rows]


@router.delete("/research-packs/{pack_id}", status_code=status.HTTP_204_NO_CONTENT)
async def forget_research(pack_id: uuid.UUID, student: CurrentStudent, session: Session) -> None:
    await session.execute(
        delete(ResearchPackView).where(
            ResearchPackView.user_id == student.id, ResearchPackView.pack_id == pack_id
        )
    )
    await session.commit()


# ---------- The student's own study guide ----------


class StudentGuideOut(BaseModel):
    id: uuid.UUID
    title: str
    file_name: str | None
    committee: str
    agenda: str
    sections: int
    expires_at: datetime | None
    created_at: datetime


async def _section_counts(session: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    rows = await session.execute(
        select(GuideSection.guide_id, func.count())
        .where(GuideSection.guide_id.in_(ids))
        .group_by(GuideSection.guide_id)
    )
    return {guide_id: count for guide_id, count in rows}


def _guide_out(guide: Guide, sections: int) -> StudentGuideOut:
    return StudentGuideOut(
        id=guide.id,
        title=guide.title,
        file_name=guide.file_name,
        committee=guide.committee,
        agenda=guide.agenda,
        sections=sections,
        expires_at=guide.expires_at,
        created_at=guide.created_at,
    )


@router.post("/guides", status_code=status.HTTP_201_CREATED)
async def upload_guide(
    file: UploadFile,
    student: CurrentStudent,
    session: Session,
    committee: Annotated[str, Form(max_length=160)] = "",
    agenda: Annotated[str, Form(max_length=300)] = "",
) -> StudentGuideOut:
    """The student's conference study guide (PDF), for their own sessions only: never shared, never shown
    to anyone, deleted after 30 days or with their account. Only the newest three are kept."""
    await ratelimit.hit(f"guides:upload:{student.id}", limit=10, per_seconds=DAY)
    raw = await file.read(MAX_PDF_BYTES + 1)
    if len(raw) > MAX_PDF_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            detail={"message": "That PDF is larger than 10 MB.", "code": "too_large"},
        )
    if not raw.startswith(b"%PDF"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "Choose a PDF file.", "code": "not_pdf"},
        )
    try:
        text, pdf_title = await asyncio.to_thread(pdf_text, raw)
    except GuideFileError as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail={"message": str(error), "code": "unreadable"}
        ) from error
    name = PurePath(file.filename or "study-guide.pdf").name[:200]
    title = pdf_title or PurePath(name).stem.replace("_", " ").replace("-", " ").strip() or "My study guide"
    guide, sections, _ = await add_guide(
        session,
        GuideInput(
            title=title,
            kind="student",
            committee=committee,
            agenda=agenda,
            can_show_text=False,
            file_name=name,
            owner_user_id=student.id,
            expires_at=utcnow() + timedelta(days=OWN_GUIDE_DAYS),
        ),
        text,
    )
    older = list(
        await session.scalars(
            select(Guide.id)
            .where(Guide.owner_user_id == student.id, Guide.id != guide.id)
            .order_by(Guide.created_at.desc())
            .offset(OWN_GUIDES_KEPT - 1)
        )
    )
    if older:
        await session.execute(delete(Guide).where(Guide.id.in_(older)))
    await session.commit()
    return _guide_out(guide, sections)


@router.get("/guides")
async def my_guides(student: CurrentStudent, session: Session) -> list[StudentGuideOut]:
    guides = list(
        await session.scalars(
            select(Guide)
            .where(Guide.owner_user_id == student.id, Guide.expires_at > utcnow())
            .order_by(Guide.created_at.desc())
        )
    )
    counts = await _section_counts(session, [guide.id for guide in guides])
    return [_guide_out(guide, counts.get(guide.id, 0)) for guide in guides]


@router.delete("/guides/{guide_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_guide(guide_id: uuid.UUID, student: CurrentStudent, session: Session) -> None:
    await session.execute(delete(Guide).where(Guide.id == guide_id, Guide.owner_user_id == student.id))
    await session.commit()
