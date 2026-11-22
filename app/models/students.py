"""Students SYM already knows from its MUN events (founder C12), loaded from a spreadsheet before they have an
app login.

An imported student is not a website account: nothing is written to the web's `users` table until the person
signs up from their invite. `user_id` is filled in then (or at import, when the email already has an account).
"""

import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import BigInteger, Boolean, Date, DateTime, Index, Integer, String, Text, func, literal_column
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamped


class InviteStatus(StrEnum):
    INVITE_PENDING = "invite_pending"  # imported, never invited
    INVITED = "invited"  # invite sent (to the parent for under-18s)
    CONSENT_PENDING = "consent_pending"  # signed up and confirmed the email; waiting for a parent's consent
    ACTIVE = "active"  # has a working app account
    DECLINED = "declined"  # said no or never answered: contact details deleted, only the count is kept


class ImportedStudent(Timestamped, Base):
    __tablename__ = "imported_students"
    __table_args__ = (
        Index("ix_imported_students_email_lower", func.lower(literal_column("email"))),
        Index("ix_imported_students_phone", "phone"),
        Index("ix_imported_students_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # SYM's own reference from the spreadsheet (SYM-0001…); emptied when a declined record is anonymised.
    student_id: Mapped[str | None] = mapped_column(String(32), unique=True)
    full_name: Mapped[str] = mapped_column(String(160), default="")
    grade: Mapped[str] = mapped_column(String(32), default="")
    school: Mapped[str] = mapped_column(String(160), default="")
    # The family's contact as SYM has it (for under-18s, treated as the parent's).
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(20))  # digits only, Indian numbers without +91
    # SYM MUN history, shown on the profile ("2 MUNs with SYM"); never app activity.
    mun_count: Mapped[int] = mapped_column(Integer, default=0)
    events: Mapped[str] = mapped_column(Text, default="")
    profile_created_on: Mapped[date | None] = mapped_column(Date)
    status: Mapped[InviteStatus] = mapped_column(String(16), default=InviteStatus.INVITE_PENDING)
    invite_count: Mapped[int] = mapped_column(Integer, default=0)
    last_invited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The app account, once the student signs up from the invite (public.users.id, no foreign key).
    user_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
