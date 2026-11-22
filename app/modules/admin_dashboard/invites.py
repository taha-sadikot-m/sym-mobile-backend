"""Admin → Students → Invite (founder C12): pick everyone, a school, or a MUN, check who can be reached, send.

Test users are never invited (their emails are made up). Super admins only.
"""

import uuid
from typing import Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from app.core import audit
from app.core.real_users import real_import
from app.models import ImportedStudent
from app.models.base import utcnow
from app.modules.admin_auth.deps import DbSession, client_ip, require_admin_header
from app.modules.admin_content.common import SuperAdmin
from app.students import invites

router = APIRouter(
    prefix="/admin/api/invites", tags=["admin invites"], dependencies=[Depends(require_admin_header)]
)

MAX_PER_SEND = 1000


class InviteScope(BaseModel):
    scope: Literal["all", "school", "mun", "selected"]
    school: str | None = Field(None, max_length=160)
    mun: str | None = Field(None, max_length=120, description="An event name, matched within `events`")
    min_muns: int | None = Field(None, ge=1, le=100, description="Or: students with at least this many MUNs")
    keys: list[str] = Field(default_factory=list, max_length=MAX_PER_SEND, description="Rows from /students")

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.scope == "school" and not (self.school or "").strip():
            raise ValueError("Choose a school.")
        if self.scope == "mun" and not ((self.mun or "").strip() or self.min_muns):
            raise ValueError("Choose a MUN, or a number of MUNs.")
        if self.scope == "selected" and not self.keys:
            raise ValueError("Select at least one student.")
        return self


class PreviewOut(BaseModel):
    chosen: int
    can_invite: int
    to_parents: int  # under-18s (or grade unknown): the email is written to the parent
    to_students: int
    cannot: dict[str, int]  # reason label → count, e.g. {"Email needed": 12}


class SentOut(BaseModel):
    sent: int
    failed: int
    to_parents: int
    skipped: dict[str, int]


async def _chosen(session: DbSession, body: InviteScope) -> list[ImportedStudent]:
    stmt = select(ImportedStudent).where(real_import())
    if body.scope == "school":
        school = (body.school or "").strip().lower()
        stmt = stmt.where(func.lower(func.trim(ImportedStudent.school)) == school)
    elif body.scope == "mun":
        if body.mun and body.mun.strip():
            stmt = stmt.where(ImportedStudent.events.ilike(f"%{body.mun.strip()}%"))
        if body.min_muns:
            stmt = stmt.where(ImportedStudent.mun_count >= body.min_muns)
    elif body.scope == "selected":
        ids: list[uuid.UUID] = []
        for key in body.keys:
            try:
                ids.append(uuid.UUID(key.removeprefix("i:")))
            except ValueError:
                continue  # an app-only user ("u:…") already has an account
        stmt = stmt.where(ImportedStudent.id.in_(ids))
    return list(await session.scalars(stmt.order_by(ImportedStudent.full_name).limit(MAX_PER_SEND)))


@router.post("/preview")
async def preview(body: InviteScope, _: SuperAdmin, session: DbSession) -> PreviewOut:
    """Who the invite would reach, before sending anything."""
    chosen = await _chosen(session, body)
    now = utcnow()
    cannot: dict[str, int] = {}
    parents = students = 0
    for student in chosen:
        reason = invites.blocker(student, now)
        if reason:
            label = invites.BLOCKER_LABELS[reason]
            cannot[label] = cannot.get(label, 0) + 1
        elif invites.is_minor(student.grade):
            parents += 1
        else:
            students += 1
    return PreviewOut(
        chosen=len(chosen),
        can_invite=parents + students,
        to_parents=parents,
        to_students=students,
        cannot=cannot,
    )


@router.post("/send")
async def send(body: InviteScope, admin: SuperAdmin, request: Request, session: DbSession) -> SentOut:
    """Send invites now. Anyone invited in the last 3 days, or 3 times already, is skipped."""
    chosen = await _chosen(session, body)
    if not chosen:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No students match.")
    result = await invites.send_invites(session, chosen)
    skipped = {invites.BLOCKER_LABELS[reason]: count for reason, count in result.skipped.items()}
    audit.record(
        session,
        "students.invited",
        admin_id=admin.id,
        target_type="invites",
        target_id=body.scope,
        ip=client_ip(request),
        school=body.school,
        mun=body.mun,
        min_muns=body.min_muns,
        sent=result.sent,
        failed=result.failed,
        to_parents=result.to_parents,
        skipped=skipped,
    )
    await session.commit()
    return SentOut(sent=result.sent, failed=result.failed, to_parents=result.to_parents, skipped=skipped)
