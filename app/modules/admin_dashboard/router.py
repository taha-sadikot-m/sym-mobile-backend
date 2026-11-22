"""The founder's dashboard (founder C13): super admins only, read live from the database, test users left out.

Every table can be downloaded as CSV from /admin/api/dashboard/export?table=… with the same filters.
"""

import csv
import io
from collections.abc import Awaitable, Callable, Iterable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy import func, select

from app.core import audit
from app.models import InviteStatus
from app.modules.admin_auth.deps import DbSession, client_ip, require_admin_header
from app.modules.admin_content.common import PageOut, SuperAdmin, not_found
from app.modules.admin_dashboard import metrics
from app.modules.admin_dashboard.metrics import (
    Board,
    LeaderboardOut,
    PracticeOut,
    SourcesOut,
    StudentDetail,
    StudentRow,
    UsersOut,
)
from app.modules.admin_dashboard.money import MoneyOut, money_summary

router = APIRouter(
    prefix="/admin/api/dashboard", tags=["admin dashboard"], dependencies=[Depends(require_admin_header)]
)

Text = Annotated[str | None, Query(max_length=120)]
EXPORT_LIMIT = 20_000


@router.get("/users")
async def users_section(_: SuperAdmin, session: DbSession) -> UsersOut:
    return await metrics.users_summary(session)


@router.get("/practice")
async def practice_section(_: SuperAdmin, session: DbSession) -> PracticeOut:
    return await metrics.practice_summary(session)


@router.get("/sources")
async def sources_section(_: SuperAdmin, session: DbSession) -> SourcesOut:
    return await metrics.sources_summary(session)


@router.get("/leaderboard")
async def leaderboard_section(
    _: SuperAdmin, session: DbSession, board: Board = "mun", school: Text = None
) -> LeaderboardOut:
    return await metrics.leaderboard(session, board, school)


@router.get("/students")
async def students_section(
    _: SuperAdmin,
    session: DbSession,
    q: Text = None,
    school: Text = None,
    mun: Text = None,
    status: InviteStatus | None = None,
    min_muns: Annotated[int | None, Query(ge=1, le=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PageOut[StudentRow]:
    stmt = metrics.students_query(q=q, school=school, mun=mun, status=status, min_muns=min_muns)
    total = await session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = await metrics.student_rows(session, stmt.limit(limit).offset(offset))
    return PageOut(items=rows, total=total, limit=limit, offset=offset)


@router.get("/students/{key}")
async def student_section(key: str, _: SuperAdmin, session: DbSession) -> StudentDetail:
    """Read-only profile and report history."""
    detail = await metrics.student_detail(session, key[:60])
    if detail is None:
        raise not_found("Student")
    return detail


@router.get("/money")
async def money_section(_: SuperAdmin, session: DbSession) -> MoneyOut:
    return await money_summary(session)


# ---------- CSV ----------

Table = Literal[
    "users_by_status",
    "new_active_per_day",
    "practice",
    "reports_by_source",
    "schools",
    "muns",
    "grades",
    "committees",
    "leaderboard",
    "students",
    "money",
]


def _cell(value: Any) -> str:
    """Plain text; a value a spreadsheet would run as a formula is prefixed with an apostrophe."""
    if value is None:
        return ""
    if isinstance(value, list):
        value = "; ".join(str(item) for item in value)
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _csv(name: str, header: list[str], rows: Iterable[Iterable[Any]]) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_cell(value) for value in row])
    return Response(
        "﻿" + buffer.getvalue(),  # the BOM makes Excel read Tamil and Hindi names correctly
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="sym-{name}.csv"'},
    )


@router.get("/export")
async def export(
    admin: SuperAdmin,
    request: Request,
    session: DbSession,
    table: Table,
    board: Board = "mun",
    q: Text = None,
    school: Text = None,
    mun: Text = None,
    status: InviteStatus | None = None,
    min_muns: Annotated[int | None, Query(ge=1, le=100)] = None,
) -> Response:
    """Any dashboard table as CSV. Downloads are recorded in the activity log (they hold personal data)."""

    async def users_by_status() -> Response:
        data = await metrics.users_summary(session)
        return _csv(table, ["status", "count"], data.by_status.items())

    async def new_active() -> Response:
        data = await metrics.users_summary(session)
        return _csv(
            table, ["day", "new_active"], ((item.day, item.count) for item in data.new_active_per_day)
        )

    async def practice() -> Response:
        data = await metrics.practice_summary(session)
        return _csv(table, ["metric", "value"], data.model_dump(exclude={"reports_by_source"}).items())

    async def by_source() -> Response:
        data = await metrics.practice_summary(session)
        return _csv(table, ["source", "reports"], data.reports_by_source.items())

    def grouped(field: str) -> Callable[[], Awaitable[Response]]:
        async def run() -> Response:
            data = await metrics.sources_summary(session)
            items = getattr(data, field)
            return _csv(table, ["label", "count"], ((item.label, item.count) for item in items))

        return run

    async def leaders() -> Response:
        data = await metrics.leaderboard(session, board, school)
        return _csv(
            f"leaderboard-{board}",
            ["rank", "name", "school", board],
            ((item.rank, item.name, item.school, item.value) for item in data.leaders),
        )

    async def students() -> Response:
        stmt = metrics.students_query(q=q, school=school, mun=mun, status=status, min_muns=min_muns)
        rows = await metrics.student_rows(session, stmt.limit(EXPORT_LIMIT))
        fields = [
            "student_id",
            "name",
            "school",
            "grade",
            "mun_count",
            "events",
            "debates",
            "feedback",
            "improvement",
            "status",
            "has_email",
            "has_phone",
            "invite_count",
            "last_invited_at",
            "invite_blocker",
        ]
        return _csv(table, fields, ([getattr(row, name) for name in fields] for row in rows))

    async def money() -> Response:
        data = await money_summary(session)
        flat: list[tuple[str, Any]] = [("set_up", data.set_up), ("missing", data.missing)]
        flat += [(f"paying_{plan}", count) for plan, count in data.paying_by_plan.items()]
        flat += [("trials_running", data.trials_running)]
        flat += [(f"revenue_{name}_inr", value) for name, value in data.revenue_this_month_inr.items()]
        flat += [
            ("revenue_total_this_month_inr", data.revenue_total_this_month_inr),
            ("event_registrations_this_month", data.event_registrations_this_month),
            ("event_fees_this_month_inr", data.event_fees_this_month_inr),
            ("ai_cost_this_month_usd", data.ai.cost_this_month_usd),
            ("active_users_this_month", data.ai.active_users_this_month),
            ("ai_cost_per_active_user_usd", data.ai.cost_per_active_user_usd),
        ]
        return _csv(table, ["metric", "value"], flat)

    builders: dict[str, Callable[[], Awaitable[Response]]] = {
        "users_by_status": users_by_status,
        "new_active_per_day": new_active,
        "practice": practice,
        "reports_by_source": by_source,
        "schools": grouped("by_school"),
        "muns": grouped("by_mun"),
        "grades": grouped("by_grade"),
        "committees": grouped("by_committee"),
        "leaderboard": leaders,
        "students": students,
        "money": money,
    }
    response = await builders[table]()
    audit.record(
        session,
        "dashboard.exported",
        admin_id=admin.id,
        target_type="dashboard",
        target_id=table,
        ip=client_ip(request),
    )
    await session.commit()
    return response
