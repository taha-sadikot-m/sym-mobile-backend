"""My Growth (spec 7): the 4-week plan with its daily tasks, and the monthly report card's coach note.

Skill scores aren't stored: they are worked out from the saved reports (`mobile.reports`) whenever they are
read, so they are always up to date after every attempt.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import MOBILE_SCHEMA, Base, utcnow


class GrowthPlan(Base):
    """One plan per student per Monday. A new week (or new answers) makes a new row; older ones are kept as
    'replaced' so last week's targets can be checked."""

    __tablename__ = "growth_plans"
    __table_args__ = (UniqueConstraint("user_id", "week_start"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    week_start: Mapped[date] = mapped_column(Date)  # a Monday (India time)
    # What it was built from: goals, upcoming event, minutes a day, comfort language.
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Weeks with focus skills and targets, the mode (regular or event), the event (see growth.planner).
    plan: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Chanakya's note about this week's change, in English and in the comfort language.
    message: Mapped[str] = mapped_column(Text, default="")
    message_comfort: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | replaced
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlanTask(Base):
    __tablename__ = "plan_tasks"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{MOBILE_SCHEMA}.growth_plans.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # {type, title, deep_link, minutes, skill}
    task: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReportCard(Base):
    """The coach's note for a month's report card, written once and kept (the PDF is made on the phone)."""

    __tablename__ = "report_cards"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)  # the 1st
    language: Mapped[str] = mapped_column(String(8), default="en")
    note: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # {en, comfort, by}
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
