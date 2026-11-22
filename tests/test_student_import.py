"""Importing SYM's student spreadsheet (founder C12). Every name, email and phone here is made up."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import AuditLog, FeedbackReport, ImportedStudent, InviteStatus
from app.students import importing
from app.students.importing import ImportRefused, check_target, clean_phone, import_students, read_csv
from scripts import import_students as cli
from tests.test_student_auth import insert_web_user

HEADER = "student_id,name,grade,school,email,phone,mun_count,events,profile_created,status"


def synthetic_csv(*rows: str) -> str:
    return "\n".join([HEADER, *rows]) + "\n"


SAMPLE = synthetic_csv(
    "SYM-0001,Aarav Kumar,Grade 9,Lotus Public School,Aarav.Family@Example.com,+91 98765 43210,2,"
    '"SYM MUN 2025; Chennai MUN 2026",2025-08-01,Registered',
    "SYM-0002,Meera Iyer,11,Banyan Academy,arjun@school.in,,1,SYM MUN 2025,01/09/2025,",
    "SYM-0003,Aarav Kumar Again,9,Lotus Public School,aarav.family@example.com,,0,,,",
    "SYM-0004,Kabir Shah,10,Lotus Public School,kabir@example.com,09876543210,0,,,",
    "SYM-0005,Zoya Khan,8,Banyan Academy,,,1,SYM MUN 2025,,",
    "SYM-0006,Dev Rao,12,Banyan Academy,,98400 11122,3,,,",
    "SYM-0001,Duplicate Id,9,Lotus Public School,other@example.com,,0,,,",
    ",No Id,9,Lotus Public School,noid@example.com,,0,,,",
)


async def load(text: str, *, is_test: bool = False) -> importing.ImportSummary:
    async with SessionLocal() as session:
        summary = await import_students(session, read_csv(text), is_test=is_test)
        await session.commit()
    return summary


async def test_import_dedupes_by_email_then_phone_and_links_existing_accounts() -> None:
    existing = await insert_web_user("arjun@school.in")  # already on the website
    summary = await load(SAMPLE)

    assert (summary.inserted, summary.linked, summary.skipped, summary.no_contact) == (3, 1, 4, 1)
    async with SessionLocal() as session:
        rows = {row.student_id: row for row in await session.scalars(select(ImportedStudent))}
        reports = await session.scalar(select(func.count()).select_from(FeedbackReport))
    assert set(rows) == {"SYM-0001", "SYM-0002", "SYM-0005", "SYM-0006"}
    first = rows["SYM-0001"]
    assert first.email == "aarav.family@example.com" and first.phone == "9876543210"
    assert first.mun_count == 2 and first.events == "SYM MUN 2025; Chennai MUN 2026"
    assert first.status == InviteStatus.INVITE_PENDING and first.user_id is None and first.invite_count == 0
    assert first.profile_created_on is not None and first.is_test is False
    # The website account is linked, not duplicated, and it's already active.
    linked = rows["SYM-0002"]
    assert linked.user_id == existing and linked.status == InviteStatus.ACTIVE
    assert rows["SYM-0005"].email is None and rows["SYM-0005"].phone is None
    assert rows["SYM-0006"].phone == "9840011122"
    assert reports == 0  # app activity always starts at zero

    # Running the same file again changes nothing.
    again = await load(SAMPLE)
    assert (again.inserted, again.linked, again.skipped) == (0, 0, 8)
    # The problems list names rows by student id only, never personal details.
    assert all("@" not in problem for problem in summary.problems + again.problems)


def test_phone_numbers_are_cleaned() -> None:
    assert clean_phone("+91 98765-43210") == "9876543210"
    assert clean_phone("098765 43210") == "9876543210"
    assert clean_phone("12345") is None
    assert clean_phone("") is None


def test_a_file_without_the_columns_is_refused() -> None:
    with pytest.raises(ImportRefused):
        read_csv("id,full_name\n1,Someone\n")


async def test_staging_test_users_are_refused_on_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    production = get_settings().model_copy(update={"environment": "production"})
    with pytest.raises(ImportRefused):
        check_target(production, staging_test=True)
    check_target(production, staging_test=False)  # the real file belongs in production
    check_target(get_settings().model_copy(update={"environment": "staging"}), staging_test=True)

    seed = tmp_path / "test-seed.csv"
    seed.write_text(
        synthetic_csv(
            *(
                f"SYM-T{n:03d},Test Student {n:03d},9,Test School,test{n:03d}@example.com,,{n % 4},,,"
                for n in range(1, 121)
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: production)
    with pytest.raises(ImportRefused):
        await cli.run(seed, staging_test=True, dry_run=False)
    async with SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(ImportedStudent)) == 0

    monkeypatch.setattr(cli, "get_settings", get_settings)
    summary = await cli.run(seed, staging_test=True, dry_run=False)
    assert summary.inserted == 120
    async with SessionLocal() as session:
        flags = set(await session.scalars(select(ImportedStudent.is_test)))
        logged = await session.scalar(select(AuditLog).where(AuditLog.action == "students.imported"))
    assert flags == {True}
    assert logged is not None and logged.details["inserted"] == 120 and logged.details["test_users"] is True

    dry = await cli.run(seed, staging_test=True, dry_run=True)
    assert dry.skipped == 120
