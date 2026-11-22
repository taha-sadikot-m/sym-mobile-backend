"""Every feedback report a student was shown (Chanakya, Academy, debates, MUN, translate), kept against their
account so My Growth shows the same history and trends on every phone."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow

REPORT_SOURCES = ("chanakya", "debate", "debate_ai", "mun", "academy", "translate")


class FeedbackReport(Base):
    __tablename__ = "reports"
    __table_args__ = (
        # The phone's own id for the report, so an offline upload retried twice is stored once.
        UniqueConstraint("user_id", "client_id"),
        Index("ix_reports_user_id_source", "user_id", "source"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger)
    client_id: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = mapped_column(String(16))  # one of REPORT_SOURCES
    # What it belongs to: a MUN run, a debate, a live challenge, an Academy day.
    ref_id: Mapped[str | None] = mapped_column(String(100))
    reason_or_motion: Mapped[str] = mapped_column(Text, default="")
    # Flat numbers only, e.g. {"overall": 71, "confidence": 64, "fillers": 3} (app.modules.reports.skills).
    scores: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    model_speech: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    audio_ref: Mapped[str | None] = mapped_column(String(500))
    # When the report was made (on the phone, possibly offline), not when it reached the server.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# History is read newest first, per student.
Index("ix_reports_user_id_created_at", FeedbackReport.user_id, FeedbackReport.created_at.desc())
