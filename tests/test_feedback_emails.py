"""Feedback by email (v3.2 part 6): an email after each scored session, "Email me my feedback reports",
one-click unsubscribe, the "Practise this again" page and the weekly parent summary. Emails go to the fake
sender (`email.outbox`); nothing is sent."""

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import func, select, update

from app.core import email
from app.core.db import SessionLocal
from app.main import app
from app.models import AppSetting, FeedbackReport, Profile, SentEmail
from app.models.base import utcnow
from app.notify import emails, feedback, links
from app.web.users import users
from tests.test_student_auth import PASSWORD, auth, signed_up_and_verified

Client = tuple[httpx.AsyncClient, dict[str, str], int]

PARENT = "parent@home.in"
EXPIRED = "This link doesn&#x27;t work any more"


@pytest.fixture
async def student() -> AsyncIterator[Client]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        headers = auth(await signed_up_and_verified(client))
        user_id = (await client.get("/v1/me", headers=headers)).json()["id"]
        email.outbox.clear()
        yield client, headers, user_id


def speech_report(
    client_id: str, overall: float = 72, *, minutes_ago: int = 5, **extra: Any
) -> dict[str, Any]:
    """A Chanakya take as the app saves it (src/features/reports/build.ts, reportFromAttempt)."""
    return {
        "client_id": client_id,
        "source": "chanakya",
        "ref_id": "sport",
        "reason_or_motion": "Why sport matters",
        "scores": {"overall": overall, "confidence": 80, "voice": 70, "content": 60},
        "report": {
            "kind": "speech",
            "attemptSource": "chanakya",
            "topic": "Why sport matters",
            "reasonId": "sport",
            "transcript": "Sport teaches teamwork.",
            "metrics": {
                "wordCount": 130,
                "fillersPerMinute": 1.0,
                "wordsPerMinute": 130,
                "timeUse": 0.95,
                "fillerWords": {"um": 2},
                "longPauses": 0,
            },
            "scores": {
                "overall": overall,
                "confidence": 80,
                "voiceTone": 70,
                "content": 60,
                "tip": "Open with your strongest example.",
                "bestLine": "Sport teaches you to lose well.",
                "betterVersion": {"quote": "um sport is good", "rewrite": "Sport builds character."},
            },
            "ai": {"grammar": [{"said": "he don't play", "better": "he doesn't play", "why": "agreement"}]},
        },
        "model_speech": {"quote": "um sport is good", "rewrite": "Sport builds character."},
        "created_at": (utcnow() - timedelta(minutes=minutes_ago)).isoformat(),
    } | extra


def debate_ai_report(client_id: str) -> dict[str, Any]:
    """A finished Debate vs AI (reportFromDebate)."""
    categories = [
        {
            "id": "argument",
            "label": "Argument",
            "score": 78,
            "strengths": ["Your main argument was clear."],
            "improvements": ["Back the claim with a number."],
            "why": "",
        },
        {
            "id": "rebuttal",
            "label": "Rebuttal",
            "score": 52,
            "strengths": ["You answered the first point."],
            "improvements": ["Answer their strongest point, not the easiest."],
            "why": "",
        },
    ]
    return {
        "client_id": client_id,
        "source": "debate_ai",
        "ref_id": client_id,
        "reason_or_motion": "Homework should be banned",
        "scores": {"overall": 64, "argument": 78, "rebuttal": 52},
        "report": {
            "kind": "debate_ai",
            "record": {
                "session": {"id": client_id, "turns": []},
                "analysis": {
                    "overallScore": 64,
                    "categories": categories,
                    "nextSteps": ["Prepare two rebuttals before you start."],
                    "keyMoments": [
                        {"kind": "weakest", "quote": "it is bad", "better": "It takes time from rest."}
                    ],
                },
            },
        },
        "created_at": (utcnow() - timedelta(minutes=5)).isoformat(),
    }


async def save(client: httpx.AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> str:
    saved = await client.post("/v1/reports", headers=headers, json=body)
    assert saved.status_code == 200, saved.text
    return str(saved.json()["id"])


def feedback_mail() -> list[email.Email]:
    return [item for item in email.outbox if item.subject.startswith("Your Speak Your Mind feedback")]


async def sent_rows(user_id: int) -> list[tuple[str, str, str | None]]:
    async with SessionLocal() as session:
        rows = await session.execute(
            select(SentEmail.kind, SentEmail.status, SentEmail.detail)
            .where(SentEmail.user_id == user_id)
            .order_by(SentEmail.created_at)
        )
        return [tuple(row) for row in rows]


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}" if parts.query else parts.path


# ---------- What each email says ----------


def test_a_speech_digest_has_three_good_things_three_fixes_and_the_model_line() -> None:
    body = speech_report("x")
    item = feedback.digest(
        source="chanakya",
        topic=body["reason_or_motion"],
        scores=body["scores"],
        report=body["report"],
        model_speech=body["model_speech"],
        ref_id="sport",
        full_report=True,
    )
    assert item is not None and item.score == 72 and item.section == "Chanakya"
    assert item.done_well == [
        "Your best line: “Sport teaches you to lose well.”",
        "Confidence was your strongest score (80).",
        "Hardly any filler words.",
    ]
    assert item.fixes == [
        "Open with your strongest example.",
        "Say “he doesn't play” instead of “he don't play”.",
        "Content is the score to lift next (60).",
    ]
    assert (item.model_line, item.model_from) == ("Sport builds character.", "um sport is good")
    assert (item.practise_path, item.practise_params) == (
        "chanakya/attempt",
        {"topic": "Why sport matters", "reason": "sport"},
    )
    # No overall score (or not a scored session): no email.
    assert (
        feedback.digest(
            source="chanakya",
            topic="t",
            scores={},
            report={},
            model_speech=None,
            ref_id=None,
            full_report=True,
        )
        is None
    )
    assert feedback.change_line(72, None).startswith("Your first scored session")
    assert feedback.change_line(72, 65) == "+7 since last time (65)."
    assert feedback.change_line(60, 65) == "−5 since last time (65)."


def test_a_locked_debate_report_only_shows_what_the_free_result_shows() -> None:
    body = debate_ai_report("debate-1")
    args = {
        "source": "debate_ai",
        "topic": body["reason_or_motion"],
        "scores": body["scores"],
        "report": body["report"],
        "model_speech": None,
        "ref_id": "debate-1",
    }
    locked = feedback.digest(**args, full_report=False, judge_reports_per_day=3)
    assert locked is not None
    assert locked.done_well == ["Argument: 78", "Rebuttal: 52"]
    assert locked.fixes[0] == "Prepare two rebuttals before you start."  # the one tip the app shows
    text = " ".join(locked.done_well + locked.fixes)
    assert "strongest point" not in text and "main argument" not in text  # the judge's notes stay locked
    assert locked.model_line is None and locked.note and "3 free a day" in locked.note
    full = feedback.digest(**args, full_report=True)
    assert full is not None and full.note is None
    assert "Your main argument was clear." in full.done_well
    assert "Answer their strongest point, not the easiest." in full.fixes
    assert full.model_line == "It takes time from rest."
    assert full.practise_path == "debate"


def test_week_summary_counts_scored_sessions() -> None:
    summary = feedback.summarise_week(
        [
            ("chanakya", "Sport", {"overall": 60}),
            ("chanakya", "Music", {"overall": 81}),
            ("mun", "Climate", {"overall": 70}),
            ("chanakya", "Hello", {}),  # no score: not counted
        ]
    )
    assert summary.sessions == 3 and summary.average == 70
    assert summary.by_section == {"Chanakya": 2, "MUN Single Player": 1}
    assert (summary.best_score, summary.best_topic) == (81, "Music")


# ---------- After a scored session ----------


async def test_a_scored_session_is_emailed_once_with_its_links(student: Client) -> None:
    client, headers, user_id = student
    await save(client, headers, speech_report("chanakya-1", 64, minutes_ago=30))
    report_id = await save(client, headers, speech_report("chanakya-2", 72))
    # Just finished (under 2 minutes ago): it waits for the next run.
    await save(client, headers, speech_report("chanakya-3", 75, minutes_ago=0))

    assert await emails.send_feedback_emails() == {"sent": 2, "skipped": 0, "failed": 0}
    first, second = feedback_mail()
    assert first.to == second.to == "riya@school.in"
    assert second.subject == "Your Speak Your Mind feedback: 72/100 on 'Why sport matters'"
    assert "+8 since last time (64)." in second.text
    assert "Instead of “um sport is good”, try: “Sport builds character.”" in second.text
    assert "Hi Riya," in second.text and "What you did well" in second.html

    practise = re.search(r"Practise this again: (\S+)", second.text)
    assert practise and practise.group(1).startswith("https://app.symedu.in/open/chanakya/attempt?")
    assert parse_qs(urlsplit(practise.group(1)).query) == {
        "topic": ["Why sport matters"],
        "reason": ["sport"],
    }
    page = await client.get(path_of(practise.group(1)))
    assert page.status_code == 200
    assert 'href="symedu://chanakya/attempt?topic=Why+sport+matters&amp;reason=sport"' in page.text
    report_link = re.search(r"Open the full report \(sign in needed\): (\S+)", second.text)
    assert report_link and report_link.group(1).endswith(f"/open/report/chanakya-2?serverId={report_id}")

    assert second.headers is not None
    unsubscribe = second.headers["List-Unsubscribe"].strip("<>")
    assert second.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert unsubscribe in second.text

    # Each report once, however often the job runs.
    assert await emails.send_feedback_emails() == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(feedback_mail()) == 2
    assert [status for _, status, _ in await sent_rows(user_id)] == ["sent", "sent"]


async def test_switching_feedback_emails_off_in_the_app_or_by_the_link(student: Client) -> None:
    client, headers, user_id = student
    assert (await client.get("/v1/me", headers=headers)).json()["email_reports"] is True
    off = await client.patch("/v1/me", headers=headers, json={"email_reports": False})
    assert off.status_code == 200 and off.json()["email_reports"] is False
    await save(client, headers, speech_report("chanakya-1"))
    assert await emails.send_feedback_emails() == {"sent": 0, "skipped": 1, "failed": 0}
    assert await sent_rows(user_id) == [("feedback_report", "skipped", "opted_out")]

    assert (await client.patch("/v1/me", headers=headers, json={"email_reports": True})).json()[
        "email_reports"
    ]
    await save(client, headers, speech_report("chanakya-2"))
    await emails.send_feedback_emails()
    (message,) = feedback_mail()
    assert message.headers is not None
    url = message.headers["List-Unsubscribe"].strip("<>")

    # The link shows a page with a button (so a mail scanner opening it changes nothing)...
    page = await client.get(path_of(url))
    assert page.status_code == 200 and "Stop feedback reports by email?" in page.text
    assert (await client.get("/v1/me", headers=headers)).json()["email_reports"] is True
    # ...and the button, or the email app's one-click unsubscribe, is a POST.
    done = await client.post(path_of(url))
    assert done.status_code == 200 and "unsubscribed" in done.text
    assert (await client.get("/v1/me", headers=headers)).json()["email_reports"] is False

    for bad in ("/email/unsubscribe?t=nonsense", "/email/unsubscribe"):
        assert EXPIRED in (await client.post(bad)).text
    # A token made for another purpose doesn't work here.
    summary_token = parse_qs(urlsplit(links.summary_url(user_id, PARENT)).query)["t"][0]
    assert EXPIRED in (await client.post(f"/email/unsubscribe?t={summary_token}")).text


async def test_unverified_inactive_capped_and_switched_off(
    student: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, user_id = student
    async with SessionLocal() as session:
        session.add(AppSetting(key="emails", value={"feedback_emails_per_day": 2}))
        await session.commit()
    for number in range(3):
        await save(client, headers, speech_report(f"chanakya-{number}"))
    assert await emails.send_feedback_emails() == {"sent": 2, "skipped": 1, "failed": 0}
    assert ("feedback_report", "skipped", "daily_cap") in await sent_rows(user_id)

    # Reports made before the job first saw them (an offline phone's queue, over 2 days old): no email.
    await save(client, headers, speech_report("old", minutes_ago=3 * 24 * 60))
    assert (await emails.send_feedback_emails())["sent"] == 0

    # Someone whose email isn't verified gets none (no unverified account can save reports today, so the
    # account is marked unverified after the report is saved).
    other = auth(await signed_up_and_verified(client, "kabir@school.in"))
    kabir = (await client.get("/v1/me", headers=other)).json()["id"]
    await save(client, other, speech_report("kabir-1"))
    async with SessionLocal() as session:
        await session.execute(update(users).where(users.c.id == kabir).values(is_email_verified=False))
        await session.commit()
    assert await emails.send_feedback_emails() == {"sent": 0, "skipped": 1, "failed": 0}
    assert await sent_rows(kabir) == [("feedback_report", "skipped", "unverified")]

    # Switched off in the admin console: the job does nothing.
    async with SessionLocal() as session:
        await session.execute(
            update(AppSetting).where(AppSetting.key == "emails").values(value={"feedback_emails": False})
        )
        await session.commit()
    await save(client, headers, speech_report("chanakya-9"))
    assert await emails.send_feedback_emails() == {"switched_off": True}


async def test_a_locked_debate_report_is_emailed_without_the_judges_notes(student: Client) -> None:
    client, headers, _ = student
    await save(client, headers, debate_ai_report("debate-1"))
    await emails.send_feedback_emails()
    (locked,) = feedback_mail()
    assert "Open it in the app (3 free a day)" in locked.text
    assert "main argument" not in locked.text and "/open/debate" in locked.text

    # Opened in the app (counted once for this debate) before the email went: the full report is emailed.
    opened = await client.post(
        "/v1/me/entitlements/use", headers=headers, json={"feature": "debate_pro_feedback", "ref": "debate-2"}
    )
    assert opened.status_code == 200
    await save(client, headers, debate_ai_report("debate-2"))
    await emails.send_feedback_emails()
    full = feedback_mail()[-1]
    assert "Your main argument was clear." in full.text and "free a day" not in full.text
    assert "The same as last time (64)." in full.text


# ---------- The parent's weekly summary ----------


async def test_a_parent_asks_for_the_weekly_summary_and_gets_it_on_monday(
    student: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers, _ = student
    asked = await client.post("/v1/me/consent", headers=headers, json={"parent_email": PARENT})
    assert asked.status_code == 200 and asked.json()["parent_summary"] is False
    consent = next(item for item in email.outbox if item.to == PARENT)
    link = re.search(r"(https://\S+/email/parent-summary\?t=\S+)", consent.text)
    assert link and "Send me the weekly summary" in consent.html
    assert "Send me the weekly summary" in (await client.get(path_of(link.group(1)))).text
    yes = await client.post(path_of(link.group(1)))
    assert yes.status_code == 200 and "next Monday" in yes.text
    assert (await client.get("/v1/me", headers=headers)).json()["parent_summary"] is True

    # Last week (Monday 30 November to Sunday 6 December, India time): two sessions.
    await save(client, headers, speech_report("tuesday", 61) | {"created_at": "2026-12-01T09:00:00+00:00"})
    await save(client, headers, speech_report("thursday", 79) | {"created_at": "2026-12-03T09:00:00+00:00"})
    # Sunday 6 December 23:00 India time is still last week; Monday 00:30 isn't.
    await save(client, headers, speech_report("sunday", 50) | {"created_at": "2026-12-06T17:30:00+00:00"})
    await save(client, headers, speech_report("monday", 99) | {"created_at": "2026-12-06T19:00:00+00:00"})

    monday_early = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)  # 07:30 India time
    monkeypatch.setattr(emails, "utcnow", lambda: monday_early)
    assert await emails.send_parent_summaries() == {"waiting": "Monday 08:00"}

    monday = datetime(2026, 12, 7, 3, 30, tzinfo=UTC)  # 09:00 India time
    monkeypatch.setattr(emails, "utcnow", lambda: monday)
    assert await emails.send_parent_summaries() == {"sent": 1, "skipped": 0, "failed": 0}
    summary = next(item for item in email.outbox if item.subject.startswith("Riya's week"))
    assert summary.to == PARENT and summary.subject == "Riya's week on Speak Your Mind: 3 scored sessions"
    assert "in the week of 30 November" in summary.text and "Average score: 63/100." in summary.text
    assert "Highlight: 79/100 on 'Why sport matters' (Chanakya)." in summary.text
    assert summary.headers is not None and "List-Unsubscribe" in summary.headers
    # Once a week, however often the job runs (and still from Tuesday).
    monkeypatch.setattr(emails, "utcnow", lambda: monday + timedelta(days=1))
    assert await emails.send_parent_summaries() == {"sent": 0, "skipped": 0, "failed": 0}

    # The parent stops it with the link in the summary.
    stop = summary.headers["List-Unsubscribe"].strip("<>")
    assert "the weekly summary" in (await client.get(path_of(stop))).text
    await client.post(path_of(stop))
    assert (await client.get("/v1/me", headers=headers)).json()["parent_summary"] is False
    assert (await client.get("/v1/me", headers=headers)).json()["email_reports"] is True


async def test_summary_rules(student: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers, user_id = student
    await client.post("/v1/me/consent", headers=headers, json={"parent_email": PARENT})
    link = links.summary_url(user_id, PARENT)
    # The link only works for the parent it was sent to: after the email changes, it does nothing.
    await client.post("/v1/me/consent", headers=headers, json={"parent_email": "mum@home.in"})
    assert EXPIRED in (await client.post(path_of(link))).text
    assert (await client.get("/v1/me", headers=headers)).json()["parent_summary"] is False
    await client.post(path_of(links.summary_url(user_id, "mum@home.in")))
    assert (await client.get("/v1/me", headers=headers)).json()["parent_summary"] is True
    # A new parent email switches it off again: the new parent asks for it themselves.
    changed = await client.post("/v1/me/consent", headers=headers, json={"parent_email": PARENT})
    assert changed.json()["parent_summary"] is False
    await client.post(path_of(links.summary_url(user_id, PARENT)))

    monday = datetime(2026, 12, 7, 3, 30, tzinfo=UTC)
    monkeypatch.setattr(emails, "utcnow", lambda: monday)
    # A week without practice: nothing is sent.
    assert await emails.send_parent_summaries() == {"sent": 0, "skipped": 1, "failed": 0}
    assert await sent_rows(user_id) == [("parent_summary", "skipped", "no_sessions")]
    # Turned 18: no more summaries.
    await save(client, headers, speech_report("week", 70) | {"created_at": "2026-12-08T09:00:00+00:00"})
    await client.patch("/v1/me", headers=headers, json={"age": 19})
    monkeypatch.setattr(emails, "utcnow", lambda: monday + timedelta(days=7))
    assert await emails.send_parent_summaries() == {"sent": 0, "skipped": 1, "failed": 0}
    assert ("parent_summary", "skipped", "over_18") in await sent_rows(user_id)


async def test_a_student_asks_for_the_summary_offer_to_be_emailed(student: Client) -> None:
    client, headers, _ = student
    missing = await client.post("/v1/me/parent-summary/ask", headers=headers)
    assert missing.status_code == 409 and missing.json()["detail"]["code"] == "parent_email_required"
    await client.post("/v1/me/consent", headers=headers, json={"parent_email": PARENT})
    asked = await client.post("/v1/me/parent-summary/ask", headers=headers)
    assert asked.status_code == 200 and asked.json() == {"sent_to": "pa••••@home.in"}
    offer = email.outbox[-1]
    assert offer.to == PARENT and offer.subject == "A weekly summary of Riya's practice?"
    assert "/email/parent-summary?t=" in offer.text
    for _ in range(2):
        await client.post("/v1/me/parent-summary/ask", headers=headers)
    assert (await client.post("/v1/me/parent-summary/ask", headers=headers)).status_code == 429


async def test_the_open_page_only_opens_app_screens() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        mun = await client.get("/open/mun")
        assert mun.status_code == 200 and 'href="symedu://mun"' in mun.text
        assert "play.google.com" in mun.text and "Open on the web" not in mun.text
        for bad in ("/open/admin", "/open/mun/../admin", "/open/javascript:alert(1)"):
            assert (await client.get(bad)).status_code == 404, bad
    assert links.app_path_allowed("report/chanakya-1") and not links.app_path_allowed("auth/login")


async def test_deleting_the_account_removes_the_email_log(student: Client) -> None:
    client, headers, user_id = student
    await save(client, headers, speech_report("chanakya-1"))
    await emails.send_feedback_emails()
    assert len(await sent_rows(user_id)) == 1
    deleted = await client.request("DELETE", "/v1/me", headers=headers, json={"password": PASSWORD})
    assert deleted.status_code == 204
    async with SessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(SentEmail)) == 0
        assert await session.scalar(select(func.count()).select_from(FeedbackReport)) == 0
        assert await session.get(Profile, user_id) is None
