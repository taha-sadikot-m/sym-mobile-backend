"""feedback reports

Revision ID: c6b634a536c4
Revises: 9a819d995524
Create Date: 2026-11-22 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c6b634a536c4"
down_revision: str | None = "9a819d995524"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reports",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("client_id", sa.String(length=80), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("ref_id", sa.String(length=100), nullable=True),
        sa.Column("reason_or_motion", sa.Text(), nullable=False),
        sa.Column("scores", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_speech", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("audio_ref", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reports")),
        sa.UniqueConstraint("user_id", "client_id", name=op.f("uq_reports_user_id_client_id")),
        schema="mobile",
    )
    op.create_index(
        "ix_reports_user_id_created_at",
        "reports",
        ["user_id", sa.literal_column("created_at DESC")],
        unique=False,
        schema="mobile",
    )
    op.create_index(
        op.f("ix_reports_user_id_source"), "reports", ["user_id", "source"], unique=False, schema="mobile"
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_reports_user_id_source"), table_name="reports", schema="mobile")
    op.drop_index("ix_reports_user_id_created_at", table_name="reports", schema="mobile")
    op.drop_table("reports", schema="mobile")
