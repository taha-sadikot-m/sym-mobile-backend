"""study guide library (pgvector) and research packs

Revision ID: 04df99d164b9
Revises: c6b634a536c4
Create Date: 2026-11-22 18:00:00.000000

Needs the pgvector extension. Neon has it (the database owner may create it); locally the docker-compose
image is pgvector/pgvector. The extension is created in the default schema, like Neon's guide does; it adds
a column type and operators, and touches no website table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "04df99d164b9"
down_revision: str | None = "c6b634a536c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "guides",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("source_url", sa.String(length=1000), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("conference", sa.String(length=200), nullable=False),
        sa.Column("committee", sa.String(length=160), nullable=False),
        sa.Column("committee_slug", sa.String(length=64), nullable=True),
        sa.Column("agenda", sa.String(length=300), nullable=False),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("licence", sa.String(length=200), nullable=False),
        sa.Column("can_show_text", sa.Boolean(), nullable=False),
        sa.Column("tags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("excerpt", sa.Text(), nullable=False),
        sa.Column("file_name", sa.String(length=200), nullable=True),
        sa.Column("uploaded_by_admin", sa.UUID(), nullable=True),
        sa.Column("owner_user_id", sa.BigInteger(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["uploaded_by_admin"],
            ["mobile.admin_users.id"],
            name=op.f("fk_guides_uploaded_by_admin_admin_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guides")),
        schema="mobile",
    )
    op.create_index(op.f("ix_guides_committee_slug"), "guides", ["committee_slug"], unique=False, schema="mobile")
    op.create_index(op.f("ix_guides_owner_user_id"), "guides", ["owner_user_id"], unique=False, schema="mobile")
    op.create_table(
        "guide_sections",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("guide_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(length=300), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["guide_id"], ["mobile.guides.id"], name=op.f("fk_guide_sections_guide_id_guides"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guide_sections")),
        schema="mobile",
    )
    op.execute("ALTER TABLE mobile.guide_sections ADD COLUMN embedding vector(768)")
    op.create_index(
        op.f("ix_guide_sections_guide_id"), "guide_sections", ["guide_id"], unique=False, schema="mobile"
    )
    op.create_table(
        "research_packs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("cache_key", sa.String(length=64), nullable=False),
        sa.Column("committee", sa.String(length=160), nullable=False),
        sa.Column("agenda", sa.String(length=300), nullable=False),
        sa.Column("country", sa.String(length=120), nullable=False),
        sa.Column("guide_id", sa.UUID(), nullable=True),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("summaries", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["guide_id"], ["mobile.guides.id"], name=op.f("fk_research_packs_guide_id_guides"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_research_packs")),
        sa.UniqueConstraint("cache_key", name=op.f("uq_research_packs_cache_key")),
        schema="mobile",
    )
    op.create_index(
        op.f("ix_research_packs_generated_at"), "research_packs", ["generated_at"], unique=False, schema="mobile"
    )
    op.create_table(
        "research_pack_views",
        sa.Column("user_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("pack_id", sa.UUID(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["pack_id"],
            ["mobile.research_packs.id"],
            name=op.f("fk_research_pack_views_pack_id_research_packs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "pack_id", name=op.f("pk_research_pack_views")),
        schema="mobile",
    )


def downgrade() -> None:
    op.drop_table("research_pack_views", schema="mobile")
    op.drop_index(op.f("ix_research_packs_generated_at"), table_name="research_packs", schema="mobile")
    op.drop_table("research_packs", schema="mobile")
    op.drop_index(op.f("ix_guide_sections_guide_id"), table_name="guide_sections", schema="mobile")
    op.drop_table("guide_sections", schema="mobile")
    op.drop_index(op.f("ix_guides_owner_user_id"), table_name="guides", schema="mobile")
    op.drop_index(op.f("ix_guides_committee_slug"), table_name="guides", schema="mobile")
    op.drop_table("guides", schema="mobile")
    # The vector extension stays: other schemas may use it, and dropping it needs more rights than creating.
