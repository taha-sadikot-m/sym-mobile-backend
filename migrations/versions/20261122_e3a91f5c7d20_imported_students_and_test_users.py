"""imported students, invites and test users

Revision ID: e3a91f5c7d20
Revises: f2459ac14e02
Create Date: 2026-11-22 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e3a91f5c7d20"
down_revision: str | None = "f2459ac14e02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column("is_test", sa.Boolean(), server_default="false", nullable=False),
        schema="mobile",
    )
    op.create_table(
        "imported_students",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("student_id", sa.String(length=32), nullable=True),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("grade", sa.String(length=32), nullable=False),
        sa.Column("school", sa.String(length=160), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("mun_count", sa.Integer(), nullable=False),
        sa.Column("events", sa.Text(), nullable=False),
        sa.Column("profile_created_on", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("invite_count", sa.Integer(), nullable=False),
        sa.Column("last_invited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_id", sa.BigInteger(), nullable=True),
        sa.Column("is_test", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_imported_students")),
        sa.UniqueConstraint("student_id", name=op.f("uq_imported_students_student_id")),
        sa.UniqueConstraint("user_id", name=op.f("uq_imported_students_user_id")),
        schema="mobile",
    )
    op.create_index(
        "ix_imported_students_email_lower",
        "imported_students",
        [sa.literal_column("lower(email)")],
        unique=False,
        schema="mobile",
    )
    op.create_index("ix_imported_students_phone", "imported_students", ["phone"], unique=False, schema="mobile")
    op.create_index("ix_imported_students_status", "imported_students", ["status"], unique=False, schema="mobile")


def downgrade() -> None:
    op.drop_index("ix_imported_students_status", table_name="imported_students", schema="mobile")
    op.drop_index("ix_imported_students_phone", table_name="imported_students", schema="mobile")
    op.drop_index("ix_imported_students_email_lower", table_name="imported_students", schema="mobile")
    op.drop_table("imported_students", schema="mobile")
    op.drop_column("profiles", "is_test", schema="mobile")
