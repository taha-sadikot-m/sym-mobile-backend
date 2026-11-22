"""Admin console: the study-guide library (founder C10-7). Add a guide (PDF upload, or pasted text / a web
source's excerpt, with its metadata), tag it, embed it for search, and remove it.

Students' own uploaded guides are private and never listed here.
"""

import asyncio
import json
import uuid
from datetime import datetime
from pathlib import PurePath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, or_, select

from app.core import audit
from app.models import Guide, GuideSection
from app.modules.admin_auth.deps import CurrentAdmin, DbSession, client_ip, require_admin_header
from app.modules.admin_content.common import ContentEditor, apply_changes, not_found
from app.modules.guides.library import GuideFileError, GuideInput, add_guide, embed_missing, pdf_text

router = APIRouter(
    prefix="/admin/api/guides", tags=["admin guides"], dependencies=[Depends(require_admin_header)]
)

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_TEXT = 1_500_000

LibraryKind = Literal["sym", "un", "trusted", "conference"]
Tags = Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=20)]


class GuideFields(BaseModel):
    title: str = Field(min_length=3, max_length=300)
    kind: LibraryKind
    source_url: str | None = Field(None, max_length=1000)
    conference: str = Field("", max_length=200)
    committee: str = Field("", max_length=160)
    committee_slug: str | None = Field(None, max_length=64)
    agenda: str = Field("", max_length=300)
    year: int | None = Field(None, ge=1945, le=2100)
    licence: str = Field("", max_length=200)
    can_show_text: bool | None = Field(
        None,
        description="May students see its text? Default: yes for SYM, UN and trusted sources; no for others",
    )
    tags: Tags = Field(default_factory=list)
    excerpt: str = Field("", max_length=4000)

    @field_validator("source_url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        if value and not value.startswith(("https://", "http://")):
            raise ValueError("The link must start with https://")
        return value or None


class GuideCreate(GuideFields):
    text: str = Field(
        "", max_length=MAX_TEXT, description="The guide's full text; empty for a link + excerpt"
    )


class GuidePatch(BaseModel):
    title: str | None = Field(None, min_length=3, max_length=300)
    kind: LibraryKind | None = None
    source_url: str | None = Field(None, max_length=1000)
    conference: str | None = Field(None, max_length=200)
    committee: str | None = Field(None, max_length=160)
    committee_slug: str | None = Field(None, max_length=64)
    agenda: str | None = Field(None, max_length=300)
    year: int | None = Field(None, ge=1945, le=2100)
    licence: str | None = Field(None, max_length=200)
    can_show_text: bool | None = None
    tags: Tags | None = None
    excerpt: str | None = Field(None, max_length=4000)


class GuideOut(BaseModel):
    id: uuid.UUID
    title: str
    kind: str
    source_url: str | None
    conference: str
    committee: str
    committee_slug: str | None
    agenda: str
    year: int | None
    licence: str
    can_show_text: bool
    tags: list[str]
    excerpt: str
    file_name: str | None
    sections: int
    embedded: int
    created_at: datetime
    updated_at: datetime


class SectionOut(BaseModel):
    id: uuid.UUID
    position: int
    heading: str
    text: str
    embedded: bool


class GuideDetailOut(GuideOut):
    section_list: list[SectionOut]


def default_can_show(kind: str, value: bool | None) -> bool:
    """SYM's own guides and UN documents may be shown; conference guides are reference-only unless set."""
    return value if value is not None else kind in ("sym", "un", "trusted")


async def _counts(session: DbSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
    if not ids:
        return {}
    rows = await session.execute(
        select(GuideSection.guide_id, func.count(), func.count(GuideSection.embedding))
        .where(GuideSection.guide_id.in_(ids))
        .group_by(GuideSection.guide_id)
    )
    return {guide_id: (total, embedded) for guide_id, total, embedded in rows}


def _out(guide: Guide, counts: tuple[int, int]) -> GuideOut:
    fields = {name: getattr(guide, name) for name in GuideOut.model_fields if hasattr(Guide, name)}
    return GuideOut(**fields | {"sections": counts[0], "embedded": counts[1]})


async def _get(session: DbSession, guide_id: uuid.UUID) -> Guide:
    guide = await session.get(Guide, guide_id)
    if guide is None or guide.owner_user_id is not None:
        raise not_found("Guide")
    return guide


@router.get("")
async def list_guides(
    _: CurrentAdmin,
    session: DbSession,
    q: Annotated[str | None, Query(max_length=100)] = None,
    kind: LibraryKind | None = None,
) -> list[GuideOut]:
    stmt = select(Guide).where(Guide.owner_user_id.is_(None)).order_by(Guide.created_at.desc())
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Guide.title.ilike(like),
                Guide.agenda.ilike(like),
                Guide.committee.ilike(like),
                Guide.conference.ilike(like),
            )
        )
    if kind:
        stmt = stmt.where(Guide.kind == kind)
    guides = list(await session.scalars(stmt))
    counts = await _counts(session, [guide.id for guide in guides])
    return [_out(guide, counts.get(guide.id, (0, 0))) for guide in guides]


@router.get("/{guide_id}")
async def get_guide(guide_id: uuid.UUID, _: CurrentAdmin, session: DbSession) -> GuideDetailOut:
    guide = await _get(session, guide_id)
    rows = await session.execute(
        select(GuideSection, GuideSection.embedding.is_not(None))
        .where(GuideSection.guide_id == guide.id)
        .order_by(GuideSection.position)
    )
    sections = [
        SectionOut(
            id=row.id, position=row.position, heading=row.heading, text=row.text[:600], embedded=bool(done)
        )
        for row, done in rows
    ]
    out = _out(guide, (len(sections), sum(1 for item in sections if item.embedded)))
    return GuideDetailOut(**out.model_dump(), section_list=sections)


async def _create(
    session: DbSession,
    request: Request,
    admin_id: uuid.UUID,
    fields: GuideFields,
    text: str,
    file_name: str | None,
) -> GuideOut:
    data = GuideInput(
        **fields.model_dump(include=set(GuideFields.model_fields) - {"can_show_text"}),
        can_show_text=default_can_show(fields.kind, fields.can_show_text),
        file_name=file_name,
        uploaded_by_admin=admin_id,
    )
    try:
        guide, sections, embedded = await add_guide(session, data, text)
    except GuideFileError as error:
        await session.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    audit.record(
        session,
        "guide.created",
        admin_id=admin_id,
        target_type="guide",
        target_id=str(guide.id),
        ip=client_ip(request),
        title=guide.title,
        kind=guide.kind,
        sections=sections,
    )
    await session.commit()
    return _out(guide, (sections, embedded))


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_guide(
    body: GuideCreate, admin: ContentEditor, request: Request, session: DbSession
) -> GuideOut:
    """A guide from pasted text, or a web source stored as title + link + excerpt."""
    return await _create(session, request, admin.id, body, body.text, None)


@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_guide(
    file: UploadFile,
    meta: Annotated[str, Form(description="The guide's fields as JSON (title, kind, committee, …)")],
    admin: ContentEditor,
    request: Request,
    session: DbSession,
) -> GuideOut:
    """A guide from a PDF; its text is extracted, split into sections and embedded."""
    try:
        fields = GuideFields.model_validate(json.loads(meta))
    except (json.JSONDecodeError, ValidationError) as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Check the guide’s details: {error}"
        ) from error
    raw = await file.read(MAX_PDF_BYTES + 1)
    if len(raw) > MAX_PDF_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The PDF is larger than 20 MB.")
    if not raw.startswith(b"%PDF"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "That file isn’t a PDF.")
    try:
        text, _ = await asyncio.to_thread(pdf_text, raw)
    except GuideFileError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    name = PurePath(file.filename or "guide.pdf").name[:200]
    return await _create(session, request, admin.id, fields, text, name)


@router.patch("/{guide_id}")
async def update_guide(
    guide_id: uuid.UUID, body: GuidePatch, admin: ContentEditor, request: Request, session: DbSession
) -> GuideOut:
    """Metadata and tags. (To change the text, remove the guide and add it again.)"""
    guide = await _get(session, guide_id)
    values = body.model_dump(exclude_unset=True)
    if "tags" in values:
        values["tags"] = sorted({tag.strip().lower() for tag in values["tags"] or [] if tag.strip()})
    if "committee_slug" in values:
        values["committee_slug"] = (values["committee_slug"] or "").strip().lower() or None
    if "source_url" in values:
        values["source_url"] = GuideFields._url(values["source_url"])
    for key in ("title", "kind", "can_show_text"):
        if key in values and values[key] is None:
            values.pop(key)
    changes = apply_changes(guide, values)
    if changes:
        audit.record(
            session,
            "guide.updated",
            admin_id=admin.id,
            target_type="guide",
            target_id=str(guide.id),
            ip=client_ip(request),
            title=guide.title,
            changes=changes,
        )
        await session.commit()
    counts = await _counts(session, [guide.id])
    return _out(guide, counts.get(guide.id, (0, 0)))


@router.post("/{guide_id}/embed")
async def embed_guide(guide_id: uuid.UUID, admin: ContentEditor, session: DbSession) -> dict[str, int]:
    """Embed sections stored without embeddings (added while Gemini was missing or down)."""
    guide = await _get(session, guide_id)
    embedded, missing = await embed_missing(session, guide)
    await session.commit()
    return {"embedded": embedded, "missing": missing}


@router.delete("/{guide_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_guide(
    guide_id: uuid.UUID, admin: ContentEditor, request: Request, session: DbSession
) -> None:
    guide = await _get(session, guide_id)
    await session.delete(guide)
    audit.record(
        session,
        "guide.deleted",
        admin_id=admin.id,
        target_type="guide",
        target_id=str(guide_id),
        ip=client_ip(request),
        title=guide.title,
    )
    await session.commit()
