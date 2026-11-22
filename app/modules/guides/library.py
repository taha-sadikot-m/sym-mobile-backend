"""Adding guides to the library: text from a PDF, split into sections, embedded for search.

Used by the admin console, the student's own-guide upload and `scripts/add_guide.py`. PDF text comes from
pypdf (pure Python, no system libraries, so it runs on the serverless host). Scanned PDFs without a text
layer give no text and are refused with a clear message.

Embedding needs the Gemini key. Without it (or when Gemini fails) the guide is still stored; its sections
are found by keyword search until "Embed now" in the admin console fills them in.
"""

import io
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import embeddings
from app.ai.gemini import AiUnavailable
from app.models import Guide, GuideSection

log = logging.getLogger("sym.guides")

MAX_PAGES = 400
MAX_TEXT_CHARS = 1_500_000
MAX_SECTIONS = 300
TARGET_CHARS = 1200  # about 300 tokens a section: big enough for context, small enough to be specific
MAX_SECTION_CHARS = 1800
MIN_SECTION_CHARS = 80


class GuideFileError(ValueError):
    """The file couldn't be read as a guide; the message is shown to whoever uploaded it."""


def pdf_text(raw: bytes) -> tuple[str, str | None]:
    """The text of a PDF and its title from the file's metadata (if any)."""
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted and not reader.decrypt(""):
            raise GuideFileError("That PDF is password-protected. Upload a copy without a password.")
        pages = []
        for page in reader.pages[:MAX_PAGES]:
            pages.append(page.extract_text() or "")
        title = (reader.metadata.title if reader.metadata else None) or None
    except GuideFileError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as error:
        raise GuideFileError("That file couldn’t be read as a PDF.") from error
    text = "\n\n".join(pages)
    if len(re.sub(r"\s", "", text)) < 200:
        raise GuideFileError(
            "No text could be read from that PDF. It may be a scan; upload a PDF with selectable text."
        )
    return text[:MAX_TEXT_CHARS], (title.strip()[:300] if isinstance(title, str) and title.strip() else None)


# ---------- Splitting ----------

_NUMBERED = re.compile(r"^(\d+(\.\d+)*\.?|[IVXLC]+\.|[A-Z]\.|Section \d+|Part [A-Z0-9]+)\s+\S", re.IGNORECASE)


def _is_heading(paragraph: str) -> bool:
    line = paragraph.strip()
    if "\n" in line or not 3 <= len(line) <= 90 or line.endswith((".", ",", ";")):
        return False
    words = line.split()
    if len(words) > 12:
        return False
    if line.endswith(":") or _NUMBERED.match(line) or line.isupper():
        return True
    capitalised = sum(1 for word in words if word[:1].isupper() or not word[:1].isalpha())
    return capitalised / len(words) >= 0.7


def _paragraphs(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("­", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # words hyphenated across lines
    text = re.sub(r"[ \t\f\v]+", " ", text)
    blocks = [block for block in re.split(r"\n\s*\n", text) if block.strip()]
    paragraphs: list[str] = []
    for block in blocks:
        # PDF text often breaks every line; join lines that don't end a sentence (but keep heading lines).
        current = ""
        for line in (line.strip() for line in block.split("\n")):
            if not line:
                continue
            if not current:
                current = line
            elif _is_heading(current) or (_is_heading(line) and current.endswith((".", "?", "!", ":"))):
                paragraphs.append(current)
                current = line
            elif current.endswith((".", "?", "!")) and len(current) > 300:
                paragraphs.append(current)
                current = line
            else:
                current = f"{current} {line}"
        if current:
            paragraphs.append(current)
    return paragraphs


def _sentences(paragraph: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+", paragraph) if part]


def split_sections(text: str) -> list[tuple[str, str]]:
    """(heading, text) sections of about 1,200 characters, starting a new one at each heading."""
    sections: list[tuple[str, str]] = []
    heading = ""
    buffer: list[str] = []

    def flush() -> None:
        body = " ".join(buffer).strip()
        if body:
            sections.append((heading[:300], body))
        buffer.clear()

    for paragraph in _paragraphs(text):
        if _is_heading(paragraph):
            flush()
            heading = paragraph.rstrip(":").strip()
            continue
        pieces = [paragraph] if len(paragraph) <= MAX_SECTION_CHARS else _sentences(paragraph)
        for piece in pieces:
            if buffer and len(" ".join(buffer)) + len(piece) > TARGET_CHARS:
                flush()
            buffer.append(piece[:MAX_SECTION_CHARS])
    flush()
    kept = [section for section in sections if len(section[1]) >= MIN_SECTION_CHARS] or sections[:1]
    return kept[:MAX_SECTIONS]


# ---------- Storing ----------


@dataclass
class GuideInput:
    title: str
    kind: str
    source_url: str | None = None
    conference: str = ""
    committee: str = ""
    committee_slug: str | None = None
    agenda: str = ""
    year: int | None = None
    licence: str = ""
    can_show_text: bool = False
    tags: list[str] = field(default_factory=list)
    excerpt: str = ""
    file_name: str | None = None
    uploaded_by_admin: uuid.UUID | None = None
    owner_user_id: int | None = None
    expires_at: datetime | None = None


def _embedding_text(guide: Guide, section: GuideSection) -> str:
    # The guide's committee and agenda go in too, so a section about "funding" matches the right agenda.
    context = " · ".join(part for part in (guide.title, guide.committee, guide.agenda) if part)
    return f"{context}\n{section.heading}\n{section.text}".strip()


async def embed_sections(sections: list[tuple[Guide, GuideSection]], *, user_id: int | None = None) -> int:
    """Fill in embeddings; returns how many were embedded (0 when Gemini isn't available)."""
    if not sections:
        return 0
    try:
        vectors = await embeddings.embed(
            [_embedding_text(guide, section) for guide, section in sections],
            purpose="document",
            feature="guides.embed",
            user_id=user_id,
        )
    except AiUnavailable as error:
        log.warning("Guide sections stored without embeddings: %s", error)
        return 0
    for (_, section), vector in zip(sections, vectors, strict=True):
        section.embedding = vector
    return len(vectors)


async def add_guide(
    session: AsyncSession, data: GuideInput, text: str, *, embed: bool = True
) -> tuple[Guide, int, int]:
    """Store a guide and its sections (flushed, not committed). Returns (guide, sections, embedded).

    A web source stored as title + link + excerpt (no full text) gets one section from its excerpt.
    """
    guide = Guide(
        title=data.title.strip()[:300],
        kind=data.kind,
        source_url=(data.source_url or "").strip() or None,
        conference=data.conference.strip(),
        committee=data.committee.strip(),
        committee_slug=(data.committee_slug or "").strip().lower() or None,
        agenda=data.agenda.strip(),
        year=data.year,
        licence=data.licence.strip(),
        can_show_text=data.can_show_text,
        tags=sorted({tag.strip().lower() for tag in data.tags if tag.strip()}),
        excerpt=data.excerpt.strip(),
        file_name=data.file_name,
        uploaded_by_admin=data.uploaded_by_admin,
        owner_user_id=data.owner_user_id,
        expires_at=data.expires_at,
    )
    session.add(guide)
    await session.flush()
    parts = split_sections(text) if text.strip() else []
    if not parts and guide.excerpt:
        parts = [(guide.title, guide.excerpt)]
    if not parts:
        raise GuideFileError("Add the guide’s text (or an excerpt for a web source).")
    sections = [
        GuideSection(guide_id=guide.id, position=index, heading=heading, text=body)
        for index, (heading, body) in enumerate(parts)
    ]
    session.add_all(sections)
    embedded = 0
    if embed:
        pairs = [(guide, section) for section in sections]
        embedded = await embed_sections(pairs, user_id=data.owner_user_id)
    await session.flush()
    return guide, len(sections), embedded


async def embed_missing(session: AsyncSession, guide: Guide) -> tuple[int, int]:
    """Embed the guide's sections that have no embedding yet. Returns (embedded now, still missing)."""
    missing = list(
        await session.scalars(
            select(GuideSection)
            .where(GuideSection.guide_id == guide.id, GuideSection.embedding.is_(None))
            .order_by(GuideSection.position)
        )
    )
    embedded = await embed_sections([(guide, section) for section in missing])
    await session.flush()
    return embedded, len(missing) - embedded
