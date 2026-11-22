"""Inviting imported students to the app (founder C12).

- Only students with a way to reach them are invited. Email is the only channel today; the sender is pluggable
  (`CHANNELS`), so SMS or WhatsApp can be added without touching the rest. Phone-only students show
  "Email needed" in the admin console.
- Under-18s (by birth year when known, else by grade; unknown counts as under-18): the email goes to the
  parent, explains Speak Your Mind and asks consent through the app's existing parent-consent code.
- The link carries a signed token that expires; it opens sign-up with the name, school, grade and MUN history
  filled in. Signing up links the imported profile; it becomes `active` once the email is confirmed and, for
  under-18s, a parent has consented.
- A new invite may go out 3 days after the last one, at most 3 in all. 30 days after the last one with no
  answer, the daily job marks the student `declined` and deletes everything but the anonymous count.
"""

import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Literal, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import email as mail
from app.core import signing
from app.core.config import get_settings
from app.models import CodePurpose, ConsentStatus, ImportedStudent, InviteStatus, Profile
from app.models.base import utcnow
from app.web import users as web_users

LINK_DAYS = 30
RESEND_AFTER = timedelta(days=3)
MAX_INVITES = 3
DECLINE_AFTER = timedelta(days=30)
TOKEN_PURPOSE = "student-invite"  # noqa: S105 - a signing purpose, not a secret

INVITABLE = (InviteStatus.INVITE_PENDING, InviteStatus.INVITED)

# Why a student can't be invited right now (shown in the admin console).
Blocker = Literal["joined", "declined", "no_contact", "email_needed", "max_reached", "too_soon"]
BLOCKER_LABELS: dict[Blocker, str] = {
    "joined": "Already joined",
    "declined": "Declined",
    "no_contact": "No contact yet",
    "email_needed": "Email needed",
    "max_reached": "Invited 3 times",
    "too_soon": "Invited in the last 3 days",
}


class InviteError(Exception):
    def __init__(self, message: str, *, code: str, status: int) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


# ---------- Who is under 18 ----------

_ADULT = re.compile(
    r"college|universit|graduat|undergrad|degree|\bug\b|\bpg\b|\bb\.?\s?(a|sc|com|tech|e)\b|adult|alumn|"
    r"working|professional|teacher|faculty|\b(1st|2nd|3rd|4th|5th|first|second|third|fourth|final)\s+year\b",
    re.IGNORECASE,
)
_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10}
_ROMAN |= {"xi": 11, "xii": 12}


def is_minor(grade: str, birth_year: int | None = None) -> bool:
    """Under 18? A known birth year decides, else the grade (school grades 1-12). Unknown counts as yes."""
    if birth_year:
        return date.today().year - birth_year < 18
    text = grade.strip().lower()
    if not text:
        return True
    if _ADULT.search(text):
        return False
    number = re.search(r"\d+", text)
    if number:
        return int(number.group()) <= 12
    if any(word in _ROMAN for word in re.findall(r"[a-z]+", text)):
        return True
    return True


def events_list(events: str) -> list[str]:
    return [item.strip() for item in re.split(r"[;,|\n]+", events) if item.strip()]


# ---------- Tokens ----------


def make_token(student: ImportedStudent, *, ttl_days: int = LINK_DAYS) -> str:
    return signing.sign(
        {"s": str(student.id)},
        secret=get_settings().secret_key,
        purpose=TOKEN_PURPOSE,
        ttl_seconds=ttl_days * 24 * 60 * 60,
    )


def invite_link(token: str) -> str:
    return get_settings().invite_link_base + token


async def student_for_token(session: AsyncSession, token: str, *, lock: bool = False) -> ImportedStudent:
    """The invited student, while the invite can still be used. Raises InviteError otherwise."""
    try:
        payload = signing.unsign(token, secret=get_settings().secret_key, purpose=TOKEN_PURPOSE)
    except signing.BadToken as error:
        if str(error) == "expired":
            raise InviteError(
                "This invite has expired. Ask SYM to send a new one.", code="invite_expired", status=410
            ) from error
        raise InviteError("This invite link isn’t valid.", code="invite_invalid", status=404) from error
    try:
        student_id = uuid.UUID(str(payload.get("s")))
    except ValueError:
        student_id = None
    student = await session.get(ImportedStudent, student_id, with_for_update=lock) if student_id else None
    if student is None or student.status == InviteStatus.DECLINED:
        raise InviteError("This invite link isn’t valid.", code="invite_invalid", status=404)
    if student.status in (InviteStatus.ACTIVE, InviteStatus.CONSENT_PENDING):
        raise InviteError("This invite was already used. Sign in instead.", code="invite_used", status=409)
    if student.user_id is not None:
        # Someone signed up from this invite but never confirmed the email: a fresh sign-up may take it over.
        account = await web_users.by_id(session, student.user_id)
        if account is not None and account.is_email_verified:
            raise InviteError(
                "This invite was already used. Sign in instead.", code="invite_used", status=409
            )
    return student


@dataclass(frozen=True)
class Prefill:
    full_name: str
    school: str
    grade: str
    mun_count: int
    events: list[str]
    under_18: bool
    # Adults: their own email, to fill in. Under-18s: the family contact, which the app offers for consent.
    email: str | None
    parent_email: str | None


def prefill(student: ImportedStudent) -> Prefill:
    minor = is_minor(student.grade)
    return Prefill(
        full_name=student.full_name,
        school=student.school,
        grade=student.grade,
        mun_count=student.mun_count,
        events=events_list(student.events),
        under_18=minor,
        email=None if minor else student.email,
        parent_email=student.email if minor else None,
    )


# ---------- Sign-up, email confirmation and consent ----------


async def link_sign_up(
    session: AsyncSession, student: ImportedStudent, user_id: int, profile: Profile
) -> None:
    """A student signed up from their invite: link the SYM history to the new account (doesn't commit)."""
    student.user_id = user_id
    student.status = InviteStatus.INVITED
    profile.is_test = student.is_test
    if not profile.institution and student.school:
        profile.institution = student.school[:160]


async def on_email_confirmed(session: AsyncSession, user_id: int) -> None:
    """The account's email is confirmed: active, or waiting for a parent if under 18 (doesn't commit).

    For under-18s the consent code goes straight to the family contact the invite went to, when that is
    another address than the student's own.
    """
    student = await session.scalar(select(ImportedStudent).where(ImportedStudent.user_id == user_id))
    profile = await session.get(Profile, user_id)
    if student is None or profile is None or student.status not in INVITABLE:
        return
    if not is_minor(student.grade, profile.birth_year) or profile.consent_status == ConsentStatus.GRANTED:
        _activate(student)
        return
    student.status = InviteStatus.CONSENT_PENDING
    account = await web_users.by_id(session, user_id)
    family = (student.email or "").lower()
    if account is not None and family and family != account.email.strip().lower():
        from app.modules.auth.service import send_code  # here: the auth service imports this module

        profile.parent_email = family
        profile.consent_status = ConsentStatus.PENDING
        await send_code(session, account, CodePurpose.PARENT_CONSENT, to=family)


async def on_consent(session: AsyncSession, user_id: int) -> None:
    """A parent consented (doesn't commit)."""
    student = await session.scalar(select(ImportedStudent).where(ImportedStudent.user_id == user_id))
    if student is not None and student.status == InviteStatus.CONSENT_PENDING:
        _activate(student)


def _activate(student: ImportedStudent) -> None:
    student.status = InviteStatus.ACTIVE
    student.activated_at = utcnow()


async def decline(session: AsyncSession, student: ImportedStudent) -> None:
    """The family said no (doesn't commit)."""
    anonymise(student, utcnow())


def anonymise(student: ImportedStudent, now: datetime) -> None:
    """Declined: keep only that someone declined (the anonymous count), nothing that identifies them."""
    student.status = InviteStatus.DECLINED
    student.declined_at = now
    student.student_id = None
    student.full_name = ""
    student.grade = ""
    student.school = ""
    student.email = None
    student.phone = None
    student.events = ""
    student.mun_count = 0
    student.profile_created_on = None


async def decline_stale(session: AsyncSession, now: datetime | None = None) -> int:
    """Invited students with no answer 30 days after the last invite: declined, details deleted."""
    now = now or utcnow()
    stale = list(
        await session.scalars(
            select(ImportedStudent)
            .where(
                ImportedStudent.status == InviteStatus.INVITED,
                ImportedStudent.user_id.is_(None),
                ImportedStudent.last_invited_at < now - DECLINE_AFTER,
            )
            .with_for_update(skip_locked=True)
        )
    )
    for student in stale:
        anonymise(student, now)
    return len(stale)


# ---------- Sending ----------


def blocker(student: ImportedStudent, now: datetime) -> Blocker | None:
    if student.status == InviteStatus.DECLINED:
        return "declined"
    if student.status not in INVITABLE or student.user_id is not None:
        return "joined"
    if not any(channel.reaches(student) for channel in CHANNELS):
        return "email_needed" if student.phone else "no_contact"
    if student.invite_count >= MAX_INVITES:
        return "max_reached"
    if student.last_invited_at and student.last_invited_at > now - RESEND_AFTER:
        return "too_soon"
    return None


@dataclass(frozen=True)
class Invite:
    student: ImportedStudent
    link: str
    to_parent: bool


class Channel(Protocol):
    """A way to deliver invites. Add SMS or WhatsApp by implementing this and listing it in CHANNELS."""

    name: str

    def reaches(self, student: ImportedStudent) -> bool: ...

    async def send(self, invites: list[Invite]) -> list[bool]: ...


class EmailChannel:
    name = "email"

    def reaches(self, student: ImportedStudent) -> bool:
        return bool(student.email)

    async def send(self, invites: list[Invite]) -> list[bool]:
        return await mail.send_many(
            [
                mail.invite_email(
                    to=invite.student.email or "",
                    student=invite.student.full_name,
                    school=invite.student.school,
                    mun_count=invite.student.mun_count,
                    link=invite.link,
                    for_parent=invite.to_parent,
                    days=LINK_DAYS,
                )
                for invite in invites
            ]
        )


CHANNELS: list[Channel] = [EmailChannel()]


@dataclass
class SendResult:
    sent: int = 0
    failed: int = 0
    to_parents: int = 0
    skipped: dict[Blocker, int] = field(default_factory=dict)


async def send_invites(session: AsyncSession, students: list[ImportedStudent]) -> SendResult:
    """Invite everyone who can be invited now; count the rest by reason (doesn't commit)."""
    now = utcnow()
    result = SendResult()
    by_channel: dict[str, list[Invite]] = {}
    channels = {channel.name: channel for channel in CHANNELS}
    for student in students:
        reason = blocker(student, now)
        if reason:
            result.skipped[reason] = result.skipped.get(reason, 0) + 1
            continue
        channel = next(channel for channel in CHANNELS if channel.reaches(student))
        invite = Invite(
            student=student, link=invite_link(make_token(student)), to_parent=is_minor(student.grade)
        )
        by_channel.setdefault(channel.name, []).append(invite)
    for name, invites in by_channel.items():
        delivered = await channels[name].send(invites)
        for invite, ok in zip(invites, delivered, strict=True):
            if not ok:
                result.failed += 1
                continue
            invite.student.status = InviteStatus.INVITED
            invite.student.invite_count += 1
            invite.student.last_invited_at = now
            result.sent += 1
            result.to_parents += invite.to_parent
    return result
