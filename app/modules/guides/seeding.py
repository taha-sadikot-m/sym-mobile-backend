"""Adding many library guides at once: the verified UN sources (`seed_sources.json`) and the founder's lists
of open guides (a CSV), for `scripts/add_guide.py`. Safe to run again: a guide whose link is already in
the library is skipped, so admin edits are kept.
"""

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Guide
from app.models.guides import GUIDE_KINDS_LIBRARY
from app.modules.guides.library import GuideInput, add_guide, pdf_text

SEED = Path(__file__).with_name("seed_sources.json")
CSV_COLUMNS = (
    "title",
    "source_url",
    "kind",
    "conference",
    "committee",
    "committee_slug",
    "agenda",
    "year",
    "licence",
    "can_show_text",
    "tags",
    "excerpt",
    "pdf",
)


@dataclass
class LoadResult:
    added: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    embedded: int = 0


def _flag(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return default if not text else text in ("1", "true", "yes", "y")


def _entry(row: dict[str, Any]) -> GuideInput:
    kind = str(row.get("kind") or "").strip().lower()
    if kind not in GUIDE_KINDS_LIBRARY:
        raise ValueError(f"kind must be one of {', '.join(GUIDE_KINDS_LIBRARY)}")
    title = str(row.get("title") or "").strip()
    if len(title) < 3:
        raise ValueError("a title is needed")
    url = str(row.get("source_url") or "").strip() or None
    if url and not url.startswith(("https://", "http://")):
        raise ValueError("the link must start with https://")
    tags = row.get("tags") or []
    if isinstance(tags, str):
        tags = [tag for tag in tags.replace(";", ",").split(",")]
    year = str(row.get("year") or "").strip()
    return GuideInput(
        title=title,
        kind=kind,
        source_url=url,
        conference=str(row.get("conference") or ""),
        committee=str(row.get("committee") or ""),
        committee_slug=str(row.get("committee_slug") or "") or None,
        agenda=str(row.get("agenda") or ""),
        year=int(year) if year.isdigit() else None,
        licence=str(row.get("licence") or ""),
        # SYM's own guides and UN documents may be shown; conference guides are reference-only by default.
        can_show_text=_flag(row.get("can_show_text"), kind in ("sym", "un", "trusted")),
        tags=[str(tag) for tag in tags],
        excerpt=str(row.get("excerpt") or ""),
    )


async def load(session: AsyncSession, rows: list[dict[str, Any]], *, base: Path | None = None) -> LoadResult:
    """Add each row (flushed, not committed). A row's `pdf` (a path relative to `base`) gives its text."""
    result = LoadResult()
    known = set(await session.scalars(select(Guide.source_url).where(Guide.owner_user_id.is_(None))))
    for number, row in enumerate(rows, start=1):
        try:
            data = _entry(row)
            if data.source_url and data.source_url in known:
                result.skipped.append(data.title)
                continue
            text = ""
            pdf = str(row.get("pdf") or "").strip()
            if pdf:
                path = (base or Path.cwd()) / pdf
                text, _ = pdf_text(path.read_bytes())
                data.file_name = path.name
            _, _, embedded = await add_guide(session, data, text)
        except (ValueError, OSError) as error:
            result.problems.append(f"Row {number}: {error}")
            continue
        known.add(data.source_url)
        result.added.append(data.title)
        result.embedded += embedded
    return result


def seed_rows() -> list[dict[str, Any]]:
    return list(json.loads(SEED.read_text(encoding="utf-8"))["guides"])


def csv_rows(raw: str) -> list[dict[str, Any]]:
    return [dict(row) for row in csv.DictReader(io.StringIO(raw))]
