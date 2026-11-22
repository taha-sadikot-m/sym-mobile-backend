"""Everyone the founder's dashboard counts: SYM's imported students plus app users who signed up on their own.

One row per person. An imported student who has an account appears once (through the import); an app user
with no import row appears with status `active` once their email is confirmed (unconfirmed sign-ups aren't
anyone yet). Test users are left out through app.core.real_users unless asked for.
"""

from typing import Any

from sqlalchemy import (
    DateTime,
    String,
    Subquery,
    cast,
    func,
    literal_column,
    null,
    or_,
    select,
    union_all,
)

from app.core.real_users import real_import, real_user
from app.models import ImportedStudent, Profile
from app.web.debates import debate_sessions
from app.web.users import users


def people(*, include_test: bool = False) -> Subquery:
    imported: Any = (
        select(
            (literal_column("'i:'") + cast(ImportedStudent.id, String)).label("key"),
            ImportedStudent.id.label("import_id"),
            ImportedStudent.student_id.label("student_id"),
            ImportedStudent.user_id.label("user_id"),
            func.coalesce(func.nullif(ImportedStudent.full_name, ""), users.c.full_name, "").label(
                "full_name"
            ),
            func.coalesce(ImportedStudent.email, users.c.email).label("email"),
            ImportedStudent.phone.label("phone"),
            func.coalesce(func.nullif(ImportedStudent.school, ""), Profile.institution, "").label("school"),
            ImportedStudent.grade.label("grade"),
            ImportedStudent.mun_count.label("mun_count"),
            ImportedStudent.events.label("events"),
            ImportedStudent.status.label("status"),
            ImportedStudent.invite_count.label("invite_count"),
            ImportedStudent.last_invited_at.label("last_invited_at"),
            or_(ImportedStudent.is_test, func.coalesce(Profile.is_test, literal_column("false"))).label(
                "is_test"
            ),
            ImportedStudent.activated_at.label("active_since"),
        )
        .select_from(ImportedStudent)
        .outerjoin(Profile, Profile.user_id == ImportedStudent.user_id)
        .outerjoin(users, users.c.id == ImportedStudent.user_id)
    )
    linked = select(ImportedStudent.user_id).where(ImportedStudent.user_id.is_not(None))
    app_only: Any = (
        select(
            (literal_column("'u:'") + cast(Profile.user_id, String)).label("key"),
            cast(null(), ImportedStudent.id.type).label("import_id"),
            cast(null(), String).label("student_id"),
            Profile.user_id.label("user_id"),
            users.c.full_name.label("full_name"),
            users.c.email.label("email"),
            cast(null(), String).label("phone"),
            Profile.institution.label("school"),
            literal_column("''").label("grade"),
            literal_column("0").label("mun_count"),
            literal_column("''").label("events"),
            literal_column("'active'").label("status"),
            literal_column("0").label("invite_count"),
            cast(null(), DateTime(timezone=True)).label("last_invited_at"),
            Profile.is_test.label("is_test"),
            users.c.created_at.label("active_since"),
        )
        .select_from(Profile)
        .join(users, users.c.id == Profile.user_id)
        .where(users.c.is_email_verified.is_(True), Profile.user_id.not_in(linked))
    )
    if not include_test:
        imported = imported.where(real_import())
        app_only = app_only.where(real_user(Profile.user_id))
    return union_all(imported, app_only).subquery("people")


def mobile_debate(table: Any = debate_sessions) -> Any:
    """Debates played in the app (the website's own debates aren't the app's practice)."""
    return table.c.metadata["source"].astext == "mobile"


def debates_per_user() -> Subquery:
    """How many app debates each student took part in (either side)."""
    sides = union_all(
        select(debate_sessions.c.creator_id.label("user_id")).where(mobile_debate()),
        select(debate_sessions.c.opponent_id.label("user_id")).where(
            mobile_debate(), debate_sessions.c.opponent_id.is_not(None)
        ),
    ).subquery()
    return select(sides.c.user_id, func.count().label("debates")).group_by(sides.c.user_id).subquery()
