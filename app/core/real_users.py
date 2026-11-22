"""Test users never count (founder C12).

Staging is loaded with made-up "Test Student 001…" accounts (`is_test = true`). Every count, leaderboard and
report, in the admin console and in the app, filters through these helpers so test users are left out the
same way everywhere.
"""

from typing import Any

from sqlalchemy import ColumnElement, Select, or_, select

from app.models import ImportedStudent, Profile


def ids_of_test_users() -> Select[Any]:
    """The account ids of every test user."""
    return select(Profile.user_id).where(Profile.is_test.is_(True))


def real_user(user_id: Any) -> ColumnElement[bool]:
    """For rows keyed by a student's account id: keeps real students' rows and rows with no student
    (e.g. an AI call made before sign-in); leaves out test users'."""
    return or_(user_id.is_(None), user_id.not_in(ids_of_test_users()))


def real_import() -> ColumnElement[bool]:
    """For imported students: leaves out test rows, and rows whose linked account is a test user."""
    return ImportedStudent.is_test.is_(False) & real_user(ImportedStudent.user_id)
