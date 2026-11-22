"""Add guides to the study-guide library from the command line (the admin console's Study guides page does
the same one at a time).

    uv run python -m scripts.add_guide --seed
        The verified UN sources for the practice agenda (app/modules/guides/seed_sources.json).

    uv run python -m scripts.add_guide --csv guides.csv
        Many guides at once. Columns (header row required; only title and kind are needed):
        title, source_url, kind, conference, committee, committee_slug, agenda, year, licence,
        can_show_text, tags, excerpt, pdf
        kind is sym, un, trusted or conference. can_show_text defaults to yes for sym/un/trusted and no for
        conference guides (reference only: students see the title and link, never the text). tags are
        comma- or semicolon-separated. pdf is a file path (relative to the CSV) for the guide's full text;
        leave it empty for a web source stored as link + excerpt.

    uv run python -m scripts.add_guide --pdf guide.pdf --title "SYM UNGA guide" --kind sym \\
        --committee "UN General Assembly" --committee-slug unga --agenda "Climate displacement" --link https://…

Safe to run again: a guide whose link is already in the library is skipped. Sections are embedded for
search when GEMINI_API_KEY is set; otherwise use "Embed now" in the admin console later.
"""

import argparse
import asyncio
from pathlib import Path
from typing import Any

from app.core import audit
from app.core.db import SessionLocal, engine
from app.modules.guides.seeding import CSV_COLUMNS, csv_rows, load, seed_rows


def _rows(args: argparse.Namespace) -> tuple[list[dict[str, Any]], Path | None]:
    if args.seed:
        return seed_rows(), None
    if args.csv:
        path = Path(args.csv)
        return csv_rows(path.read_text(encoding="utf-8-sig")), path.parent
    row = {name: getattr(args, name, None) for name in CSV_COLUMNS}
    row["pdf"] = str(Path(args.pdf).resolve()) if args.pdf else ""
    return [row], None


async def main(args: argparse.Namespace) -> None:
    rows, base = _rows(args)
    async with SessionLocal() as session:
        result = await load(session, rows, base=base)
        if result.added:
            audit.record(
                session, "guides.added", via="cli", titles=result.added[:50], count=len(result.added)
            )
        await session.commit()
    await engine.dispose()
    print(f"Added: {len(result.added)} (sections embedded: {result.embedded})")
    for title in result.added:
        print(f"  + {title}")
    if result.skipped:
        print(f"Already in the library: {len(result.skipped)}")
    for problem in result.problems:
        print(f"  ! {problem}")


def parse() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Add guides to the study-guide library.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--seed", action="store_true", help="the verified UN sources for the practice agenda")
    source.add_argument("--csv", help="a CSV of guides")
    source.add_argument("--pdf", help="one guide from a PDF")
    source.add_argument("--url", dest="source_url", help="one web source (link + --excerpt)")
    parser.add_argument("--title")
    parser.add_argument("--kind", choices=["sym", "un", "trusted", "conference"])
    parser.add_argument("--conference", default="")
    parser.add_argument("--committee", default="")
    parser.add_argument("--committee-slug", dest="committee_slug", default="")
    parser.add_argument("--agenda", default="")
    parser.add_argument("--year", default="")
    parser.add_argument("--licence", default="")
    parser.add_argument("--can-show-text", dest="can_show_text", default="", help="yes or no")
    parser.add_argument("--tags", default="", help="comma-separated")
    parser.add_argument("--excerpt", default="")
    parser.add_argument("--link", dest="link", default="", help="the original's link, for a --pdf guide")
    args = parser.parse_args()
    if args.pdf and args.link:
        args.source_url = args.link
    if not (args.seed or args.csv) and not (args.title and args.kind):
        parser.error("--title and --kind are needed for a single guide")
    return args


if __name__ == "__main__":
    asyncio.run(main(parse()))
