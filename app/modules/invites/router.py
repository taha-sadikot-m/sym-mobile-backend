"""Invite links (founder C12): what the app fills in on sign-up, saying no, and the web page a link opens.

The token is the permission: it's signed, expires after 30 days and stops working once used or declined.
"""

import html
import re

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.core import ratelimit
from app.modules.auth.deps import Session, ip_of
from app.students import invites

router = APIRouter(tags=["invites"])

HOUR = 60 * 60
TOKEN = re.compile(r"^[A-Za-z0-9_-]{8,500}\.[A-Za-z0-9_-]{8,100}$")
PLAY_STORE = "https://play.google.com/store/apps/details?id=in.symedu.mun"


class InviteOut(BaseModel):
    full_name: str
    school: str
    grade: str
    mun_count: int
    events: list[str]
    under_18: bool
    email: str | None
    parent_email: str | None


def _error(error: invites.InviteError) -> HTTPException:
    return HTTPException(error.status, detail={"message": str(error), "code": error.code})


@router.get("/v1/invites/{token}")
async def read_invite(token: str, request: Request, session: Session) -> InviteOut:
    """What the app fills in on the sign-up screen. Only the login is left to choose."""
    await ratelimit.hit(f"invite:ip:{ip_of(request)}", limit=60, per_seconds=HOUR)
    try:
        student = await invites.student_for_token(session, token)
    except invites.InviteError as error:
        raise _error(error) from error
    found = invites.prefill(student)
    return InviteOut(**found.__dict__)


@router.post("/v1/invites/{token}/decline", status_code=status.HTTP_204_NO_CONTENT)
async def decline_invite(token: str, request: Request, session: Session) -> None:
    """The family doesn't want to join: SYM's record is reduced to an anonymous count at once."""
    await ratelimit.hit(f"invite:ip:{ip_of(request)}", limit=60, per_seconds=HOUR)
    try:
        student = await invites.student_for_token(session, token, lock=True)
    except invites.InviteError as error:
        raise _error(error) from error
    await invites.decline(session, student)
    await session.commit()


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Your invite · Speak Your Mind</title>
<style>
  body {{ margin: 0; background: #1a2030; color: #e9ecf3; font: 16px/1.6 system-ui, sans-serif; }}
  main {{ max-width: 480px; margin: 0 auto; padding: 48px 20px; }}
  h1 {{ font-size: 26px; margin: 0 0 8px; }}
  p {{ color: #b9c0cf; }}
  a.button {{ display: block; text-align: center; background: #f2c14e; color: #1a2030; font-weight: 700;
    padding: 14px; border-radius: 14px; text-decoration: none; margin: 24px 0 12px; }}
  a {{ color: #f2c14e; }}
</style>
</head>
<body>
<main>
<h1>Your Speak Your Mind invite</h1>
<p>Open the invite in the app to set up the login. The name, school and MUN history are already filled in.</p>
<a class="button" href="symedu://invite/{token}">Open in the app</a>
<p>Don't have the app yet? <a href="{store}">Get it on Google Play</a>, then come back and tap the button.</p>
</main>
</body>
</html>
"""


@router.get("/invite/{token}", response_class=HTMLResponse, include_in_schema=False)
async def invite_page(token: str) -> HTMLResponse:
    """Where an invite email's link lands when the app isn't set to open it directly."""
    if not TOKEN.match(token):
        return HTMLResponse("<p>This invite link isn’t valid.</p>", status_code=404)
    return HTMLResponse(PAGE.format(token=html.escape(token), store=PLAY_STORE))
