"""Inviting imported students (founder C12): who can be invited, the parent's email, the prefilled sign-up,
resend rules, activation and the 30-day decline. Every name, email and phone here is made up."""

import re
from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app import jobs
from app.core import email
from app.core.db import SessionLocal
from app.main import app
from app.models import ImportedStudent, InviteStatus, Profile
from app.models.base import utcnow
from app.students import invites
from tests.test_student_auth import PASSWORD, AdminClient, auth, last_code
from tests.test_student_import import load, synthetic_csv

ROWS = synthetic_csv(
    "SYM-0101,Ishaan Verma,Grade 10,Lotus Public School,verma.family@example.com,,2,"
    '"SYM MUN 2025; Chennai MUN 2026",,',
    "SYM-0102,Nila Raman,2nd year college,Banyan Academy,nila@example.com,,1,SYM MUN 2025,,",
    "SYM-0103,Arun Das,9,Lotus Public School,,98765 00001,1,,,",
    "SYM-0104,Sara Ali,7,Lotus Public School,,,0,,,",
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def student(student_id: str) -> ImportedStudent:
    async with SessionLocal() as session:
        found = await session.scalar(select(ImportedStudent).where(ImportedStudent.student_id == student_id))
    assert found is not None
    return found


async def age_invites(student_id: str, days: int) -> None:
    async with SessionLocal() as session:
        await session.execute(
            update(ImportedStudent)
            .where(ImportedStudent.student_id == student_id)
            .values(last_invited_at=utcnow() - timedelta(days=days))
        )
        await session.commit()


def token_sent_to(address: str) -> str:
    message = next(item for item in reversed(email.outbox) if item.to == address)
    match = re.search(r"/invite/([\w.-]+)", message.text)
    assert match
    return match.group(1)


def test_under_18_comes_from_birth_year_then_grade() -> None:
    assert invites.is_minor("Grade 10") and invites.is_minor("XII") and invites.is_minor("")
    assert invites.is_minor("something odd")  # unknown counts as under 18
    assert (
        not invites.is_minor("2nd year college")
        and not invites.is_minor("B.Com")
        and not invites.is_minor("13")
    )
    assert not invites.is_minor("Grade 9", birth_year=utcnow().year - 19)


async def test_invites_go_to_parents_of_under_18s_and_follow_the_resend_rules(
    admin_client: AdminClient,
) -> None:
    await load(ROWS)
    admin = await admin_client("super_admin")

    preview = (await admin.post("/admin/api/invites/preview", json={"scope": "all"})).json()
    assert preview == {
        "chosen": 4,
        "can_invite": 2,
        "to_parents": 1,
        "to_students": 1,
        "cannot": {"Email needed": 1, "No contact yet": 1},
    }
    by_school = (
        await admin.post(
            "/admin/api/invites/preview", json={"scope": "school", "school": " lotus public school"}
        )
    ).json()
    assert by_school["chosen"] == 3 and by_school["can_invite"] == 1
    by_mun = (await admin.post("/admin/api/invites/preview", json={"scope": "mun", "mun": "chennai"})).json()
    assert by_mun["chosen"] == 1
    assert (await admin.post("/admin/api/invites/preview", json={"scope": "school"})).status_code == 422

    sent = (await admin.post("/admin/api/invites/send", json={"scope": "all"})).json()
    assert sent == {
        "sent": 2,
        "failed": 0,
        "to_parents": 1,
        "skipped": {"Email needed": 1, "No contact yet": 1},
    }
    parent_mail = next(item for item in email.outbox if item.to == "verma.family@example.com")
    assert "Ishaan is invited" in parent_mail.subject
    assert "under 18, we need your consent" in parent_mail.text and "consent" in parent_mail.html
    adult_mail = next(item for item in email.outbox if item.to == "nila@example.com")
    assert adult_mail.subject.startswith("You're invited") and "Hi Nila" in adult_mail.text
    assert (await student("SYM-0101")).status == InviteStatus.INVITED

    # Resend: not within 3 days; then allowed; never more than 3 times.
    again = (await admin.post("/admin/api/invites/send", json={"scope": "all"})).json()
    assert again["sent"] == 0 and again["skipped"]["Invited in the last 3 days"] == 2
    for expected in (2, 3):
        await age_invites("SYM-0101", 4)
        result = (
            await admin.post(
                "/admin/api/invites/send",
                json={"scope": "selected", "keys": [f"i:{(await student('SYM-0101')).id}"]},
            )
        ).json()
        assert result["sent"] == 1
        assert (await student("SYM-0101")).invite_count == expected
    await age_invites("SYM-0101", 4)
    capped = (
        await admin.post(
            "/admin/api/invites/preview", json={"scope": "school", "school": "Lotus Public School"}
        )
    ).json()
    assert capped["cannot"]["Invited 3 times"] == 1

    # Only super admins invite.
    moderator = await admin_client("moderator")
    assert (await moderator.post("/admin/api/invites/send", json={"scope": "all"})).status_code == 403


async def test_invite_link_prefills_sign_up_and_expires(
    admin_client: AdminClient, client: httpx.AsyncClient
) -> None:
    await load(ROWS)
    admin = await admin_client("super_admin")
    await admin.post("/admin/api/invites/send", json={"scope": "all"})

    minor = (await client.get(f"/v1/invites/{token_sent_to('verma.family@example.com')}")).json()
    assert minor == {
        "full_name": "Ishaan Verma",
        "school": "Lotus Public School",
        "grade": "Grade 10",
        "mun_count": 2,
        "events": ["SYM MUN 2025", "Chennai MUN 2026"],
        "under_18": True,
        "email": None,
        "parent_email": "verma.family@example.com",
    }
    adult = (await client.get(f"/v1/invites/{token_sent_to('nila@example.com')}")).json()
    assert (
        adult["under_18"] is False and adult["email"] == "nila@example.com" and adult["parent_email"] is None
    )

    expired = invites.make_token(await student("SYM-0101"), ttl_days=-1)
    gone = await client.get(f"/v1/invites/{expired}")
    assert gone.status_code == 410 and gone.json()["detail"]["code"] == "invite_expired"
    forged = token_sent_to("nila@example.com")[:-3] + "abc"
    assert (await client.get(f"/v1/invites/{forged}")).json()["detail"]["code"] == "invite_invalid"
    bad = await client.post(
        "/v1/auth/sign-up",
        json={
            "full_name": "Nila Raman",
            "email": "nila@example.com",
            "password": PASSWORD,
            "invite_token": expired,
        },
    )
    assert bad.status_code == 410

    page = await client.get(f"/invite/{token_sent_to('nila@example.com')}")
    assert page.status_code == 200 and "symedu://invite/" in page.text


async def test_adult_sign_up_from_an_invite_links_the_profile_and_activates_on_confirmation(
    admin_client: AdminClient, client: httpx.AsyncClient
) -> None:
    await load(ROWS)
    admin = await admin_client("super_admin")
    await admin.post("/admin/api/invites/send", json={"scope": "all"})
    token = token_sent_to("nila@example.com")

    signed_up = await client.post(
        "/v1/auth/sign-up",
        json={
            "full_name": "Nila Raman",
            "email": "nila@example.com",
            "password": PASSWORD,
            "invite_token": token,
        },
    )
    assert signed_up.status_code == 201, signed_up.text
    linked = await student("SYM-0102")
    assert linked.user_id is not None and linked.status == InviteStatus.INVITED
    verified = await client.post(
        "/v1/auth/verify-email", json={"email": "nila@example.com", "code": last_code("nila@example.com")}
    )
    assert verified.status_code == 200
    active = await student("SYM-0102")
    assert active.status == InviteStatus.ACTIVE and active.activated_at is not None

    headers = auth(verified.json())
    me = (await client.get("/v1/me", headers=headers)).json()
    assert me["institution"] == "Banyan Academy"  # filled from SYM's record
    history = (await client.get("/v1/me/history", headers=headers)).json()
    assert history == {"mun_count": 1, "events": ["SYM MUN 2025"]}
    used = await client.get(f"/v1/invites/{token}")
    assert used.status_code == 409 and used.json()["detail"]["code"] == "invite_used"


async def test_under_18_sign_up_waits_for_the_parent_then_becomes_active(
    admin_client: AdminClient, client: httpx.AsyncClient
) -> None:
    await load(ROWS)
    admin = await admin_client("super_admin")
    await admin.post("/admin/api/invites/send", json={"scope": "all"})
    token = token_sent_to("verma.family@example.com")

    body = {"full_name": "Ishaan Verma", "email": "ishaan@example.com", "password": PASSWORD, "age": 15}
    assert (await client.post("/v1/auth/sign-up", json=body | {"invite_token": token})).status_code == 201
    verified = await client.post(
        "/v1/auth/verify-email", json={"email": "ishaan@example.com", "code": last_code("ishaan@example.com")}
    )
    assert (await student("SYM-0101")).status == InviteStatus.CONSENT_PENDING
    headers = auth(verified.json())
    me = (await client.get("/v1/me", headers=headers)).json()
    # The consent code went straight to the family address the invite was sent to.
    assert me["consent_status"] == "pending" and me["parent_email"] == "verma.family@example.com"
    confirmed = await client.post(
        "/v1/me/consent/confirm", headers=headers, json={"code": last_code("verma.family@example.com")}
    )
    assert confirmed.status_code == 200
    assert (await student("SYM-0101")).status == InviteStatus.ACTIVE


async def test_declining_and_the_30_day_job_delete_contact_details(
    admin_client: AdminClient, client: httpx.AsyncClient
) -> None:
    await load(ROWS)
    admin = await admin_client("super_admin")
    await admin.post("/admin/api/invites/send", json={"scope": "all"})

    # A family says no from the link: only the anonymous count is left.
    token = token_sent_to("nila@example.com")
    assert (await client.post(f"/v1/invites/{token}/decline")).status_code == 204
    assert (await client.get(f"/v1/invites/{token}")).status_code == 404

    # No answer 30 days after the last invite: declined by the daily job.
    await age_invites("SYM-0101", 31)
    counts = await jobs.clean_up()
    assert counts["invites_declined"] == 1
    async with SessionLocal() as session:
        declined = list(
            await session.scalars(
                select(ImportedStudent).where(ImportedStudent.status == InviteStatus.DECLINED)
            )
        )
        left = list(
            await session.scalars(
                select(ImportedStudent.student_id).where(ImportedStudent.student_id.is_not(None))
            )
        )
    assert len(declined) == 2
    for row in declined:
        assert (row.student_id, row.full_name, row.email, row.phone, row.school, row.events) == (
            None,
            "",
            None,
            None,
            "",
            "",
        )
        assert row.declined_at is not None
    assert sorted(left) == ["SYM-0103", "SYM-0104"]
    # Nothing else is touched: a second run finds nobody.
    assert (await jobs.clean_up())["invites_declined"] == 0
    users = (await admin.get("/admin/api/dashboard/users")).json()
    assert users["by_status"]["declined"] == 2


async def test_test_users_are_never_invited(admin_client: AdminClient) -> None:
    await load(
        synthetic_csv("SYM-T001,Test Student 001,9,Test School,test001@example.com,,1,,,"), is_test=True
    )
    admin = await admin_client("super_admin")
    preview = (await admin.post("/admin/api/invites/preview", json={"scope": "all"})).json()
    assert preview["chosen"] == 0
    async with SessionLocal() as session:
        assert await session.scalar(select(Profile).limit(1)) is None
