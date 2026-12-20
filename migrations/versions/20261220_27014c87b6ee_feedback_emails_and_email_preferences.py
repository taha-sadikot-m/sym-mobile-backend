"""feedback emails (v3.2 part 6): email preferences on profiles and the sent-emails log

Revision ID: 27014c87b6ee
Revises: 1daea1169051
Create Date: 2026-12-20 12:00:00.000000

Only the `mobile` schema is touched. Reports made before this migration are marked as handled, so the first run of
the email job doesn't email reports from before the feature.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "27014c87b6ee"
down_revision: str | None = "1daea1169051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column("email_reports", sa.Boolean(), server_default="true", nullable=False),
        schema="mobile",
    )
    op.add_column(
        "profiles",
        sa.Column("parent_summary", sa.Boolean(), server_default="false", nullable=False),
        schema="mobile",
    )
    op.create_table(
        "sent_emails",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("ref", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sent_emails")),
        sa.UniqueConstraint("user_id", "kind", "ref", name=op.f("uq_sent_emails_user_id_kind_ref")),
        schema="mobile",
    )
    op.create_index("ix_sent_emails_created_at", "sent_emails", ["created_at"], schema="mobile")
    op.execute(
        "INSERT INTO mobile.sent_emails (id, user_id, kind, ref, status, detail, created_at) "
        "SELECT gen_random_uuid(), user_id, 'feedback_report', id::text, 'skipped', 'before_launch', now() "
        "FROM mobile.reports WHERE created_at > now() - interval '3 days'"
    )


def downgrade() -> None:
    op.drop_index("ix_sent_emails_created_at", table_name="sent_emails", schema="mobile")
    op.drop_table("sent_emails", schema="mobile")
    op.drop_column("profiles", "parent_summary", schema="mobile")
    op.drop_column("profiles", "email_reports", schema="mobile")
