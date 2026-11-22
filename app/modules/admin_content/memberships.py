"""Membership lists (C11): who sits on the UNSC, ECOSOC, UNHRC and in each group, with source and last check.

Every January the lists that change on 1 January (UNSC, ECOSOC, UNHRC) show "Membership needs checking"
until someone confirms them for the new year; groups are flagged once their last check is a year old, and
any list seeded from a secondary source is flagged until confirmed against the official page.
"""

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.content.matching import country_index
from app.core import audit
from app.models import Committee, MembershipList
from app.modules.admin_auth.deps import CurrentAdmin, DbSession, client_ip, require_admin_header
from app.modules.admin_content.common import ContentEditor, apply_changes, conflict, not_found

router = APIRouter(
    prefix="/admin/api/memberships", tags=["admin memberships"], dependencies=[Depends(require_admin_header)]
)

GROUP_CHECK_EVERY = timedelta(days=365)


def today() -> date:
    return datetime.now(UTC).date()


def due_reason(item: MembershipList, on: date) -> str | None:
    """Why this list needs checking on `on`, or None when it is up to date."""
    if item.needs_check:
        return "Not yet confirmed on the official page."
    if item.changes_yearly and item.last_checked < date(on.year, 1, 1):
        return f"Members change every 1 January; not checked since {on.year}."
    if not item.changes_yearly and on - item.last_checked >= GROUP_CHECK_EVERY:
        return "Not checked for a year."
    return None


class MembershipOut(BaseModel):
    slug: str
    abbr: str
    name: str
    kind: str
    members: list[str]
    member_count: int
    source_url: str
    last_checked: date
    needs_check: bool
    changes_yearly: bool
    notes: str
    due: bool
    due_reason: str | None
    committees: list[str]
    updated_at: datetime


class MembershipPage(BaseModel):
    items: list[MembershipOut]
    due_count: int


class ConfirmIn(BaseModel):
    source_url: str | None = Field(None, max_length=500)
    notes: str | None = Field(None, max_length=2000)


class MembershipIn(BaseModel):
    """Replace the members. Each entry may be an ISO code (alpha-2 or alpha-3) or any known country name."""

    members: list[str] = Field(min_length=1, max_length=250)
    source_url: str | None = Field(None, max_length=500)
    notes: str | None = Field(None, max_length=2000)


async def _committees_by_list(session: DbSession) -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for slug, abbr in await session.execute(
        select(Committee.membership_list, Committee.abbr)
        .where(Committee.membership_list.is_not(None))
        .order_by(Committee.sort_order)
    ):
        if slug:
            used.setdefault(slug, []).append(abbr)
    return used


def _out(item: MembershipList, committees: list[str], on: date) -> MembershipOut:
    reason = due_reason(item, on)
    return MembershipOut(
        slug=item.slug,
        abbr=item.abbr,
        name=item.name,
        kind=item.kind,
        members=sorted(item.members),
        member_count=len(item.members),
        source_url=item.source_url,
        last_checked=item.last_checked,
        needs_check=item.needs_check,
        changes_yearly=item.changes_yearly,
        notes=item.notes,
        due=reason is not None,
        due_reason=reason,
        committees=committees,
        updated_at=item.updated_at,
    )


async def _get(session: DbSession, slug: str) -> MembershipList:
    item = await session.get(MembershipList, slug)
    if item is None:
        raise not_found("Membership list")
    return item


@router.get("")
async def list_memberships(_: CurrentAdmin, session: DbSession) -> MembershipPage:
    on = today()
    used = await _committees_by_list(session)
    items = [
        _out(item, used.get(item.slug, []), on)
        for item in await session.scalars(select(MembershipList).order_by(MembershipList.sort_order))
    ]
    return MembershipPage(items=items, due_count=sum(item.due for item in items))


@router.post("/{slug}/confirm")
async def confirm_membership(
    slug: str, body: ConfirmIn, admin: ContentEditor, request: Request, session: DbSession
) -> MembershipOut:
    """The founder checked the official page and the members are right: record today's date."""
    item = await _get(session, slug)
    values: dict[str, object] = {"last_checked": today(), "needs_check": False, "updated_by": admin.id}
    if body.source_url is not None:
        values["source_url"] = body.source_url.strip()
    if body.notes is not None:
        values["notes"] = body.notes.strip()
    changes = apply_changes(item, values)
    audit.record(
        session,
        "membership.confirmed",
        admin_id=admin.id,
        target_type="membership_list",
        target_id=slug,
        ip=client_ip(request),
        changes={
            key: [str(side) for side in value] for key, value in changes.items() if key != "updated_by"
        },
    )
    await session.commit()
    return _out(item, (await _committees_by_list(session)).get(slug, []), today())


@router.put("/{slug}")
async def update_membership(
    slug: str, body: MembershipIn, admin: ContentEditor, request: Request, session: DbSession
) -> MembershipOut:
    """Replace the members (and record today's check). Unknown countries are refused, listed by name."""
    item = await _get(session, slug)
    index = await country_index(session)
    codes: set[str] = set()
    unknown: list[str] = []
    for entry in body.members:
        code = index.resolve(entry)
        if code is None:
            unknown.append(entry.strip())
        else:
            codes.add(code)
    if unknown:
        raise conflict(f"Not a country we know: {', '.join(unknown)}. Use the country's name or ISO code.")
    before = set(item.members)
    item.members = sorted(codes)
    item.last_checked = today()
    item.needs_check = False
    item.updated_by = admin.id
    if body.source_url is not None:
        item.source_url = body.source_url.strip()
    if body.notes is not None:
        item.notes = body.notes.strip()
    audit.record(
        session,
        "membership.updated",
        admin_id=admin.id,
        target_type="membership_list",
        target_id=slug,
        ip=client_ip(request),
        added=sorted(codes - before),
        removed=sorted(before - codes),
    )
    await session.commit()
    return _out(item, (await _committees_by_list(session)).get(slug, []), today())
