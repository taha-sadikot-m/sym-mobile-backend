"""Conference matrices (C11-4): the founder uploads a conference's country matrix; events and Class Mode
read it."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.importer import ImportFileError, slugify
from app.content.matching import country_index
from app.content.matrices import KnownCommittee, parse_matrix, read_table
from app.core import audit
from app.models import Committee, ConferenceMatrix, SeatType
from app.modules.admin_auth.deps import CurrentAdmin, DbSession, client_ip, require_admin_header
from app.modules.admin_content.common import ContentEditor, not_found

router = APIRouter(
    prefix="/admin/api/matrices", tags=["admin matrices"], dependencies=[Depends(require_admin_header)]
)

MAX_BYTES = 2 * 1024 * 1024


class MatrixRow(BaseModel):
    committee: str
    committee_slug: str | None
    seat: str
    country_code: str | None
    kind: str
    seats: int


class Unmatched(BaseModel):
    row: int
    committee: str
    seat: str
    reason: str


class MatrixSummary(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    filename: str
    committee_count: int
    row_count: int
    seat_total: int
    unmatched_count: int
    updated_at: datetime


class MatrixOut(MatrixSummary):
    rows: list[MatrixRow]
    unmatched: list[Unmatched]


def summary(matrix: ConferenceMatrix) -> dict[str, Any]:
    return {
        "id": matrix.id,
        "slug": matrix.slug,
        "name": matrix.name,
        "filename": matrix.filename,
        "committee_count": len({row["committee"] for row in matrix.rows}),
        "row_count": len(matrix.rows),
        "seat_total": sum(int(row["seats"]) for row in matrix.rows),
        "unmatched_count": len(matrix.unmatched),
        "updated_at": matrix.updated_at,
    }


def full(matrix: ConferenceMatrix) -> MatrixOut:
    return MatrixOut.model_validate({**summary(matrix), "rows": matrix.rows, "unmatched": matrix.unmatched})


async def find_matrix(session: AsyncSession, key: str) -> ConferenceMatrix | None:
    """By id or by slug (events refer to a matrix by its slug, e.g. "chennai-youth-conclave-2026")."""
    try:
        return await session.get(ConferenceMatrix, uuid.UUID(key))
    except ValueError:
        return await session.scalar(select(ConferenceMatrix).where(ConferenceMatrix.slug == key))


@router.get("")
async def list_matrices(_: CurrentAdmin, session: DbSession) -> list[MatrixSummary]:
    matrices = await session.scalars(select(ConferenceMatrix).order_by(ConferenceMatrix.updated_at.desc()))
    return [MatrixSummary.model_validate(summary(matrix)) for matrix in matrices]


@router.get("/{key}")
async def get_matrix(key: str, _: CurrentAdmin, session: DbSession) -> MatrixOut:
    matrix = await find_matrix(session, key)
    if matrix is None:
        raise not_found("Matrix")
    return full(matrix)


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_matrix(
    file: UploadFile,
    name: Annotated[str, Form(min_length=2, max_length=160)],
    admin: ContentEditor,
    request: Request,
    session: DbSession,
) -> MatrixOut:
    """Upload (or replace, by the same name) a conference matrix. Unmatched rows come back in `unmatched`."""
    raw = await file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is larger than 2 MB.")
    slug = slugify(name, 96)
    if not slug:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Give the matrix a name with letters.")
    committees = [
        KnownCommittee(
            slug=committee.slug,
            abbr=committee.abbr,
            name=committee.name,
            seats_countries=committee.seat_type == SeatType.COUNTRY,
        )
        for committee in await session.scalars(select(Committee))
    ]
    try:
        result = parse_matrix(read_table(file.filename or "", raw), await country_index(session), committees)
    except ImportFileError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error

    matrix = await session.scalar(select(ConferenceMatrix).where(ConferenceMatrix.slug == slug))
    replaced = matrix is not None
    if matrix is None:
        matrix = ConferenceMatrix(slug=slug)
        session.add(matrix)
    matrix.name = name.strip()
    matrix.filename = (file.filename or "")[:200]
    matrix.rows = result.rows
    matrix.unmatched = result.unmatched
    matrix.uploaded_by = admin.id
    await session.flush()
    audit.record(
        session,
        "matrix.replaced" if replaced else "matrix.uploaded",
        admin_id=admin.id,
        target_type="conference_matrix",
        target_id=str(matrix.id),
        ip=client_ip(request),
        name=matrix.name,
        rows=len(result.rows),
        unmatched=len(result.unmatched),
    )
    await session.commit()
    return full(matrix)


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_matrix(key: str, admin: ContentEditor, request: Request, session: DbSession) -> None:
    matrix = await find_matrix(session, key)
    if matrix is None:
        raise not_found("Matrix")
    await session.delete(matrix)
    audit.record(
        session,
        "matrix.deleted",
        admin_id=admin.id,
        target_type="conference_matrix",
        target_id=str(matrix.id),
        ip=client_ip(request),
        name=matrix.name,
    )
    await session.commit()
