"""Sending email. Uses Resend when a key is configured; otherwise logs the message (local development)
and keeps it in `outbox` so tests can read the codes that would have been sent."""

import html
import logging
from collections import deque
from dataclasses import dataclass, field

import httpx

from app.core.config import get_settings

log = logging.getLogger("sym.email")

RESEND_URL = "https://api.resend.com/emails"
RESEND_BATCH_URL = "https://api.resend.com/emails/batch"
RESEND_BATCH_SIZE = 100  # Resend's limit per batch call


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    html: str
    # Another sender address (feedback reports come from FEEDBACK_FROM_EMAIL); None: RESEND_FROM_EMAIL.
    sender: str | None = None
    # Extra headers, e.g. List-Unsubscribe for one-click unsubscribe in Gmail and Yahoo.
    headers: dict[str, str] | None = field(default=None, hash=False, compare=False)


# The last few messages, for tests and local debugging (bounded so a long-running server never grows it).
outbox: deque[Email] = deque(maxlen=50)


def consent_email(*, to: str, student: str, code: str, summary_link: str | None = None) -> Email:
    """Sent to a parent or guardian: the code they share with the student to agree to live debates, and
    (v3.2 part 6) a link to ask for a short weekly summary of the student's practice."""
    first = student.split(" ")[0] if student else "Your child"
    subject = f"{code} — {first} is asking to join live debates on Speak Your Mind"
    lead = (
        f"{first} uses Speak Your Mind, SYM Education's practice app for debate and Model UN. "
        "Live 1:1 debates let them debate another student of a similar age by voice, with an AI judge. "
        "Recordings are never stored, students can't chat with each other, "
        "and anyone can be reported or blocked."
    )
    ask = f"If you agree, give {first} this code to enter in the app:"
    footer = "It expires in 15 minutes. If you don't agree, ignore this email and live debates stay off."
    summary = (
        f"Would you like a short summary of {first}'s practice every Monday (sessions, scores, one "
        "highlight)? It's off unless you ask for it:"
    )
    text = f"Hello,\n\n{lead}\n\n{ask}\n\n{code}\n\n{footer}"
    if summary_link:
        text += f"\n\n{summary}\n{summary_link}"
    text += "\n\nSpeak Your Mind · SYM Education"
    body = (
        '<div style="font-family:Inter,Arial,sans-serif;max-width:480px;margin:auto;color:#0f1b33">'
        f"<p>Hello,</p><p>{html.escape(lead)}</p><p>{html.escape(ask)}</p>"
        '<p style="font-size:32px;letter-spacing:8px;font-weight:700;color:#012a6c;background:#f5f6fa;'
        f'padding:16px;text-align:center;border-radius:12px">{code}</p>'
        f'<p style="color:#6b7280;font-size:13px">{html.escape(footer)}</p>'
        + (
            f"<p>{html.escape(summary)} "
            f'<a href="{html.escape(summary_link)}">Send me the weekly summary</a></p>'
            if summary_link
            else ""
        )
        + "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(to=to, subject=subject, text=text, html=body)


def code_email(*, to: str, name: str, code: str, purpose: str) -> Email:
    first = name.split(" ")[0] if name else "there"
    if purpose == "verify_email":
        subject = f"{code} is your Speak Your Mind code"
        lead = "Enter this code in the app to confirm your email address."
    else:
        subject = f"{code} — reset your Speak Your Mind password"
        lead = "Enter this code in the app to choose a new password."
    footer = "It expires in 15 minutes. If you didn’t ask for this, you can ignore this email."
    text = f"Hi {first},\n\n{lead}\n\n{code}\n\n{footer}\n\nSpeak Your Mind"
    body = (
        '<div style="font-family:Inter,Arial,sans-serif;max-width:480px;margin:auto;color:#0f1b33">'
        f"<p>Hi {html.escape(first)},</p><p>{lead}</p>"
        '<p style="font-size:32px;letter-spacing:8px;font-weight:700;color:#012a6c;background:#f5f6fa;'
        f'padding:16px;text-align:center;border-radius:12px">{code}</p>'
        f'<p style="color:#6b7280;font-size:13px">{footer}</p><p>Speak Your Mind</p></div>'
    )
    return Email(to=to, subject=subject, text=text, html=body)


def invite_email(
    *, to: str, student: str, school: str, mun_count: int, link: str, for_parent: bool, days: int
) -> Email:
    """An invite to an imported student (founder C12). Under-18s: written to the parent, asking consent."""
    first = student.split(" ")[0] if student else "Your child"
    events = f"{mun_count} Model UN conference{'s' if mun_count != 1 else ''}" if mun_count else "Model UN"
    at = f" from {school}" if school else ""
    app = (
        "Speak Your Mind is SYM Education's practice app for public speaking, debate and Model UN. "
        "An AI coach listens to each speech and gives feedback, explained in English, Tamil or Hindi."
    )
    if for_parent:
        subject = f"{first} is invited to Speak Your Mind, SYM's practice app"
        greeting = "Hello,"
        paragraphs = [
            f"{first}{at} took part in {events} with SYM Education. {app}",
            f"Because {first} is under 18, we need your consent first. Open this link on {first}'s phone "
            "to set up a login. Their name, school and MUN history are already filled in.",
        ]
        after = [
            "After signing up, the app asks for a parent's email and sends you a 6-digit code. "
            f"Giving {first} that code is your consent. Nothing about them is used until you agree.",
            f"If you'd rather {first} didn't join, ignore this email. We remind you at most twice, and if "
            "we don't hear back we delete your contact details 30 days after the last reminder.",
        ]
    else:
        subject = "You're invited to Speak Your Mind, SYM's practice app"
        greeting = f"Hi {first},"
        paragraphs = [
            f"You took part in {events} with SYM Education. {app}",
            "Open this link on your phone to set up your login. Your name, school and MUN history are "
            "already filled in.",
        ]
        after = [
            "If you'd rather not join, ignore this email. We remind you at most twice, and if we don't "
            "hear back we delete your contact details 30 days after the last reminder.",
        ]
    footer = f"The link works for {days} days. SYM never sells or shares student data."
    text = "\n\n".join([greeting, *paragraphs, link, *after, footer, "Speak Your Mind · SYM Education"])
    button = (
        f'<p style="text-align:center;margin:24px 0"><a href="{html.escape(link)}" '
        'style="background:#012a6c;color:#ffffff;padding:14px 24px;border-radius:12px;'
        'text-decoration:none;font-weight:700">Set up the login</a></p>'
    )
    body = (
        '<div style="font-family:Inter,Arial,sans-serif;max-width:520px;margin:auto;color:#0f1b33">'
        f"<p>{html.escape(greeting)}</p>"
        + "".join(f"<p>{html.escape(item)}</p>" for item in paragraphs)
        + button
        + "".join(f"<p>{html.escape(item)}</p>" for item in after)
        + f'<p style="color:#6b7280;font-size:13px">{html.escape(footer)}</p>'
        "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(to=to, subject=subject, text=text, html=body)


def _plain_email(
    *, to: str, subject: str, paragraphs: list[str], link: tuple[str, str] | None = None
) -> Email:
    """A short email of plain paragraphs and, optionally, one button."""
    text = "\n\n".join(paragraphs + ([f"{link[0]}: {link[1]}"] if link else []))
    text += "\n\nSpeak Your Mind · SYM Education"
    button = (
        f'<p><a href="{html.escape(link[1])}" style="display:inline-block;background:#012a6c;color:#ffffff;'
        'padding:12px 20px;border-radius:10px;text-decoration:none;font-weight:600">'
        f"{html.escape(link[0])}</a></p>"
        if link
        else ""
    )
    body = (
        '<div style="font-family:Inter,Arial,sans-serif;max-width:480px;margin:auto;color:#0f1b33">'
        + "".join(f"<p>{html.escape(paragraph)}</p>" for paragraph in paragraphs)
        + button
        + "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(to=to, subject=subject, text=text, html=body)


def _resend_payload(message: Email) -> dict[str, object]:
    settings = get_settings()
    payload: dict[str, object] = {
        "from": f"{settings.email_from_name} <{message.sender or settings.resend_from_email}>",
        "to": [message.to],
        "subject": message.subject,
        "text": message.text,
        "html": message.html,
    }
    if message.headers:
        payload["headers"] = dict(message.headers)
    return payload


def _resend_ready() -> bool:
    settings = get_settings()
    configured = bool(settings.resend_api_key and settings.resend_from_email)
    return settings.email_delivery == "resend" and configured


async def send_many(messages: list[Email]) -> list[bool]:
    """Send several emails with Resend's batch call (100 per request). Never raises.

    Returns, per message, whether it was handed over: to Resend, or, on a developer's machine without Resend,
    to the log (so local invite flows can be tried end to end). On staging or production without Resend,
    nothing counts as sent.
    """
    settings = get_settings()
    outbox.extend(messages)
    if not _resend_ready():
        if settings.is_deployed:
            log.error("%d emails not sent: Resend isn't configured", len(messages))
            return [False] * len(messages)
        for message in messages:
            log.warning("Email not sent (EMAIL_DELIVERY=log) to %s: %s", message.to, message.subject)
        return [True] * len(messages)
    results: list[bool] = []
    async with httpx.AsyncClient(timeout=20) as client:
        for start in range(0, len(messages), RESEND_BATCH_SIZE):
            chunk = messages[start : start + RESEND_BATCH_SIZE]
            payload = [_resend_payload(item) for item in chunk]
            try:
                response = await client.post(
                    RESEND_BATCH_URL,
                    headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                    json=payload,
                )
                ok = response.status_code < 300
                if not ok:
                    log.error("Resend refused a batch (%s): %s", response.status_code, response.text[:300])
            except httpx.HTTPError as error:
                log.error("Couldn't reach Resend: %s", error)
                ok = False
            results.extend([ok] * len(chunk))
    return results


def parent_payment_email(*, to: str, student: str, plan: str, price_line: str, url: str) -> Email:
    """Ask a parent to pay (founder C6d): the parent pays on Razorpay's page; the app switches on itself."""
    first = student.split(" ")[0] if student else "Your child"
    return _plain_email(
        to=to,
        subject=f"{first} is asking for {plan} on Speak Your Mind",
        paragraphs=[
            "Hello,",
            f"{first} practises speaking, debate and Model UN on Speak Your Mind, SYM Education's app, "
            f"and has asked you for {plan}.",
            price_line,
            "If you agree, pay on Razorpay's secure page (UPI, cards or net banking). The plan switches on "
            f"in {first}'s app by itself. If you don't agree, ignore this email; nothing is charged.",
        ],
        link=("Review and pay", url),
    )


def trial_reminder_email(*, to: str, student: str, plan: str, ends_on: str, price_line: str) -> Email:
    """Sent to the parent of an under-18 two days before a free trial ends (founder C6e)."""
    first = student.split(" ")[0] if student else "Your child"
    return _plain_email(
        to=to,
        subject=f"{first}'s free trial of {plan} ends on {ends_on}",
        paragraphs=[
            "Hello,",
            f"{first}'s free trial of {plan} on Speak Your Mind ends on {ends_on}.",
            price_line,
            f"To stop it, cancel in the app (My Growth → Plans) or in Google Play before {ends_on}. "
            "The plan stays on until the end of the period already paid for.",
        ],
    )


async def send(message: Email) -> bool:
    """Send an email; never raises (a failed email must not break sign-up or sign-in)."""
    settings = get_settings()
    outbox.append(message)
    if not _resend_ready():
        if settings.is_deployed:
            log.error("Email not sent: Resend isn't configured (EMAIL_DELIVERY=%s)", settings.email_delivery)
        else:
            log.warning(
                "Email not sent (EMAIL_DELIVERY=log) to %s: %s\n%s", message.to, message.subject, message.text
            )
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(
                RESEND_URL,
                headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                json=_resend_payload(message),
            )
        if response.status_code >= 300:
            log.error("Resend refused an email (%s): %s", response.status_code, response.text[:300])
            return False
        return True
    except httpx.HTTPError as error:
        log.error("Couldn't reach Resend: %s", error)
        return False
