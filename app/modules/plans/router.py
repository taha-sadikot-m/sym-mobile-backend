"""Plans and payments for the app (founder C6/C14): what the student has and has left, buying, asking a parent
to pay, cancelling, purchase history, and the providers' webhooks.

The server decides every limit (app.plans.entitlements). Payments switch on by configuration: with no keys the
offers still show (with prices) and `payments` says nothing can be bought yet, so the app shows "Payments
coming soon".
"""

import hashlib
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.core import email, ratelimit
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import Entitlement, Purchase
from app.models.base import utcnow
from app.modules.auth.deps import CurrentStudent, Session, Student
from app.plans import billing, entitlements, razorpay, revenuecat
from app.plans.entitlements import Feature, FeatureStatus, Snapshot
from app.plans.products import PRODUCTS, Product

log = logging.getLogger("sym.plans")

router = APIRouter(prefix="/v1", tags=["plans"])

PlanName = Literal["free", "chanakya", "mun", "bundle"]
HOUR = 60 * 60


def _problem(code: int, message: str, kind: str) -> HTTPException:
    return HTTPException(code, detail={"message": message, "code": kind})


def _unavailable() -> HTTPException:
    return _problem(status.HTTP_503_SERVICE_UNAVAILABLE, "Payments are coming soon.", "payments_unavailable")


def _busy() -> HTTPException:
    return _problem(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Payments are busy. Try again in a minute.",
        "payments_unavailable",
    )


# ---------- What the student has ----------


class FeatureOut(BaseModel):
    allowed: bool
    remaining: int | None = Field(description="Uses left, including pack credits; null when there's no limit")
    limit: int | None
    used: int
    reason: str | None = Field(
        description=(
            "Why it's refused: daily_limit, weekly_limit, monthly_limit, lifetime_limit, fair_use, "
            "plan_required…"
        )
    )
    via: str | None = Field(description="What allows it: free, plan, launch_offer or pack")
    period: str | None = Field(
        description=(
            "What the limit counts over: day, week (starts again Monday 00:00 India time), month or lifetime "
            "(never starts again); null when nothing is counted"
        )
    )
    resets_at: datetime | None
    credits: int
    upgrade: bool = Field(description="True when a plan or pack would help (show the upgrade sheet)")
    unlimited: bool = Field(description="A plan or the launch offer: show no counter")


def _feature(value: FeatureStatus) -> FeatureOut:
    return FeatureOut(**value.__dict__)


class PlanOut(BaseModel):
    id: uuid.UUID
    plan: str
    name: str
    status: str
    source: str
    product_id: str | None
    renews_at: datetime | None
    trial_ends_at: datetime | None
    cancellable: bool = Field(description="Cancel here in one tap (web plans)")
    manage_url: str | None = Field(description="Store plans are cancelled in the store")


class OfferOut(BaseModel):
    product_id: str
    kind: Literal["subscription", "pack"]
    name: str
    plan: str | None
    credit: str | None
    quantity: int
    price_inr: int
    trial_days: int
    price_line: str = Field(
        description="The full price with the trial, e.g. “7 days free, then ₹250 a month.”"
    )


class LaunchOfferOut(BaseModel):
    active: bool
    ends_on: date | None


class PaymentsOut(BaseModel):
    play: bool = Field(description="The server accepts Google Play purchases (RevenueCat is set up)")
    web: bool = Field(description="Razorpay checkout on the web")
    parent_link: bool = Field(description="“Ask a parent to pay” can send a payment link")


class EntitlementsOut(BaseModel):
    plan: PlanName
    status: Literal["free", "active", "trialing", "cancelled"]
    renews_at: datetime | None
    trial_ends_at: datetime | None
    plans: list[PlanOut]
    features: dict[str, FeatureOut]
    credits: dict[str, int]
    launch_offer: LaunchOfferOut
    offers: list[OfferOut]
    payments: PaymentsOut
    purchase_mode: billing.PurchaseMode = Field(
        description="self (18+), self_or_parent (13-17), parent_only (under 13 or no age: no payment screen)"
    )
    verified: bool = Field(
        description="The account's email is verified. Paying needs it (v3.2): otherwise verify first"
    )
    group_mun_enabled: bool


PLAN_NAMES = {"chanakya": "Chanakya Unlimited", "mun": "MUN Plan", "bundle": "Chanakya Unlimited + MUN Plan"}
STATUS_ORDER = {"trialing": 0, "active": 1, "cancelled": 2}


def _plan_out(row: Entitlement) -> PlanOut:
    return PlanOut(
        id=row.id,
        plan=row.plan,
        name=PLAN_NAMES.get(row.plan, row.plan),
        status=row.status,
        source=row.source,
        product_id=row.product_id,
        renews_at=row.renews_at,
        trial_ends_at=row.trial_ends_at,
        cancellable=row.source == "web" and row.status in ("active", "trialing"),
        manage_url=billing.manage_url(row),
    )


async def _offers(session: Session, student_id: int, snap: Snapshot) -> list[OfferOut]:
    out = []
    for product in PRODUCTS.values():
        trial = (
            await billing.trial_days_for(session, student_id, product.plan, snap.settings)
            if product.plan
            else 0
        )
        out.append(
            OfferOut(
                product_id=product.id,
                kind=product.kind,
                name=product.name,
                plan=product.plan,
                credit=product.credit,
                quantity=product.quantity,
                price_inr=product.price(snap.settings),
                trial_days=trial,
                price_line=product.price_line(snap.settings, trial),
            )
        )
    return out


async def build_entitlements(session: Session, student: Student) -> EntitlementsOut:
    snap = await entitlements.snapshot(session, student.id)
    plans = snap.plans
    name: PlanName = (
        "bundle"
        if "bundle" in plans or {"chanakya", "mun"} <= plans
        else "chanakya"
        if "chanakya" in plans
        else "mun"
        if "mun" in plans
        else "free"
    )
    primary = min(snap.entitlements, key=lambda row: STATUS_ORDER.get(row.status, 9), default=None)
    return EntitlementsOut(
        plan=name,
        status=primary.status if primary else "free",
        renews_at=primary.renews_at if primary else None,
        trial_ends_at=primary.trial_ends_at if primary and primary.status == "trialing" else None,
        plans=[_plan_out(row) for row in snap.entitlements],
        features={feature: _feature(value) for feature, value in snap.features.items()},
        credits={
            "mun_session": snap.credits.get("mun_session", 0),
            "pro_feedback": snap.credits.get("pro_feedback", 0),
        },
        launch_offer=LaunchOfferOut(
            active=entitlements.launch_offer_on(snap.settings, snap.day),
            ends_on=snap.settings.launch_offer_ends,
        ),
        offers=await _offers(session, student.id, snap),
        payments=PaymentsOut(
            play=revenuecat.configured(), web=razorpay.configured(), parent_link=razorpay.configured()
        ),
        purchase_mode=billing.purchase_mode(student.profile),
        verified=student.user.is_email_verified,
        group_mun_enabled=snap.settings.group_mun_enabled,
    )


@router.get("/me/entitlements")
async def my_entitlements(student: CurrentStudent, session: Session) -> EntitlementsOut:
    """The student's plan(s), what each feature allows right now, the offers with prices, and who may pay."""
    return await build_entitlements(session, student)


# ---------- Counting a use the app starts ----------

USABLE: dict[str, bool] = {  # feature -> needs a ref (counted once per ref)
    "debate_pro_feedback": True,
    "debate_ai_session": True,
    "mun_single_session": True,
    "model_speech": False,
}


class UseIn(BaseModel):
    feature: Literal["debate_pro_feedback", "debate_ai_session", "mun_single_session", "model_speech"]
    ref: str | None = Field(None, min_length=1, max_length=100, description="The debate id or MUN run id")


class UseOut(BaseModel):
    allowed: bool
    already: bool = Field(description="This ref was counted before; nothing was taken now")
    status: FeatureOut


@router.post("/me/entitlements/use")
async def use_feature(body: UseIn, student: CurrentStudent) -> UseOut:
    """Open a debate's full judge report, start a debate against the AI or a MUN session, or play the model
    speech.

    Counted once per `ref`: reopening the same report or retrying the same session start is free. Refused with
    402 `limit_reached` (and `upgrade: true` when a plan or pack would help).
    """
    if USABLE[body.feature] and not body.ref:
        raise _problem(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Say which debate or session this is.", "invalid_input"
        )
    feature: Feature = body.feature
    ticket = await entitlements.use(student.id, feature, body.ref if USABLE[body.feature] else None)
    return UseOut(allowed=True, already=ticket.already, status=_feature(ticket.status))


# ---------- Purchase history and cancelling ----------


class PurchaseOut(BaseModel):
    id: uuid.UUID
    product_id: str
    name: str
    status: str = Field(description="paid, trial, link_sent or refunded")
    amount_inr: float
    provider: str
    paid_by_parent: bool
    created_at: datetime


@router.get("/me/purchases")
async def my_purchases(student: CurrentStudent, session: Session) -> list[PurchaseOut]:
    rows = await session.scalars(
        select(Purchase).where(Purchase.user_id == student.id).order_by(Purchase.created_at.desc()).limit(50)
    )
    return [
        PurchaseOut(
            id=row.id,
            product_id=row.product_id,
            name=PRODUCTS[row.product_id].name if row.product_id in PRODUCTS else row.product_id,
            status=row.status,
            amount_inr=row.amount_paise / 100,
            provider=row.provider,
            paid_by_parent=row.paid_by_parent,
            created_at=row.created_at,
        )
        for row in rows
    ]


class CancelOut(BaseModel):
    status: Literal["cancelled", "manage_in_store"]
    active_until: datetime | None = Field(description="“Your plan stays active until [date]”")
    manage_url: str | None


@router.post("/me/plans/{entitlement_id}/cancel")
async def cancel_plan(entitlement_id: uuid.UUID, student: CurrentStudent, session: Session) -> CancelOut:
    """One tap (C14): a web plan stops renewing and stays on until the period ends. A Play plan is cancelled
    in Google Play (Google requires it), so this returns the link to open."""
    row = await session.get(Entitlement, entitlement_id)
    if row is None or row.user_id != student.id:
        raise _problem(status.HTTP_404_NOT_FOUND, "That plan wasn’t found.", "not_found")
    if row.source in ("play", "apple"):
        return CancelOut(
            status="manage_in_store", active_until=row.renews_at, manage_url=billing.manage_url(row)
        )
    if row.source != "web":
        raise _problem(
            status.HTTP_409_CONFLICT,
            "This plan comes from your school or SYM, so there’s nothing to cancel.",
            "not_cancellable",
        )
    if row.status == "cancelled":
        return CancelOut(status="cancelled", active_until=row.renews_at, manage_url=None)
    if row.status not in ("active", "trialing") or not row.external_id:
        raise _problem(status.HTTP_409_CONFLICT, "This plan has already ended.", "not_cancellable")
    if not razorpay.configured():
        raise _unavailable()
    try:
        await razorpay.cancel_subscription(row.external_id)
    except razorpay.RazorpayError as error:
        raise _busy() from error
    row.status = "cancelled"
    row.updated_at = utcnow()
    await session.commit()
    return CancelOut(status="cancelled", active_until=row.renews_at, manage_url=None)


# ---------- Buying on the web, and asking a parent ----------


class ProductIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=80)


def _product(product_id: str) -> Product:
    product = PRODUCTS.get(product_id)
    if product is None:
        raise _problem(status.HTTP_404_NOT_FOUND, "That plan isn’t available.", "not_found")
    return product


def _verified(student: Student) -> None:
    """Paying needs a verified account (v3.2 part 7): an unverified one is asked to verify its email first."""
    if not student.user.is_email_verified:
        raise _problem(
            status.HTTP_403_FORBIDDEN,
            "Verify your email first. Paying needs a verified account.",
            "verify_required",
        )


def _self_pay_allowed(student: Student) -> None:
    """Under-13s (and unknown ages) never get a payment screen; only "Ask a parent to pay"."""
    _verified(student)
    if billing.purchase_mode(student.profile) == "parent_only":
        raise _problem(status.HTTP_403_FORBIDDEN, "Ask a parent to pay for this.", "parent_required")


def _notes(student: Student, product: Product, *, parent: bool = False) -> dict[str, str]:
    return {"user_id": str(student.id), "product": product.id, **({"parent": "1"} if parent else {})}


async def _trial_start(session: Session, student: Student, product: Product) -> tuple[int | None, int]:
    """Razorpay's start_at (the first charge) after the free trial, and the trial length."""
    async with SessionLocal() as fresh:
        settings = await entitlements.load_settings(fresh)
    assert product.plan
    days = await billing.trial_days_for(session, student.id, product.plan, settings)
    if not days:
        return None, 0
    return int((datetime.now(UTC) + timedelta(days=days)).timestamp()), days


async def _price_paise(product: Product) -> int:
    async with SessionLocal() as session:
        return product.price(await entitlements.load_settings(session)) * 100


class SubscriptionOut(BaseModel):
    subscription_id: str
    short_url: str
    key_id: str


@router.post("/payments/razorpay/subscription")
async def razorpay_subscription(
    body: ProductIn, student: CurrentStudent, session: Session
) -> SubscriptionOut:
    """A monthly plan on the web (Razorpay Checkout with `subscription_id`, or open `short_url`). UPI Autopay,
    cards and e-mandates; the free trial delays the first charge. The plan starts on Razorpay's webhook."""
    _self_pay_allowed(student)
    product = _product(body.product_id)
    if product.kind != "subscription":
        raise _problem(status.HTTP_422_UNPROCESSABLE_CONTENT, "That’s a one-time pack.", "invalid_input")
    assert product.plan
    if not razorpay.configured() or not razorpay.plan_id(product.plan):
        raise _unavailable()
    await ratelimit.hit(f"pay:{student.id}", limit=20, per_seconds=HOUR)
    start_at, _ = await _trial_start(session, student, product)
    try:
        sub = await razorpay.create_subscription(
            plan=product.plan, start_at=start_at, notes=_notes(student, product)
        )
    except razorpay.RazorpayError as error:
        raise _busy() from error
    return SubscriptionOut(
        subscription_id=sub["id"], short_url=sub.get("short_url", ""), key_id=get_settings().razorpay_key_id
    )


class OrderOut(BaseModel):
    order_id: str
    amount_paise: int
    currency: str
    key_id: str


@router.post("/payments/razorpay/order")
async def razorpay_order(body: ProductIn, student: CurrentStudent) -> OrderOut:
    """A one-time pack on the web (Razorpay Checkout with `order_id`). Credits come with the webhook."""
    _self_pay_allowed(student)
    product = _product(body.product_id)
    if product.kind != "pack":
        raise _problem(status.HTTP_422_UNPROCESSABLE_CONTENT, "That’s a monthly plan.", "invalid_input")
    if not razorpay.configured():
        raise _unavailable()
    await ratelimit.hit(f"pay:{student.id}", limit=20, per_seconds=HOUR)
    amount = await _price_paise(product)
    try:
        order = await razorpay.create_order(
            amount_paise=amount,
            receipt=f"{student.id}-{uuid.uuid4().hex[:12]}",
            notes=_notes(student, product),
        )
    except razorpay.RazorpayError as error:
        raise _busy() from error
    return OrderOut(
        order_id=order["id"], amount_paise=amount, currency="INR", key_id=get_settings().razorpay_key_id
    )


class CheckoutOut(BaseModel):
    provider: Literal["razorpay"]
    url: str


@router.post("/payments/checkout")
async def web_checkout(body: ProductIn, student: CurrentStudent, session: Session) -> CheckoutOut:
    """For the app on the web: a Razorpay page to open (a subscription link, or a payment link for packs)."""
    _self_pay_allowed(student)
    product = _product(body.product_id)
    if not razorpay.configured() or (product.plan and not razorpay.plan_id(product.plan)):
        raise _unavailable()
    await ratelimit.hit(f"pay:{student.id}", limit=20, per_seconds=HOUR)
    try:
        if product.kind == "subscription":
            assert product.plan
            start_at, _ = await _trial_start(session, student, product)
            sub = await razorpay.create_subscription(
                plan=product.plan, start_at=start_at, notes=_notes(student, product)
            )
            url = str(sub.get("short_url", ""))
        else:
            link = await razorpay.create_payment_link(
                amount_paise=await _price_paise(product),
                description=product.name,
                notes=_notes(student, product),
            )
            url = str(link.get("short_url", ""))
    except razorpay.RazorpayError as error:
        raise _busy() from error
    return CheckoutOut(provider="razorpay", url=url)


class ParentLinkIn(ProductIn):
    parent_email: EmailStr | None = Field(None, description="Defaults to the parent email on the profile")


class ParentLinkOut(BaseModel):
    sent_to: str = Field(description="The parent's email, partly hidden")


def _masked(address: str) -> str:
    name, _, domain = address.partition("@")
    return f"{name[:2]}{'•' * max(1, len(name) - 2)}@{domain}"


@router.post("/payments/parent-link")
async def parent_link(body: ParentLinkIn, student: CurrentStudent, session: Session) -> ParentLinkOut:
    """ "Ask a parent to pay" (C6d): email the parent a Razorpay page for this plan or pack. Open to every age
    (mandatory for under-13s, who never see a payment screen); the plan switches on when the parent pays."""
    _verified(student)
    product = _product(body.product_id)
    to = str(body.parent_email or student.profile.parent_email or "")
    if not to:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Add your parent’s email first.",
                "code": "parent_email_required",
                "field": "parent_email",
            },
        )
    if not razorpay.configured() or (product.plan and not razorpay.plan_id(product.plan)):
        raise _unavailable()
    await ratelimit.hit(f"parent-link:{student.id}", limit=5, per_seconds=HOUR)
    async with SessionLocal() as fresh:
        settings = await entitlements.load_settings(fresh)
    notes = _notes(student, product, parent=True)
    try:
        if product.kind == "subscription":
            assert product.plan
            start_at, trial = await _trial_start(session, student, product)
            made = await razorpay.create_subscription(plan=product.plan, start_at=start_at, notes=notes)
        else:
            trial = 0
            made = await razorpay.create_payment_link(
                amount_paise=product.price(settings) * 100, description=product.name, notes=notes, email=to
            )
    except razorpay.RazorpayError as error:
        raise _busy() from error
    await billing.record_purchase(
        session,
        user_id=student.id,
        provider="razorpay",
        external_id=f"link:{made['id']}",
        product_id=product.id,
        status="link_sent",
        amount_paise=product.price(settings) * 100,
        paid_by_parent=True,
    )
    if not student.profile.parent_email:
        student.profile.parent_email = to
    await session.commit()
    await email.send(
        email.parent_payment_email(
            to=to,
            student=student.user.full_name,
            plan=product.name,
            price_line=product.price_line(settings, trial),
            url=str(made.get("short_url", "")),
        )
    )
    return ParentLinkOut(sent_to=_masked(to))


@router.post("/payments/revenuecat/sync")
async def revenuecat_sync(student: CurrentStudent, session: Session) -> EntitlementsOut:
    """Right after a Play purchase: look the student up in RevenueCat so the plan switches on at once. Without
    the secret API key this just returns the current entitlements (the webhook will follow)."""
    if revenuecat.configured() and get_settings().revenuecat_secret_api_key:
        await ratelimit.hit(f"rc-sync:{student.id}", limit=30, per_seconds=HOUR)
        try:
            subscriber = await revenuecat.fetch_subscriber(str(student.id))
            await billing.sync_revenuecat(session, student.id, subscriber)
            await session.commit()
        except revenuecat.RevenueCatError:
            log.warning("RevenueCat lookup failed for %s; waiting for the webhook", student.id)
    return await build_entitlements(session, student)


# ---------- Webhooks ----------


class WebhookOut(BaseModel):
    ok: bool
    outcome: str


@router.post("/payments/razorpay/webhook", include_in_schema=False)
async def razorpay_webhook(request: Request, session: Session) -> WebhookOut:
    """Razorpay's signed events. Anything without a valid X-Razorpay-Signature is refused (401)."""
    raw = await request.body()
    if not razorpay.verify_signature(raw, request.headers.get("x-razorpay-signature")):
        raise _problem(status.HTTP_401_UNAUTHORIZED, "Bad signature.", "bad_signature")
    try:
        payload: dict[str, Any] = await request.json()
    except ValueError as error:
        raise _problem(status.HTTP_400_BAD_REQUEST, "Not JSON.", "invalid_input") from error
    event_id = request.headers.get("x-razorpay-event-id") or hashlib.sha256(raw).hexdigest()
    kind = str(payload.get("event", ""))
    if not await billing.first_time(session, "razorpay", event_id, kind, None):
        await session.commit()
        return WebhookOut(ok=True, outcome="already processed")
    outcome = await billing.apply_razorpay(session, payload)
    await billing.set_outcome(session, "razorpay", event_id, outcome)
    await session.commit()
    log.info("Razorpay %s: %s", kind, outcome)
    return WebhookOut(ok=True, outcome=outcome)


@router.post("/payments/revenuecat/webhook", include_in_schema=False)
async def revenuecat_webhook(request: Request, session: Session) -> WebhookOut:
    """RevenueCat's events, authorised by the Authorization header set in its dashboard (401 otherwise)."""
    if not revenuecat.verify_authorization(request.headers.get("authorization")):
        raise _problem(status.HTTP_401_UNAUTHORIZED, "Not authorised.", "bad_signature")
    try:
        payload: dict[str, Any] = await request.json()
    except ValueError as error:
        raise _problem(status.HTTP_400_BAD_REQUEST, "Not JSON.", "invalid_input") from error
    event: dict[str, Any] = payload.get("event") or {}
    event_id = str(event.get("id") or hashlib.sha256(await request.body()).hexdigest())
    kind = str(event.get("type", ""))
    if not await billing.first_time(
        session, "revenuecat", event_id, kind, billing.user_id_of(event.get("app_user_id"))
    ):
        await session.commit()
        return WebhookOut(ok=True, outcome="already processed")
    outcome = await billing.apply_revenuecat(session, event)
    await billing.set_outcome(session, "revenuecat", event_id, outcome)
    await session.commit()
    log.info("RevenueCat %s: %s", kind, outcome)
    return WebhookOut(ok=True, outcome=outcome)
