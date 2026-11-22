"""The study-guide library (founder C10): MUN study guides and UN documents, split into searchable sections.

Library guides are added in the admin console (or `scripts/add_guide.py`) and shared by every student.
A student's own conference guide (`owner_user_id` set) is private to them, used only for their sessions,
and deleted after 30 days or with their account.

Copyright: a guide with `can_show_text` false (a conference's background guide) is reference material only:
its text helps write topics and questions but is never sent to the app; students see its title and link.
SYM's own guides and UN documents may be shown.

Research packs (spec 5a-5) are cached here for 30 days per committee, agenda and country, and each
student's opened packs are their "My research" list in Resources.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import expression
from sqlalchemy.types import UserDefinedType

from app.models.base import Base, Timestamped, utcnow

EMBEDDING_DIMENSIONS = 768
# sym: SYM's own; un: UN documents and pages; trusted: other open, trusted sources (e.g. IDMC);
# conference: a conference's background guide (reference only unless its licence allows);
# student: a student's own upload.
GUIDE_KINDS = ("sym", "un", "trusted", "conference", "student")
GUIDE_KINDS_LIBRARY = GUIDE_KINDS[:4]


class Vector(UserDefinedType[list[float]]):
    """pgvector's `vector(n)`, sent and read as text ('[0.1,0.2,…]') so no extra driver package is needed."""

    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        self.dimensions = dimensions

    def get_col_spec(self, **_: Any) -> str:
        return f"VECTOR({self.dimensions})"

    def bind_expression(self, bindvalue: Any) -> Any:
        # The driver sends text; Postgres turns it into a vector.
        return expression.cast(expression.cast(bindvalue, Text), self)

    def bind_processor(self, dialect: Any) -> Any:
        def process(value: list[float] | None) -> str | None:
            return None if value is None else "[" + ",".join(repr(float(item)) for item in value) + "]"

        return process

    def column_expression(self, column: Any) -> Any:
        return expression.cast(column, Text)

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        def process(value: str | None) -> list[float] | None:
            return None if value is None else [float(item) for item in value.strip("[]").split(",") if item]

        return process

    class comparator_factory(UserDefinedType.Comparator[list[float]]):
        def cosine_distance(self, other: list[float]) -> Any:
            return self.op("<=>", return_type=Float)(other)


class Guide(Base, Timestamped):
    __tablename__ = "guides"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(300))
    # The original's address. Students always get this link, never a reference-only guide's text.
    source_url: Mapped[str | None] = mapped_column(String(1000))
    kind: Mapped[str] = mapped_column(String(16))  # one of GUIDE_KINDS
    conference: Mapped[str] = mapped_column(String(200), default="")
    committee: Mapped[str] = mapped_column(String(160), default="")  # e.g. "UN General Assembly"
    committee_slug: Mapped[str | None] = mapped_column(String(64), index=True)  # the catalogue's, e.g. "unga"
    agenda: Mapped[str] = mapped_column(String(300), default="")
    year: Mapped[int | None] = mapped_column(Integer)
    licence: Mapped[str] = mapped_column(String(200), default="")
    can_show_text: Mapped[bool] = mapped_column(Boolean, default=False)
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # A short summary or quoted passage for web sources stored without their full text.
    excerpt: Mapped[str] = mapped_column(Text, default="")
    file_name: Mapped[str | None] = mapped_column(String(200))
    uploaded_by_admin: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("admin_users.id", ondelete="SET NULL")
    )
    # Set for a student's own guide: private to them, deleted with their account or when it expires.
    owner_user_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GuideSection(Base):
    __tablename__ = "guide_sections"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    guide_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("guides.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text)
    # Null until embedded (no key when it was added); search then falls back to keywords for it.
    # No approximate index: the library is small enough for an exact scan, which also never misses a
    # student's own guide among the shared ones. Add an HNSW index once it grows past ~50k sections.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS), deferred=True)


class ResearchPack(Base):
    __tablename__ = "research_packs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # sha256 of the normalised committee, agenda, country and (for a student's guide) guide id.
    cache_key: Mapped[str] = mapped_column(String(64), unique=True)
    committee: Mapped[str] = mapped_column(String(160))
    agenda: Mapped[str] = mapped_column(String(300))
    country: Mapped[str] = mapped_column(String(120))
    guide_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("guides.id", ondelete="CASCADE"))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    # {"ta": {"background": …, "key_facts": […]}}: the "Read in Tamil / Hindi" summaries, made on request.
    summaries: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # When the content was written; it is rewritten when older than 30 days.
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ResearchPackView(Base):
    """A pack a student opened: their "My research" list."""

    __tablename__ = "research_pack_views"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    pack_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("research_packs.id", ondelete="CASCADE"), primary_key=True
    )
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
