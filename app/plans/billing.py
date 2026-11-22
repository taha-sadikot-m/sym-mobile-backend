"""Turning payments into plans (founder C6c/C6e): store and web events → entitlements, credits, purchases.

Only a confirmed provider event (a signed Razorpay webhook, an authorised RevenueCat webhook, or RevenueCat's
own API) ever switches a plan on. Every handler is idempotent: a retried webhook changes nothing the second
time.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.settings import PlanSettings
from app.core.config import get_settings
from app.models import Entitlement, PaymentEvent, PlanCredit, Profile, Purchase
from app.models.base import utcnow
from app.modules.me.safety import age_of
from app.plans.products import PRODUCTS, Product, product_for

log = logging.getLogger("sym.billing")

PurchaseMode = Literal["self", "self_or_parent", "parent_only"]
PAID_SOURCES = ("play", "apple", "web")


def purchase_mode(profile: Profile) -> PurchaseMode:
    """Who may pay (C14): adults pay themselves; 13-17s may also ask a parent; under-13s (and anyone whose age
    we don't know) never see a payment screen, only "Ask a parent to pay"."""
    age = age_of(profile)
    if age is None or age < 13:
        return "parent_only"
    return "self_or_parent" if age < 18 else "self"


def manage_url(row: Entitlement) -> str | None:
    """Where a store subscription is cancelled (Google requires it to happen in Play)."""
    if row.source == "play":
        sku = (row.product_id or "").split(":", 1)[0]
        return f"https://play.google.com/store/account/subscriptions?sku={sku}&package={get_settings().play_package_name}"
    if row.source == "apple":
        return "https://apps.apple.com/account/subscriptions"
    return None


async def trial_days_for(session: AsyncSession, user_id: int, plan: str, settings: PlanSettings) -> int:
    """One free trial per plan per student."""
    had = await session.scalar(
        select(func.count())
        .select_from(Entitlement)
        .where(Entitlement.user_id == user_id, Entitlement.plan == plan, Entitlement.source.in_(PAID_SOURCES))
    )
    return 0 if had else settings.trial_days


async def first_time(
    session: AsyncSession, provider: str, event_id: str, kind: str, user_id: int | None
) -> bool:
    """Record a webhook; False when it was already processed."""
    inserted = await session.scalar(
        pg_insert(PaymentEvent)
        .values(provider=provider, event_id=event_id[:120], kind=kind[:64], user_id=user_id)
        .on_conflict_do_nothing()
        .returning(PaymentEvent.id)
    )
    return inserted is not None


async def set_outcome(session: AsyncSession, provider: str, event_id: str, outcome: str) -> None:
    await session.execute(
        text(
            "UPDATE mobile.payment_events SET outcome = :outcome "
            "WHERE provider = :provider AND event_id = :id"
        ),
        {"outcome": outcome[:500], "provider": provider, "id": event_id[:120]},
    )


async def upsert_subscription(
    session: AsyncSession,
    *,
    user_id: int,
    product: Product,
    source: str,
    external_id: str,
    status: str,
    renews_at: datetime | None,
    trial_ends_at: datetime | None = None,
    store_product_id: str | None = None,
) -> Entitlement:
    assert product.plan
    row = await session.scalar(
        select(Entitlement).where(Entitlement.source == source, Entitlement.external_id == external_id)
    )
    if row is None:
        row = Entitlement(
            user_id=user_id, source=source, external_id=external_id, plan=product.plan, status=status
        )
        session.add(row)
    row.plan = product.plan
    row.product_id = store_product_id or product.id
    row.status = status
    if renews_at is not None:
        row.renews_at = renews_at
    if trial_ends_at is not None:
        row.trial_ends_at = trial_ends_at
    row.updated_at = utcnow()
    await session.flush()
    return row


async def set_status(
    session: AsyncSession, source: str, external_id: str, status: str, renews_at: datetime | None = None
) -> Entitlement | None:
    row = await session.scalar(
        select(Entitlement).where(Entitlement.source == source, Entitlement.external_id == external_id)
    )
    if row is not None:
        row.status = status
        if renews_at is not None:
            row.renews_at = renews_at
        row.updated_at = utcnow()
    return row


async def add_credits(
    session: AsyncSession,
    *,
    user_id: int,
    product: Product,
    source: str,
    external_id: str | None,
    quantity: int | None = None,
    granted_by: uuid.UUID | None = None,
) -> bool:
    """Add a pack's credits once per payment. False when this payment already added them."""
    assert product.credit
    stmt = pg_insert(PlanCredit).values(
        user_id=user_id,
        kind=product.credit,
        quantity=quantity or product.quantity,
        source=source,
        external_id=external_id,
        product_id=product.id,
        granted_by=granted_by,
    )
    if external_id is not None:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["source", "external_id"], index_where=text("external_id IS NOT NULL")
        )
    return await session.scalar(stmt.returning(PlanCredit.id)) is not None


async def record_purchase(
    session: AsyncSession,
    *,
    user_id: int,
    provider: str,
    external_id: str,
    product_id: str,
    status: str,
    amount_paise: int,
    paid_by_parent: bool = False,
    test: bool = False,
) -> None:
    await session.execute(
        pg_insert(Purchase)
        .values(
            user_id=user_id,
            provider=provider,
            external_id=external_id[:120],
            product_id=product_id,
            status=status,
            amount_paise=amount_paise,
            currency="INR",
            paid_by_parent=paid_by_parent,
            test=test,
        )
        .on_conflict_do_update(
            index_elements=["provider", "external_id"],
            set_={"status": status, "amount_paise": amount_paise},
        )
    )


def _from_ms(value: Any) -> datetime | None:
    return datetime.fromtimestamp(int(value) / 1000, tz=UTC) if value else None


def _from_s(value: Any) -> datetime | None:
    return datetime.fromtimestamp(int(value), tz=UTC) if value else None


def _from_iso(value: Any) -> datetime | None:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None


def user_id_of(value: Any) -> int | None:
    text_value = str(value or "")
    return int(text_value) if text_value.isdigit() else None


# ---------- RevenueCat (Google Play) ----------


def play_external_id(user_id: int, product: Product) -> str:
    """One row per student per store product: the webhook and the API lookup always find the same row."""
    return f"rc:{user_id}:{product.id}"


async def apply_revenuecat(session: AsyncSession, event: dict[str, Any]) -> str:
    """Apply one RevenueCat webhook event. Returns what happened (kept on the event log)."""
    kind = str(event.get("type", ""))
    if kind == "TEST":
        return "test event"
    user_id = user_id_of(event.get("app_user_id")) or user_id_of(event.get("original_app_user_id"))
    if user_id is None:
        aliases = [alias for alias in event.get("aliases", []) if user_id_of(alias)]
        user_id = user_id_of(aliases[0]) if aliases else None
    if user_id is None:
        return "ignored: no SYM user id (the app logs in to RevenueCat with the student's id)"
    store_product = str(event.get("new_product_id") or event.get("product_id") or "")
    product = product_for(store_product)
    if product is None:
        return f"ignored: unknown product {store_product}"
    source = "apple" if event.get("store") == "APP_STORE" else "play"
    sandbox = event.get("environment") == "SANDBOX"
    amount = round(float(event.get("price_in_purchased_currency") or 0) * 100)

    if product.kind == "pack":
        if kind != "NON_RENEWING_PURCHASE":
            return f"ignored: {kind} for a pack"
        transaction = str(event.get("transaction_id") or event.get("id"))
        added = await add_credits(
            session, user_id=user_id, product=product, source=source, external_id=transaction
        )
        await record_purchase(
            session,
            user_id=user_id,
            provider=source,
            external_id=transaction,
            product_id=product.id,
            status="paid",
            amount_paise=amount,
            test=sandbox,
        )
        return "credits added" if added else "credits already added"

    external_id = play_external_id(user_id, product)
    expires = _from_ms(event.get("expiration_at_ms"))
    if kind in ("INITIAL_PURCHASE", "RENEWAL", "UNCANCELLATION", "PRODUCT_CHANGE", "SUBSCRIPTION_EXTENDED"):
        trial = event.get("period_type") == "TRIAL"
        await upsert_subscription(
            session,
            user_id=user_id,
            product=product,
            source=source,
            external_id=external_id,
            status="trialing" if trial else "active",
            renews_at=expires,
            trial_ends_at=expires if trial else None,
            store_product_id=store_product,
        )
        if kind in ("INITIAL_PURCHASE", "RENEWAL"):
            transaction = str(event.get("transaction_id") or event.get("id"))
            await record_purchase(
                session,
                user_id=user_id,
                provider=source,
                external_id=transaction,
                product_id=product.id,
                status="trial" if trial else "paid",
                amount_paise=0 if trial else amount,
                test=sandbox,
            )
        return f"{product.plan} {'trial' if trial else 'active'}"
    if kind == "CANCELLATION":
        refunded = event.get("cancel_reason") == "CUSTOMER_SUPPORT"
        row = await set_status(session, source, external_id, "expired" if refunded else "cancelled", expires)
        return "cancelled" if row else "ignored: no such subscription"
    if kind == "EXPIRATION":
        row = await set_status(session, source, external_id, "expired", expires)
        return "expired" if row else "ignored: no such subscription"
    if kind == "BILLING_ISSUE":
        grace = _from_ms(event.get("grace_period_expiration_at_ms"))
        row = await set_status(session, source, external_id, "active", grace) if grace else None
        return "billing issue (grace period)" if row else "billing issue"
    return f"ignored: {kind}"


async def sync_revenuecat(session: AsyncSession, user_id: int, subscriber: dict[str, Any]) -> list[str]:
    """Bring this student's Play purchases up to date from RevenueCat's API (right after a purchase)."""
    now = utcnow()
    done: list[str] = []
    for store_product, item in (subscriber.get("subscriptions") or {}).items():
        product = product_for(store_product)
        if product is None or product.kind != "subscription":
            continue
        source = "apple" if item.get("store") == "app_store" else "play"
        expires = _from_iso(item.get("expires_date"))
        trial = item.get("period_type") == "trial"
        if item.get("refunded_at") or (expires is not None and expires <= now):
            status = "expired"
        elif item.get("unsubscribe_detected_at"):
            status = "cancelled"
        else:
            status = "trialing" if trial else "active"
        await upsert_subscription(
            session,
            user_id=user_id,
            product=product,
            source=source,
            external_id=play_external_id(user_id, product),
            status=status,
            renews_at=expires,
            trial_ends_at=expires if trial else None,
            store_product_id=store_product,
        )
        done.append(f"{product.plan} {status}")
    for store_product, items in (subscriber.get("non_subscriptions") or {}).items():
        product = product_for(store_product)
        if product is None or product.kind != "pack":
            continue
        for item in items:
            source = "apple" if item.get("store") == "app_store" else "play"
            transaction = str(item.get("store_transaction_id") or item.get("id"))
            if await add_credits(
                session, user_id=user_id, product=product, source=source, external_id=transaction
            ):
                done.append(f"{product.credit} +{product.quantity}")
    return done


# ---------- Razorpay (web and parents) ----------


def _entity(payload: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = (payload.get("payload", {}).get(name) or {}).get("entity") or {}
    return found


async def apply_razorpay(session: AsyncSession, payload: dict[str, Any]) -> str:
    """Apply one Razorpay webhook. Each subscription, order and link has `user_id` and `product` notes."""
    event = str(payload.get("event", ""))
    payment = _entity(payload, "payment")
    if event.startswith("subscription."):
        sub = _entity(payload, "subscription")
        notes = sub.get("notes") or {}
        user_id, product = user_id_of(notes.get("user_id")), PRODUCTS.get(str(notes.get("product", "")))
        if user_id is None or product is None or product.kind != "subscription":
            return "ignored: subscription without SYM notes"
        sub_id = str(sub["id"])
        parent = notes.get("parent") == "1"
        current_end = _from_s(sub.get("current_end"))
        start_at = _from_s(sub.get("start_at"))
        now = utcnow()
        if event == "subscription.authenticated":
            if start_at and start_at > now:  # the free trial: the first charge is at start_at
                await upsert_subscription(
                    session,
                    user_id=user_id,
                    product=product,
                    source="web",
                    external_id=sub_id,
                    status="trialing",
                    renews_at=start_at,
                    trial_ends_at=start_at,
                )
                await record_purchase(
                    session,
                    user_id=user_id,
                    provider="razorpay",
                    external_id=f"{sub_id}:trial",
                    product_id=product.id,
                    status="trial",
                    amount_paise=0,
                    paid_by_parent=parent,
                )
                return f"{product.plan} trial"
            return "authenticated"
        if event in ("subscription.activated", "subscription.charged", "subscription.resumed"):
            await upsert_subscription(
                session,
                user_id=user_id,
                product=product,
                source="web",
                external_id=sub_id,
                status="active",
                renews_at=current_end,
            )
            if event == "subscription.charged" and payment.get("id"):
                await record_purchase(
                    session,
                    user_id=user_id,
                    provider="razorpay",
                    external_id=str(payment["id"]),
                    product_id=product.id,
                    status="paid",
                    amount_paise=int(payment.get("amount") or 0),
                    paid_by_parent=parent,
                )
            return f"{product.plan} active"
        if event == "subscription.cancelled":
            still_on = current_end is not None and current_end > now
            await set_status(session, "web", sub_id, "cancelled" if still_on else "expired", current_end)
            return "cancelled"
        if event in ("subscription.completed", "subscription.halted", "subscription.expired"):
            await set_status(session, "web", sub_id, "expired")
            return "expired"
        return f"ignored: {event}"

    if event in ("payment_link.paid", "order.paid"):
        holder = _entity(payload, "payment_link" if event == "payment_link.paid" else "order")
        notes = holder.get("notes") or payment.get("notes") or {}
        user_id, product = user_id_of(notes.get("user_id")), PRODUCTS.get(str(notes.get("product", "")))
        if user_id is None or product is None or product.kind != "pack" or not payment.get("id"):
            return "ignored: payment without SYM notes"
        # payment_link.paid and order.paid both arrive for a link; the payment id makes it count once.
        added = await add_credits(
            session, user_id=user_id, product=product, source="web", external_id=str(payment["id"])
        )
        await record_purchase(
            session,
            user_id=user_id,
            provider="razorpay",
            external_id=str(payment["id"]),
            product_id=product.id,
            status="paid",
            amount_paise=int(payment.get("amount") or 0),
            paid_by_parent=notes.get("parent") == "1",
        )
        return "credits added" if added else "credits already added"
    return f"ignored: {event}"


# ---------- Admin grants (schools and promos) ----------


async def grant_plan(
    session: AsyncSession,
    *,
    user_id: int,
    plan: str,
    source: Literal["school", "promo"],
    ends_at: datetime | None,
    admin_id: uuid.UUID | None,
    note: str | None,
) -> Entitlement:
    row = Entitlement(
        user_id=user_id,
        plan=plan,
        status="active",
        source=source,
        renews_at=ends_at,
        granted_by=admin_id,
        note=note,
    )
    session.add(row)
    await session.flush()
    return row


def trial_reminder_due(now: datetime) -> tuple[datetime, datetime]:
    """Trials ending within the next 2 days get one reminder (C6e)."""
    return now, now + timedelta(days=2)
