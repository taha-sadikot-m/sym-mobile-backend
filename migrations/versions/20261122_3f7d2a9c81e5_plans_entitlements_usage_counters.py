"""plans: entitlements, usage counters (replacing usage_daily), unlocks, credits, purchases, payment events

Revision ID: 3f7d2a9c81e5
Revises: c6b634a536c4
Create Date: 2026-11-22 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3f7d2a9c81e5"
down_revision: str | None = "c6b634a536c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "entitlements",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("plan", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=120), nullable=True),
        sa.Column("product_id", sa.String(length=80), nullable=True),
        sa.Column("renews_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("granted_by", sa.UUID(), nullable=True),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_entitlements")),
        schema="mobile",
    )
    op.create_index(op.f("ix_entitlements_user_id"), "entitlements", ["user_id"], schema="mobile")
    op.create_index(
        "uq_entitlements_source_external_id",
        "entitlements",
        ["source", "external_id"],
        unique=True,
        schema="mobile",
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )

    op.create_table(
        "usage_counters",
        sa.Column("user_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("counter", sa.String(length=32), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("user_id", "counter", "period_start", name=op.f("pk_usage_counters")),
        schema="mobile",
    )
    # Today's free-limit counts carry over, so nobody gets a fresh allowance mid-day from the deploy.
    op.execute(
        "INSERT INTO mobile.usage_counters (user_id, counter, period_start, used) "
        "SELECT user_id, 'chanakya_tries_day', day, scored_attempts FROM mobile.usage_daily "
        "WHERE scored_attempts > 0 "
        "UNION ALL "
        "SELECT user_id, 'chanakya_chat_day', day, chat_messages FROM mobile.usage_daily WHERE chat_messages > 0"
    )
    op.drop_table("usage_daily", schema="mobile")

    op.create_table(
        "usage_unlocks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("feature", sa.String(length=32), nullable=False),
        sa.Column("ref", sa.String(length=100), nullable=False),
        sa.Column("via", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usage_unlocks")),
        sa.UniqueConstraint("user_id", "feature", "ref", name=op.f("uq_usage_unlocks_user_id_feature_ref")),
        schema="mobile",
    )

    op.create_table(
        "plan_credits",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("used", sa.Integer(), server_default="0", nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=120), nullable=True),
        sa.Column("product_id", sa.String(length=80), nullable=True),
        sa.Column("granted_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plan_credits")),
        schema="mobile",
    )
    op.create_index(op.f("ix_plan_credits_user_id"), "plan_credits", ["user_id"], schema="mobile")
    op.create_index(
        "uq_plan_credits_source_external_id",
        "plan_credits",
        ["source", "external_id"],
        unique=True,
        schema="mobile",
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )

    op.create_table(
        "purchases",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=120), nullable=False),
        sa.Column("product_id", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("paid_by_parent", sa.Boolean(), nullable=False),
        sa.Column("test", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_purchases")),
        sa.UniqueConstraint("provider", "external_id", name=op.f("uq_purchases_provider_external_id")),
        schema="mobile",
    )
    op.create_index(op.f("ix_purchases_user_id"), "purchases", ["user_id"], schema="mobile")
    op.create_index(op.f("ix_purchases_created_at"), "purchases", ["created_at"], schema="mobile")

    op.create_table(
        "payment_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("event_id", sa.String(length=120), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_events")),
        sa.UniqueConstraint("provider", "event_id", name=op.f("uq_payment_events_provider_event_id")),
        schema="mobile",
    )


def downgrade() -> None:
    op.drop_table("payment_events", schema="mobile")
    op.drop_index(op.f("ix_purchases_created_at"), table_name="purchases", schema="mobile")
    op.drop_index(op.f("ix_purchases_user_id"), table_name="purchases", schema="mobile")
    op.drop_table("purchases", schema="mobile")
    op.drop_index("uq_plan_credits_source_external_id", table_name="plan_credits", schema="mobile")
    op.drop_index(op.f("ix_plan_credits_user_id"), table_name="plan_credits", schema="mobile")
    op.drop_table("plan_credits", schema="mobile")
    op.drop_table("usage_unlocks", schema="mobile")
    op.create_table(
        "usage_daily",
        sa.Column("user_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("scored_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("chat_messages", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("user_id", "day", name=op.f("pk_usage_daily")),
        schema="mobile",
    )
    op.execute(
        "INSERT INTO mobile.usage_daily (user_id, day, scored_attempts, chat_messages) "
        "SELECT user_id, period_start, "
        "COALESCE(SUM(used) FILTER (WHERE counter = 'chanakya_tries_day'), 0), "
        "COALESCE(SUM(used) FILTER (WHERE counter = 'chanakya_chat_day'), 0) "
        "FROM mobile.usage_counters WHERE counter IN ('chanakya_tries_day', 'chanakya_chat_day') "
        "GROUP BY user_id, period_start"
    )
    op.drop_table("usage_counters", schema="mobile")
    op.drop_index("uq_entitlements_source_external_id", table_name="entitlements", schema="mobile")
    op.drop_index(op.f("ix_entitlements_user_id"), table_name="entitlements", schema="mobile")
    op.drop_table("entitlements", schema="mobile")
