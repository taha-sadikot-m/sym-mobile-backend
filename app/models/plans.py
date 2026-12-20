"""Plans, limits and payments (founder C6): what each student may use, has used, and paid for.

- `entitlements`: one row per plan a student holds (a Play or web subscription, a school seat, a promo grant).
- `usage_counters`: per-period counters (Chanakya tries today, MUN sessions this month, Pro feedbacks ever).
  This replaced the old `usage_daily` table; the daily free limits now live here too.
- `usage_unlocks`: "this debate's Pro feedback / this MUN session was already counted", so a retry or a
  reopened screen never counts twice.
- `plan_credits`: one-time packs (MUN 3-pack, Pro feedback 5-pack), used oldest first.
- `purchases`: the purchase history shown on the Plans screen and the admin console.
- `payment_events`: every webhook we processed, so a provider's retry is applied once.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamped, utcnow

PLANS = ("free", "chanakya", "mun", "bundle")
SOURCES = ("play", "apple", "web", "school", "promo")
# active: paid or granted · trialing: in the free trial · cancelled: won't renew, still on until renews_at ·
# expired: over (or revoked)
ENTITLEMENT_STATUSES = ("active", "trialing", "cancelled", "expired")
# The suffix is the period: _day, _week (from Monday), _month, _lifetime. Retired names stay in the table
# until the clean-up removes them (chanakya_tries_day is still the fair-use counter on Chanakya Unlimited).
COUNTERS = (
    "chanakya_tries_day",
    "chanakya_tries_week",
    "chanakya_chat_day",
    "model_speech_day",
    "mun_sessions_month",
    "mun_single_lifetime",
    "debate_pro_feedback_day",
    "debate_ai_lifetime",
)
CREDIT_KINDS = ("mun_session", "pro_feedback")


class Entitlement(Timestamped, Base):
    __tablename__ = "entitlements"
    __table_args__ = (
        # A store subscription or web subscription is one row, however many webhooks mention it.
        Index(
            "uq_entitlements_source_external_id",
            "source",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    plan: Mapped[str] = mapped_column(String(16))  # one of PLANS (never "free": free is the absence of a row)
    status: Mapped[str] = mapped_column(String(16))  # one of ENTITLEMENT_STATUSES
    source: Mapped[str] = mapped_column(String(16))  # one of SOURCES
    # The provider's id: Play's original transaction id, Razorpay's subscription id. None for school/promo.
    external_id: Mapped[str | None] = mapped_column(String(120))
    product_id: Mapped[str | None] = mapped_column(String(80))
    # When the current period ends (renews, or ends if cancelled). None = no end (e.g. a school year not set).
    renews_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trial_reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # admin, for school/promo
    note: Mapped[str | None] = mapped_column(String(300))


class UsageCounter(Base):
    __tablename__ = "usage_counters"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    counter: Mapped[str] = mapped_column(String(32), primary_key=True)  # one of COUNTERS
    # The India day, the first of the India month, or 2000-01-01 for all-time counters.
    period_start: Mapped[date] = mapped_column(Date, primary_key=True)
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class UsageUnlock(Base):
    __tablename__ = "usage_unlocks"
    __table_args__ = (UniqueConstraint("user_id", "feature", "ref"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger)
    feature: Mapped[str] = mapped_column(String(32))
    ref: Mapped[str] = mapped_column(String(100))  # a debate id, a MUN run id
    via: Mapped[str] = mapped_column(String(16))  # free / plan / launch_offer / pack
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlanCredit(Base):
    __tablename__ = "plan_credits"
    __table_args__ = (
        Index(
            "uq_plan_credits_source_external_id",
            "source",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # one of CREDIT_KINDS
    quantity: Mapped[int] = mapped_column(Integer)
    used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str | None] = mapped_column(
        String(120)
    )  # the payment, so a retried webhook adds once
    product_id: Mapped[str | None] = mapped_column(String(80))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Purchase(Base):
    __tablename__ = "purchases"
    __table_args__ = (UniqueConstraint("provider", "external_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    provider: Mapped[str] = mapped_column(String(16))  # play / apple / razorpay
    external_id: Mapped[str] = mapped_column(String(120))  # transaction / payment / link id
    product_id: Mapped[str] = mapped_column(String(80))
    # paid · trial (a free trial started) · link_sent (a parent was emailed a payment link) · refunded
    status: Mapped[str] = mapped_column(String(16))
    amount_paise: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    paid_by_parent: Mapped[bool] = mapped_column(Boolean, default=False)
    test: Mapped[bool] = mapped_column(Boolean, default=False)  # a sandbox purchase (excluded from revenue)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    __table_args__ = (UniqueConstraint("provider", "event_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(16))
    event_id: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    outcome: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
