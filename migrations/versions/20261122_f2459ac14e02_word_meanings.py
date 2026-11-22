"""word meanings (Chanakya word help cache)

Revision ID: f2459ac14e02
Revises: c6b634a536c4
Create Date: 2026-11-22 15:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2459ac14e02"
down_revision: str | None = "c6b634a536c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "word_meanings",
        sa.Column("word", sa.String(length=40), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("meaning", sa.Text(), nullable=False),
        sa.Column("example", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("word", "language", name=op.f("pk_word_meanings")),
        schema="mobile",
    )


def downgrade() -> None:
    op.drop_table("word_meanings", schema="mobile")
