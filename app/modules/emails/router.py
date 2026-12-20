"""Email links (v3.2 part 6): unsubscribe, a parent asking for the weekly summary, the page that opens the
app from an email, and the student asking their parent whether they'd like the summary.

The unsubscribe and summary pages first show a button, and only its POST changes anything: mail scanners open
every link in an email, and a plain visit must not switch anything off. The POST also accepts one-click
unsubscribe from Gmail and Yahoo (RFC 8058, `List-Unsubscribe-Post`).
"""

import html
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import update

from app.core import email, ratelimit, signing
from app.core.config import get_settings
from app.models import Profile
from app.modules.auth.deps import CurrentStudent, Session
from app.modules.me.safety import needs_consent
from app.notify import emails, feedback, links

router = APIRouter(tags=["emails"])

HOUR = 60 * 60
DAY = 24 * HOUR
PLAY_STORE = "https://play.google.com/store/apps/details?id=in.symedu.mun"

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title} · Speak Your Mind</title>
<style>
  body {{ margin: 0; background: #1a2030; color: #e9ecf3; font: 16px/1.6 system-ui, sans-serif; }}
  main {{ max-width: 480px; margin: 0 auto; padding: 48px 20px; }}
  h1 {{ font-size: 26px; margin: 0 0 8px; }}
  p {{ color: #b9c0cf; }}
  a.button, button {{ display: block; width: 100%; box-sizing: border-box; text-align: center;
    background: #f2c14e; color: #1a2030; font: 700 16px system-ui, sans-serif; padding: 14px; border: 0;
    border-radius: 14px; text-decoration: none; margin: 24px 0 12px; cursor: pointer; }}
  a {{ color: #f2c14e; }}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
{body}
</main>
</body>
</html>
"""


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(title=html.escape(title), body=body), status_code=status_code)


def _expired() -> HTMLResponse:
    return _page(
        "This link doesn't work any more",
        "<p>It may be old or copied wrongly. In the app, the same settings are in "
        "My Growth → Preferences.</p>",
        status.HTTP_400_BAD_REQUEST,
    )


def _form(action: str, token: str, label: str) -> str:
    target = html.escape(f"{action}?{urlencode({'t': token})}")
    return f'<form method="post" action="{target}"><button type="submit">{html.escape(label)}</button></form>'


UNSUBSCRIBED = {
    "feedback": "You won't get feedback reports by email any more. You can switch them back on in the app: "
    "My Growth → Preferences → Email me my feedback reports.",
    "parent_summary": "You won't get the weekly summary any more.",
}


@router.get("/email/unsubscribe", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe_page(t: str = "") -> HTMLResponse:
    try:
        _, kind = links.read_unsubscribe(t)
    except signing.BadToken:
        return _expired()
    what = "feedback reports by email" if kind == "feedback" else "the weekly summary"
    return _page("Unsubscribe", f"<p>Stop {what}?</p>" + _form("/email/unsubscribe", t, "Unsubscribe"))


@router.post("/email/unsubscribe", response_class=HTMLResponse, include_in_schema=False)
async def unsubscribe(session: Session, t: str = "") -> HTMLResponse:
    """Also the one-click unsubscribe target of the List-Unsubscribe header (the signed token is the
    permission, so there's no rate limit: Gmail's servers send many at once)."""
    try:
        user_id, kind = links.read_unsubscribe(t)
    except signing.BadToken:
        return _expired()
    values = {"email_reports": False} if kind == "feedback" else {"parent_summary": False}
    await session.execute(update(Profile).where(Profile.user_id == user_id).values(**values))
    await session.commit()
    return _page("You're unsubscribed", f"<p>{html.escape(UNSUBSCRIBED[kind])}</p>")


@router.get("/email/parent-summary", response_class=HTMLResponse, include_in_schema=False)
async def summary_page(t: str = "") -> HTMLResponse:
    try:
        links.read_summary(t)
    except signing.BadToken:
        return _expired()
    return _page(
        "A weekly summary",
        "<p>Every Monday: the number of practice sessions, the scores and one highlight. "
        "Every summary has a link to stop it.</p>"
        + _form("/email/parent-summary", t, "Send me the weekly summary"),
    )


@router.post("/email/parent-summary", response_class=HTMLResponse, include_in_schema=False)
async def summary_yes(session: Session, t: str = "") -> HTMLResponse:
    try:
        user_id, address = links.read_summary(t)
    except signing.BadToken:
        return _expired()
    profile = await session.get(Profile, user_id)
    # Only for the parent the link was sent to: a changed parent email needs a new link.
    if profile is None or (profile.parent_email or "").strip().lower() != address:
        return _expired()
    profile.parent_summary = True
    await session.commit()
    return _page("Thank you", "<p>The first summary comes next Monday morning.</p>")


@router.get("/open/{path:path}", response_class=HTMLResponse, include_in_schema=False)
async def open_in_app(path: str, request: Request) -> HTMLResponse:
    """Where an email's "Practise this again" and "Open the full report" land: a button that opens the app on
    that screen (signing in first if needed), and the web app when one is configured."""
    if not links.app_path_allowed(path):
        return _page("This link isn't valid", "<p>Open Speak Your Mind to carry on.</p>", 404)
    where = "/".join(quote(part, safe="") for part in path.split("/"))
    query = urlencode([(key, value[:300]) for key, value in request.query_params.multi_items()][:10])
    tail = f"{where}?{query}" if query else where
    web = get_settings().web_app_url.rstrip("/")
    body = (
        "<p>Open Speak Your Mind to carry on where your feedback left off. You may need to sign in first.</p>"
        f'<a class="button" href="{html.escape(f"{links.APP_SCHEME}://{tail}")}">Open in the app</a>'
        + (f'<p><a href="{html.escape(f"{web}/{tail}")}">Open on the web instead</a></p>' if web else "")
        + f'<p>Don\'t have the app yet? <a href="{PLAY_STORE}">Get it on Google Play</a>.</p>'
    )
    return _page("Speak Your Mind", body)


# ---------- The student asks a parent ----------


class AskedOut(BaseModel):
    sent_to: str = Field(description="The parent's email, partly hidden")


def _masked(address: str) -> str:
    name, _, domain = address.partition("@")
    return f"{name[:2]}{'•' * max(1, len(name) - 2)}@{domain}"


@router.post("/v1/me/parent-summary/ask")
async def ask_parent_for_summary(student: CurrentStudent) -> AskedOut:
    """Under-18s: email the parent on the profile, offering the weekly summary. Nothing is sent to the parent
    after that unless they follow the link."""
    profile = student.profile
    if not profile.parent_email or not needs_consent(profile):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "message": "Add your parent's email first (My Growth → Parent consent).",
                "code": "parent_email_required",
            },
        )
    await ratelimit.hit(f"parent-summary-ask:{student.id}", limit=3, per_seconds=DAY)
    await email.send(
        feedback.summary_invite_email(
            to=profile.parent_email,
            student=student.user.full_name,
            link=links.summary_url(student.id, profile.parent_email),
            sender=emails.sender(),
        )
    )
    return AskedOut(sent_to=_masked(profile.parent_email))
