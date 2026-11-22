"""Load SYM's student spreadsheet as pre-registered profiles (founder C12).

    uv run python -m scripts.import_students --file SYM_Student_Import.csv            # real students
    uv run python -m scripts.import_students --file SYM_TEST_Seed_Data.csv --staging-test   # staging only
    add --dry-run to see the summary without saving anything

Columns: student_id, name, grade, school, email, phone, mun_count, events, profile_created, status.
Runs against the database in DATABASE_URL. Test users (--staging-test) are refused when ENVIRONMENT is
production. Safe to run again: students already imported are skipped.

The real file holds students' personal data: delete every copy once it is loaded.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from app.core import audit
from app.core.config import get_settings
from app.core.db import SessionLocal, engine
from app.students.importing import ImportRefused, ImportSummary, check_target, import_students, read_csv


async def run(path: Path, *, staging_test: bool, dry_run: bool) -> ImportSummary:
    check_target(get_settings(), staging_test=staging_test)
    rows = read_csv(await asyncio.to_thread(path.read_text, encoding="utf-8-sig"))
    async with SessionLocal() as session:
        summary = await import_students(session, rows, is_test=staging_test)
        if dry_run:
            await session.rollback()
        else:
            # Counts only: the activity log never holds the students' details.
            audit.record(
                session,
                "students.imported",
                via="cli",
                test_users=staging_test,
                inserted=summary.inserted,
                linked=summary.linked,
                skipped=summary.skipped,
                no_contact=summary.no_contact,
            )
            await session.commit()
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import SYM students from a CSV file.")
    parser.add_argument("--file", required=True, type=Path, help="The CSV file")
    parser.add_argument(
        "--staging-test", action="store_true", help="Load made-up test users (is_test); never production"
    )
    parser.add_argument("--dry-run", action="store_true", help="Show the summary without saving")
    args = parser.parse_args(argv)
    if not args.file.is_file():
        print(f"No such file: {args.file}", file=sys.stderr)
        return 2

    async def go() -> ImportSummary:
        try:
            return await run(args.file, staging_test=args.staging_test, dry_run=args.dry_run)
        finally:
            await engine.dispose()

    try:
        summary = asyncio.run(go())
    except ImportRefused as error:
        print(f"Not imported: {error}", file=sys.stderr)
        return 2
    settings = get_settings()
    print(f"{'Dry run — nothing saved. ' if args.dry_run else ''}Database: {settings.environment}")
    print("\n".join(summary.lines()))
    for problem in summary.problems[:50]:
        print(f"  - {problem}")
    if len(summary.problems) > 50:
        print(f"  … and {len(summary.problems) - 50} more")
    if not args.staging_test and not args.dry_run:
        print("Done. Delete every copy of the file now: it holds students' personal data.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
