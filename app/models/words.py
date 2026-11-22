"""Word help (spec 3b-2): one English word's meaning in a comfort language, asked once and then served from
here (the same for every student, so it holds no personal data)."""

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class WordMeaning(Base):
    __tablename__ = "word_meanings"

    word: Mapped[str] = mapped_column(String(40), primary_key=True)  # lower case
    language: Mapped[str] = mapped_column(String(8), primary_key=True)  # app.ai.comfort
    meaning: Mapped[str] = mapped_column(Text)
    example: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
