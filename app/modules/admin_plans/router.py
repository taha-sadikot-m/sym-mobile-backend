"""Plans and payments in the admin console (founder C6/C13): who pays, trials running, revenue this month,
granting a plan (school seats and promos) or pack credits, and the purchase log.

The limits and prices themselves are the "plans" group in Rules & settings
(app.content.settings.PlanSettings). Super admins change things; analysts (and super admins) can read. Every
change is in the activity log.
"""

from datetime import date, datetime, time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, EmailStr, Field, model_validator
from sqlalchemy import Select, func, or_, select

from app.core import audit
from app.models import AdminRole, AdminUser, Entitlement, Purchase
from app.models.base import utcnow
from app.modules.admin_auth.deps import DbSession, client_ip, require_admin_header, require_role
from app.modules.admin_content.common import PageOut, SuperAdmin, not_found
from app.plans import billing, entitlements, razorpay, revenuecat
from app.plans.products import PRODUCTS
from app.web.users import users

router = APIRouter(
    prefix="/admin/api/plans", tags=["admin plans"], dependencies=[Depends(require_admin_header)]
)

Analyst = Annotated[AdminUser, Depends(require_role(AdminRole.ANALYST))]


class OverviewOut(BaseModel):
    paying: dict[str, int] = Field(
        description="Students on each paid plan (Play, App Store or web), trials excluded"
    )
    trials: int
    school: int
    promo: int
    revenue_this_month_inr: dict[str, float] = Field(description="Per provider, test purchases excluded")
    purchases_this_month: int
    launch_offer_active: bool
    launch_offer_ends: date | None
    play_configured: bool
    web_configured: bool


def _month_start() -> datetime:
    day = entitlements.month_start(entitlements.today())
    return datetime.combine(day, time(), tzinfo=entitlements.INDIA)


@router.get("/overview")
async def overview(_: Analyst, session: DbSession) -> OverviewOut:
    now = utcnow()
    live = [row for row in await session.scalars(select(Entitlement)) if entitlements.is_live(row, now)]
    paid = [row for row in live if row.source in billing.PAID_SOURCES and row.status != "trialing"]
    paying: dict[str, int] = {"chanakya": 0, "mun": 0, "bundle": 0}
    for row in paid:
        paying[row.plan] = paying.get(row.plan, 0) + 1
    revenue = await session.execute(
        select(Purchase.provider, func.sum(Purchase.amount_paise), func.count())
        .where(Purchase.status == "paid", Purchase.test.is_(False), Purchase.created_at >= _month_start())
        .group_by(Purchase.provider)
    )
    by_provider = {provider: (int(total or 0), int(count)) for provider, total, count in revenue}
    settings = await entitlements.load_settings(session)
    return OverviewOut(
        paying=paying,
        trials=sum(1 for row in live if row.status == "trialing"),
        school=sum(1 for row in live if row.source == "school"),
        promo=sum(1 for row in live if row.source == "promo"),
        revenue_this_month_inr={provider: total / 100 for provider, (total, _) in by_provider.items()},
        purchases_this_month=sum(count for _, count in by_provider.values()),
        launch_offer_active=entitlements.launch_offer_on(settings, entitlements.today()),
        launch_offer_ends=settings.launch_offer_ends,
        play_configured=revenuecat.configured(),
        web_configured=razorpay.configured(),
    )


class EntitlementRow(BaseModel):
    id: str
    user_id: int
    student: str
    email: str
    plan: str
    status: str
    live: bool
    source: str
    product_id: str | None
    renews_at: datetime | None
    trial_ends_at: datetime | None
    note: str | None
    created_at: datetime


def _rows_query() -> Select[Any]:
    return select(Entitlement, users.c.full_name, users.c.email).join(
        users, users.c.id == Entitlement.user_id
    )


def _row(entitlement: Entitlement, name: str, address: str) -> EntitlementRow:
    return EntitlementRow(
        id=str(entitlement.id),
        user_id=entitlement.user_id,
        student=name,
        email=address,
        plan=entitlement.plan,
        status=entitlement.status,
        live=entitlements.is_live(entitlement, utcnow()),
        source=entitlement.source,
        product_id=entitlement.product_id,
        renews_at=entitlement.renews_at,
        trial_ends_at=entitlement.trial_ends_at,
        note=entitlement.note,
        created_at=entitlement.created_at,
    )


@router.get("/entitlements")
async def list_entitlements(
    _: Analyst,
    session: DbSession,
    q: Annotated[str | None, Query(max_length=100)] = None,
    source: Literal["play", "apple", "web", "school", "promo"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PageOut[EntitlementRow]:
    stmt = _rows_query()
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(users.c.full_name.ilike(like), users.c.email.ilike(like)))
    if source:
        stmt = stmt.where(Entitlement.source == source)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(stmt.order_by(Entitlement.created_at.desc()).limit(limit).offset(offset))
    return PageOut(items=[_row(*row) for row in rows], total=total, limit=limit, offset=offset)


class StudentRef(BaseModel):
    user_id: int | None = None
    email: EmailStr | None = None

    @model_validator(mode="after")
    def _one(self) -> "StudentRef":
        if self.user_id is None and self.email is None:
            raise ValueError("Give the student's email or id.")
        return self


async def _student_id(session: DbSession, ref: StudentRef) -> int:
    stmt = select(users.c.id)
    stmt = (
        stmt.where(users.c.id == ref.user_id)
        if ref.user_id
        else stmt.where(func.lower(users.c.email) == str(ref.email).lower())
    )
    found = await session.scalar(stmt)
    if found is None:
        raise not_found("Student")
    return int(found)


class GrantIn(StudentRef):
    plan: Literal["chanakya", "mun", "bundle"]
    source: Literal["school", "promo"] = "promo"
    ends_on: date | None = Field(None, description="Last day (India time); empty = until revoked")
    note: str | None = Field(None, max_length=300)


@router.post("/grants", status_code=status.HTTP_201_CREATED)
async def grant(body: GrantIn, admin: SuperAdmin, request: Request, session: DbSession) -> EntitlementRow:
    """Give a student a plan: a school seat (`source: school`) or a promo. Takes effect at once."""
    user_id = await _student_id(session, body)
    if body.ends_on is not None and body.ends_on < entitlements.today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The end date is in the past.")
    ends_at = (
        datetime.combine(body.ends_on, time(23, 59, 59), tzinfo=entitlements.INDIA) if body.ends_on else None
    )
    row = await billing.grant_plan(
        session,
        user_id=user_id,
        plan=body.plan,
        source=body.source,
        ends_at=ends_at,
        admin_id=admin.id,
        note=body.note,
    )
    audit.record(
        session,
        "plan.granted",
        admin_id=admin.id,
        target_type="student",
        target_id=str(user_id),
        ip=client_ip(request),
        plan=body.plan,
        source=body.source,
        ends_on=body.ends_on.isoformat() if body.ends_on else None,
        note=body.note,
    )
    await session.commit()
    name, address = (
        await session.execute(select(users.c.full_name, users.c.email).where(users.c.id == user_id))
    ).one()
    return _row(row, name, address)


@router.post("/entitlements/{entitlement_id}/revoke")
async def revoke(
    entitlement_id: str, admin: SuperAdmin, request: Request, session: DbSession
) -> EntitlementRow:
    """End a school or promo plan now. Store and web plans are ended by the store or Razorpay, never here."""
    found = (await session.execute(_rows_query().where(Entitlement.id == entitlement_id))).first()
    if found is None:
        raise not_found("Plan")
    row, name, address = found
    if row.source not in ("school", "promo"):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Paid plans end through Google Play or Razorpay (refund there)."
        )
    if row.status != "expired":
        row.status = "expired"
        row.renews_at = utcnow()
        audit.record(
            session,
            "plan.revoked",
            admin_id=admin.id,
            target_type="student",
            target_id=str(row.user_id),
            ip=client_ip(request),
            plan=row.plan,
            source=row.source,
        )
        await session.commit()
    return _row(row, name, address)


class CreditsIn(StudentRef):
    kind: Literal["mun_session", "pro_feedback"]
    quantity: int = Field(ge=1, le=50)
    note: str | None = Field(None, max_length=300)


class CreditsOut(BaseModel):
    user_id: int
    credits: dict[str, int]


@router.post("/credits", status_code=status.HTTP_201_CREATED)
async def give_credits(
    body: CreditsIn, admin: SuperAdmin, request: Request, session: DbSession
) -> CreditsOut:
    """Add MUN sessions or Pro feedbacks (e.g. a refund in kind, a competition prize)."""
    user_id = await _student_id(session, body)
    product = next(item for item in PRODUCTS.values() if item.credit == body.kind)
    await billing.add_credits(
        session,
        user_id=user_id,
        product=product,
        source="promo",
        external_id=None,
        quantity=body.quantity,
        granted_by=admin.id,
    )
    audit.record(
        session,
        "credits.granted",
        admin_id=admin.id,
        target_type="student",
        target_id=str(user_id),
        ip=client_ip(request),
        kind=body.kind,
        quantity=body.quantity,
        note=body.note,
    )
    await session.commit()
    return CreditsOut(user_id=user_id, credits=await entitlements.credits_left(session, user_id))


class PurchaseRow(BaseModel):
    id: str
    user_id: int
    student: str
    product: str
    provider: str
    status: str
    amount_inr: float
    paid_by_parent: bool
    test: bool
    created_at: datetime


@router.get("/purchases")
async def purchases(
    _: Analyst,
    session: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PageOut[PurchaseRow]:
    stmt = select(Purchase, users.c.full_name).join(users, users.c.id == Purchase.user_id)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.execute(stmt.order_by(Purchase.created_at.desc()).limit(limit).offset(offset))
    return PageOut(
        items=[
            PurchaseRow(
                id=str(row.id),
                user_id=row.user_id,
                student=name,
                product=PRODUCTS[row.product_id].name if row.product_id in PRODUCTS else row.product_id,
                provider=row.provider,
                status=row.status,
                amount_inr=row.amount_paise / 100,
                paid_by_parent=row.paid_by_parent,
                test=row.test,
                created_at=row.created_at,
            )
            for row, name in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
