"""membership lists, conference matrices, country codes and committee roles

Revision ID: d41f7a2c9b10
Revises: e3a91f5c7d20
Create Date: 2026-11-22 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d41f7a2c9b10"
down_revision: str | None = "e3a91f5c7d20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "membership_lists",
        sa.Column("slug", sa.String(length=32), nullable=False),
        sa.Column("abbr", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("members", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source_url", sa.String(length=500), nullable=False),
        sa.Column("last_checked", sa.Date(), nullable=False),
        sa.Column("needs_check", sa.Boolean(), nullable=False),
        sa.Column("changes_yearly", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["mobile.admin_users.id"],
            name=op.f("fk_membership_lists_updated_by_admin_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("slug", name=op.f("pk_membership_lists")),
        schema="mobile",
    )
    op.create_table(
        "conference_matrices",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("slug", sa.String(length=96), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("filename", sa.String(length=200), nullable=False),
        sa.Column("rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unmatched", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("uploaded_by", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["mobile.admin_users.id"],
            name=op.f("fk_conference_matrices_uploaded_by_admin_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conference_matrices")),
        sa.UniqueConstraint("slug", name=op.f("uq_conference_matrices_slug")),
        schema="mobile",
    )
    op.add_column("countries", sa.Column("iso3", sa.String(length=3), nullable=True), schema="mobile")
    op.add_column(
        "countries",
        sa.Column(
            "aliases", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"
        ),
        schema="mobile",
    )
    op.alter_column("countries", "aliases", server_default=None, schema="mobile")
    op.add_column(
        "committees", sa.Column("membership_list", sa.String(length=32), nullable=True), schema="mobile"
    )
    op.add_column(
        "committees",
        sa.Column("roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
        schema="mobile",
    )
    op.alter_column("committees", "roles", server_default=None, schema="mobile")
    op.create_foreign_key(
        op.f("fk_committees_membership_list_membership_lists"),
        "committees",
        "membership_lists",
        ["membership_list"],
        ["slug"],
        source_schema="mobile",
        referent_schema="mobile",
        onupdate="CASCADE",
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_committees_membership_list_membership_lists"), "committees", schema="mobile", type_="foreignkey"
    )
    op.execute("UPDATE mobile.committees SET seat_rule = 'all_un_members' WHERE seat_rule = 'list'")
    op.drop_column("committees", "roles", schema="mobile")
    op.drop_column("committees", "membership_list", schema="mobile")
    op.drop_column("countries", "aliases", schema="mobile")
    op.drop_column("countries", "iso3", schema="mobile")
    op.drop_table("conference_matrices", schema="mobile")
    op.drop_table("membership_lists", schema="mobile")
