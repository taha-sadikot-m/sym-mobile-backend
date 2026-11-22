"""Loading SYM's student spreadsheet as pre-registered profiles (founder C12).

Columns: student_id, name, grade, school, email, phone, mun_count, events, profile_created, status.

- Every row starts as `invite_pending` with no login; app activity starts at zero (mun_count and events are
  SYM MUN history, never practice numbers). The spreadsheet's own `status` column is not used.
- Duplicates are matched on email, then phone: a student already imported is skipped, and an email that
  already has an account (website or app) is linked to it instead of creating a second person.
- `is_test` loads made-up staging users; that is refused against a production database.
"""

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models import ImportedStudent, InviteStatus
from app.models.base import utcnow
from app.web import users as web_users

COLUMNS = (
    "student_id",
    "name",
    "grade",
    "school",
    "email",
    "phone",
    "mun_count",
    "events",
    "profile_created",
    "status",
)
REQUIRED = ("student_id", "name")
MAX_ROWS = 5000


class ImportRefused(Exception):
    """The import must not run (wrong database, unreadable file)."""


@dataclass
class ImportSummary:
    inserted: int = 0  # new pre-registered profiles
    linked: int = 0  # matched an existing account by email: history linked, no second person
    skipped: int = 0  # already imported (same student id, email or phone) or unusable
    no_contact: int = 0  # of the inserted, how many have neither email nor phone ("No contact yet")
    problems: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return [
            f"Inserted:   {self.inserted}",
            f"Linked:     {self.linked} (already had an account; history linked)",
            f"Skipped:    {self.skipped}",
            f"No contact: {self.no_contact} (inserted, but can't be invited until an email is added)",
        ]


def check_target(settings: Settings, *, staging_test: bool) -> None:
    """Test users go to staging (or a developer's database), never to production."""
    if staging_test and settings.environment == "production":
        raise ImportRefused("Refusing to load test users: this database's ENVIRONMENT is production.")


def clean_email(value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    try:
        return validate_email(value, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return None


def clean_phone(value: str) -> str | None:
    """Digits only; an Indian number loses its +91 or leading 0. Too short or too long is no number."""
    digits = re.sub(r"\D", "", value)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if 10 <= len(digits) <= 15 else None


def _count(value: str) -> int:
    try:
        return max(0, min(500, int(float(value.strip() or 0))))
    except ValueError:
        return 0


def _date(value: str) -> date | None:
    value = value.strip()
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    return None


def read_csv(text: str) -> list[dict[str, str]]:
    """The rows, keyed by lower-case column names. Raises ImportRefused if a required column is missing."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    headers = {(name or "").strip().lower() for name in reader.fieldnames or []}
    missing = [name for name in REQUIRED if name not in headers]
    if missing:
        raise ImportRefused(f"The file has no {', '.join(missing)} column. Expected: {', '.join(COLUMNS)}.")
    rows = [
        {(key or "").strip().lower(): (value or "").strip() for key, value in row.items() if key}
        for row in reader
    ]
    if len(rows) > MAX_ROWS:
        raise ImportRefused(f"The file has {len(rows)} rows; the limit is {MAX_ROWS}.")
    return rows


async def import_students(
    session: AsyncSession, rows: Iterable[dict[str, str]], *, is_test: bool = False
) -> ImportSummary:
    """Add the rows as pre-registered profiles (doesn't commit)."""
    summary = ImportSummary()
    seen_ids: set[str] = set()
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()
    for number, row in enumerate(rows, start=2):  # row 1 is the header
        student_id = row.get("student_id", "").strip().upper()[:32]
        name = " ".join(row.get("name", "").split())[:160]
        if not student_id or not name:
            summary.skipped += 1
            summary.problems.append(f"Row {number}: no student_id or name.")
            continue
        email = clean_email(row.get("email", ""))
        phone = clean_phone(row.get("phone", ""))
        if row.get("email", "").strip() and email is None:
            summary.problems.append(f"Row {number} ({student_id}): the email isn't valid; left empty.")

        if student_id in seen_ids or await _exists(session, ImportedStudent.student_id == student_id):
            summary.skipped += 1
            continue
        if email and (
            email in seen_emails or await _exists(session, func.lower(ImportedStudent.email) == email)
        ):
            summary.skipped += 1
            summary.problems.append(f"Row {number} ({student_id}): same email as a student already imported.")
            continue
        if phone and (phone in seen_phones or await _exists(session, ImportedStudent.phone == phone)):
            summary.skipped += 1
            summary.problems.append(f"Row {number} ({student_id}): same phone as a student already imported.")
            continue

        account = await web_users.by_email(session, email) if email else None
        if account is not None and await _exists(session, ImportedStudent.user_id == account.id):
            summary.skipped += 1
            summary.problems.append(f"Row {number} ({student_id}): that account is already linked.")
            continue

        student = ImportedStudent(
            student_id=student_id,
            full_name=name,
            grade=row.get("grade", "")[:32],
            school=" ".join(row.get("school", "").split())[:160],
            email=email,
            phone=phone,
            mun_count=_count(row.get("mun_count", "")),
            events=row.get("events", "")[:2000],
            profile_created_on=_date(row.get("profile_created", "")),
            status=InviteStatus.INVITE_PENDING,
            is_test=is_test,
        )
        if account is not None:
            # Already uses the website or the app: link the SYM history to that account.
            student.user_id = account.id
            if account.is_email_verified and account.is_active:
                student.status = InviteStatus.ACTIVE
                student.activated_at = utcnow()
            summary.linked += 1
        else:
            summary.inserted += 1
            if not email and not phone:
                summary.no_contact += 1
        session.add(student)
        await session.flush()
        seen_ids.add(student_id)
        if email:
            seen_emails.add(email)
        if phone:
            seen_phones.add(phone)
    return summary


async def _exists(session: AsyncSession, condition: ColumnElement[bool]) -> bool:
    return await session.scalar(select(ImportedStudent.id).where(condition).limit(1)) is not None
