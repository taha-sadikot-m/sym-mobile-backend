"""What a feedback email says (v3.2 part 6), from a saved report (app.models.FeedbackReport).

The app saves each report as it showed it (mobile app, src/features/reports/build.ts), so this reads those
shapes: a Chanakya or Academy recording (`kind: speech`), a MUN Single Player report (`kind: mun`), a debate
against the AI (`kind: debate_ai`) and a live 1 vs 1 debate written by the server (`kind: live`). Anything
missing is left out rather than guessed; a report without an overall score gets no email.

A debate's full judge report is a paid or counted feature (3 free a day), so unless the student opened it (or
has a plan) the email only holds what the free result shows: the scores and one tip.

Pure functions, unit-tested in tests/test_feedback_emails.py.
"""

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from app.core.email import Email
from app.notify import links

SCORED_SOURCES = ("chanakya", "academy", "debate", "debate_ai", "mun")
# Sources compared for "the change since last time".
GROUPS: dict[str, tuple[str, ...]] = {
    "chanakya": ("chanakya", "academy"),
    "academy": ("chanakya", "academy"),
    "debate": ("debate", "debate_ai"),
    "debate_ai": ("debate", "debate_ai"),
    "mun": ("mun",),
}
SECTIONS = {
    "chanakya": "Chanakya",
    "academy": "MUN Academy",
    "debate": "1 vs 1 debate",
    "debate_ai": "Debate vs AI",
    "mun": "MUN Single Player",
}
DEBATE_LABELS = {
    "argument": "Argument strength",
    "rebuttal": "Rebuttal & clash",
    "evidence": "Evidence & reasoning",
    "structure": "Structure",
    "delivery": "Delivery & clarity",
}
SPEECH_LABELS = {"confidence": "Confidence", "voiceTone": "Voice and tone", "content": "Content"}
MAX_ITEMS = 3


@dataclass(frozen=True)
class Digest:
    source: str
    section: str
    topic: str
    score: int
    done_well: list[str]
    fixes: list[str]
    # Chanakya's model line: a stronger way to say something the student said (`model_from`).
    model_line: str | None
    model_from: str | None
    practise_path: str
    practise_params: dict[str, str] = field(default_factory=dict)
    # Set when the full judge report wasn't opened: what to do to read it.
    note: str | None = None


def _text(value: Any, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    clean = re.sub(r"\s+", " ", value).strip()
    if not clean:
        return None
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _pick(items: Sequence[str | None]) -> list[str]:
    """The first three distinct, non-empty lines."""
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
        if len(out) == MAX_ITEMS:
            break
    return out


def _quoted(text: str | None) -> str | None:
    return f"“{text}”" if text else None


# ---------- Each kind of report ----------


def _speech(
    report: dict[str, Any], model_speech: dict[str, Any]
) -> tuple[list[str], list[str], str | None, str | None]:
    scores = _dict(report.get("scores"))
    metrics = _dict(report.get("metrics"))
    grammar = _list(_dict(report.get("ai")).get("grammar"))
    skills = sorted(
        (
            (label, value)
            for key, label in SPEECH_LABELS.items()
            if (value := _number(scores.get(key))) is not None
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )
    words = _number(metrics.get("wordCount")) or 0
    fillers_per_min = _number(metrics.get("fillersPerMinute"))
    pace = _number(metrics.get("wordsPerMinute"))
    time_use = _number(metrics.get("timeUse"))
    filler_count = sum(int(v) for v in _dict(metrics.get("fillerWords")).values() if _number(v) is not None)
    pauses = _number(metrics.get("longPauses")) or 0

    best = _text(scores.get("bestLine"), 160)
    done = [
        f"Your best line: {_quoted(best)}" if best else None,
        f"{skills[0][0]} was your strongest score ({round(skills[0][1])})." if skills else None,
        "Hardly any filler words."
        if words and fillers_per_min is not None and fillers_per_min <= 2
        else None,
        f"A clear pace: {round(pace)} words a minute." if words and pace and 110 <= pace <= 160 else None,
        "You used your time well." if time_use is not None and 0.85 <= time_use <= 1.15 else None,
    ]
    grammar_fixes = [
        f"Say {_quoted(_text(_dict(item).get('better'), 120))} "
        f"instead of {_quoted(_text(_dict(item).get('said'), 120))}."
        for item in grammar[:2]
        if _text(_dict(item).get("better")) and _text(_dict(item).get("said"))
    ]
    weakest = skills[-1] if len(skills) > 1 and skills[-1][1] < skills[0][1] else None
    fixes = [
        _text(scores.get("tip")),
        *grammar_fixes,
        f"Cut the filler words ({filler_count} this time)."
        if fillers_per_min is not None and fillers_per_min > 4
        else None,
        f"{weakest[0]} is the score to lift next ({round(weakest[1])})." if weakest else None,
        "Fewer long pauses: plan your next point while you finish this one." if pauses >= 2 else None,
    ]
    better = _dict(scores.get("betterVersion")) or model_speech
    return (
        _pick(done),
        _pick(fixes),
        _text(better.get("rewrite"), 300),
        _text(better.get("quote"), 200),
    )


def _mun(
    report: dict[str, Any], model_speech: dict[str, Any]
) -> tuple[list[str], list[str], str | None, str | None]:
    feedback = _dict(report.get("report"))
    gsl = _dict(_dict(feedback.get("mun")).get("gsl"))
    categories = sorted(
        (_dict(item) for item in _list(feedback.get("categories"))),
        key=lambda item: _number(item.get("score")) or 0,
    )
    done = [_text(gsl.get("strongest"))] + [
        _text(strength) for item in reversed(categories) for strength in _list(item.get("strengths"))[:1]
    ]
    fixes = (
        [_text(gsl.get("weakest"))]
        + [_text(action) for action in _list(feedback.get("improvementActions"))]
        + [_text(fix) for item in categories for fix in _list(item.get("improvements"))[:1]]
    )
    phrases = _list(model_speech.get("betterPhrases")) or _list(gsl.get("better_phrases"))
    phrase = _dict(phrases[0]) if phrases else {}
    return _pick(done), _pick(fixes), _text(phrase.get("rewrite"), 300), _text(phrase.get("quote"), 200)


def _scored_categories(categories: list[Any]) -> list[tuple[str, int, dict[str, Any]]]:
    out = []
    for raw in categories:
        item = _dict(raw)
        score = _number(item.get("score"))
        label = _text(item.get("label")) or DEBATE_LABELS.get(str(item.get("id")))
        if score is not None and label:
            out.append((label, round(score), item))
    return sorted(out, key=lambda entry: entry[1], reverse=True)


def _locked(
    categories: list[tuple[str, int, dict[str, Any]]], tip: str | None
) -> tuple[list[str], list[str]]:
    """Only what the free result shows: the round scores and one tip."""
    done = [f"{label}: {score}" for label, score, _ in categories[:MAX_ITEMS]]
    lowest = list(reversed(categories))[: MAX_ITEMS - (1 if tip else 0)]
    fixes: list[str | None] = [tip]
    fixes += [f"{label}: {score}. The full judge report explains why." for label, score, _ in lowest]
    return _pick(done), _pick(fixes)


def _debate_ai(report: dict[str, Any], full: bool) -> tuple[list[str], list[str], str | None, str | None]:
    analysis = _dict(_dict(report.get("record")).get("analysis"))
    categories = _scored_categories(_list(analysis.get("categories")))
    steps = [_text(step) for step in _list(analysis.get("nextSteps"))]
    if not full:
        tip = (
            steps[0]
            if steps
            else next(
                (_text(fix) for _, _, item in categories for fix in _list(item.get("improvements"))[:1]), None
            )
        )
        done, fixes = _locked(categories, tip)
        return done, fixes, None, None
    well = [_text(strength) for _, _, item in categories for strength in _list(item.get("strengths"))[:1]]
    work = [_text(fix) for _, _, item in reversed(categories) for fix in _list(item.get("improvements"))[:1]]
    weakest = next(
        (
            _dict(moment)
            for moment in _list(analysis.get("keyMoments"))
            if _dict(moment).get("kind") == "weakest"
        ),
        {},
    )
    return (
        _pick(well),
        _pick(work + steps),
        _text(weakest.get("better"), 300),
        _text(weakest.get("quote"), 200),
    )


def _live(report: dict[str, Any], full: bool) -> tuple[list[str], list[str], str | None, str | None]:
    private = _dict(report.get("report"))
    categories = _scored_categories(_list(private.get("scorecard")) or _list(report.get("categories")))
    steps = [_text(step) for step in _list(private.get("nextSteps"))]
    mistakes = [_dict(item) for item in _list(private.get("mistakes"))]
    if not full or not private:
        tip = steps[0] if steps else (_text(mistakes[0].get("note")) if mistakes else None)
        done, fixes = _locked(categories, tip)
        return done, fixes, None, None
    well = [_text(_dict(item).get("note")) for item in _list(private.get("strengths"))]
    work = [_text(item.get("note")) for item in mistakes] + steps
    first = next((item for item in mistakes if _text(item.get("better"))), {})
    return _pick(well), _pick(work), _text(first.get("better"), 300), _text(first.get("quote"), 200)


def digest(
    *,
    source: str,
    topic: str,
    scores: dict[str, Any],
    report: dict[str, Any],
    model_speech: dict[str, Any] | None,
    ref_id: str | None,
    full_report: bool,
    judge_reports_per_day: int = 3,
) -> Digest | None:
    """The email's content, or None when this report gets no email (not a scored session, or no score)."""
    overall = _number(_dict(scores).get("overall"))
    if source not in SCORED_SOURCES or overall is None:
        return None
    report = _dict(report)
    model = _dict(model_speech)
    note = None
    if source in ("chanakya", "academy"):
        done, fixes, line, said = _speech(report, model)
        reason = _text(report.get("reasonId"), 60) or (ref_id if ref_id and ref_id != "hello" else None)
        path, params = (
            ("chanakya/attempt", {"topic": topic[:200], **({"reason": reason} if reason else {})})
            if source == "chanakya"
            else ("academy", {})
        )
    elif source == "mun":
        done, fixes, line, said = _mun(report, model)
        path, params = "mun", {}
    elif source == "debate_ai":
        done, fixes, line, said = _debate_ai(report, full_report)
        path, params = "debate", {}
    else:
        done, fixes, line, said = _live(report, full_report)
        path, params = "mydebate", {}
    if source in ("debate", "debate_ai") and not full_report:
        note = (
            "Your full judge report explains every score and gives you better lines to use. Open it in the "
            f"app ({judge_reports_per_day} free a day)."
        )
    if not done:
        done = ["You finished a scored session. That's how speaking gets easier."]
    return Digest(
        source=source,
        section=SECTIONS[source],
        topic=_text(topic, 120) or SECTIONS[source],
        score=round(overall),
        done_well=done,
        fixes=fixes,
        model_line=line,
        model_from=said if line else None,
        practise_path=path,
        practise_params=params,
        note=note,
    )


def change_line(score: int, previous: int | None) -> str:
    if previous is None:
        return "Your first scored session here: it's the one to beat."
    if score == previous:
        return f"The same as last time ({previous})."
    sign = "+" if score > previous else "−"
    return f"{sign}{abs(score - previous)} since last time ({previous})."


def subject(item: Digest) -> str:
    topic = item.topic if len(item.topic) <= 60 else item.topic[:59].rstrip() + "…"
    return f"Your Speak Your Mind feedback: {item.score}/100 on '{topic}'"


# ---------- The emails ----------

STYLE = "font-family:Inter,Arial,sans-serif;max-width:520px;margin:auto;color:#0f1b33"
MUTED = "color:#6b7280;font-size:13px"
BUTTON = (
    "display:inline-block;background:#012a6c;color:#ffffff;padding:12px 20px;border-radius:10px;"
    "text-decoration:none;font-weight:600"
)


def _bullets_html(title: str, items: list[str]) -> str:
    if not items:
        return ""
    rows = "".join(f"<li>{html.escape(item)}</li>" for item in items)
    heading = f"<p style='margin-bottom:4px'><strong>{html.escape(title)}</strong></p>"
    return f"{heading}<ul style='margin-top:0'>{rows}</ul>"


def _unsubscribe_html(why: str, url: str) -> str:
    return f'<p style="{MUTED}">{html.escape(why)} <a href="{html.escape(url)}">Unsubscribe</a></p>'


def _bullets_text(title: str, items: list[str]) -> str:
    return f"{title}\n" + "\n".join(f"- {item}" for item in items) if items else ""


def feedback_email(
    *,
    to: str,
    name: str,
    item: Digest,
    previous: int | None,
    practise_url: str,
    report_url: str,
    unsubscribe_url: str,
    sender: str | None,
) -> Email:
    first = name.split(" ")[0] if name else "there"
    change = change_line(item.score, previous)
    model = (
        (
            f"Instead of {_quoted(item.model_from)}, try: {_quoted(item.model_line)}"
            if item.model_from
            else _quoted(item.model_line)
        )
        if item.model_line
        else None
    )
    why = (
        "You get this email because “Email me my feedback reports” is on. Switch it off in the app "
        "(My Growth → Preferences) or unsubscribe:"
    )
    text_parts = [
        f"Hi {first},",
        f"{item.section} · {item.topic}\n{item.score}/100. {change}",
        _bullets_text("What you did well", item.done_well),
        _bullets_text("What to work on next", item.fixes),
        f"Model line\n{model}" if model else "",
        item.note or "",
        f"Practise this again: {practise_url}",
        f"Open the full report (sign in needed): {report_url}",
        f"{why} {unsubscribe_url}",
        "Speak Your Mind · SYM Education",
    ]
    text = "\n\n".join(part for part in text_parts if part)
    body = (
        f'<div style="{STYLE}">'
        f"<p>Hi {html.escape(first)},</p>"
        f'<p style="{MUTED};margin-bottom:0">{html.escape(item.section)} · {html.escape(item.topic)}</p>'
        f'<p style="font-size:32px;font-weight:700;color:#012a6c;margin:4px 0">{item.score}<span '
        f'style="font-size:16px;color:#6b7280">/100</span></p>'
        f"<p style='margin-top:0'>{html.escape(change)}</p>"
        + _bullets_html("What you did well", item.done_well)
        + _bullets_html("What to work on next", item.fixes)
        + (
            '<p style="background:#f5f6fa;border-radius:12px;padding:12px 14px">'
            "<strong>Model line</strong><br>"
            f"{html.escape(model)}</p>"
            if model
            else ""
        )
        + (f"<p>{html.escape(item.note)}</p>" if item.note else "")
        + f'<p><a href="{html.escape(practise_url)}" style="{BUTTON}">Practise this again</a></p>'
        + f'<p><a href="{html.escape(report_url)}">Open the full report</a> (sign in needed)</p>'
        + _unsubscribe_html(why, unsubscribe_url)
        + "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(
        to=to,
        subject=subject(item),
        text=text,
        html=body,
        sender=sender,
        headers=links.unsubscribe_headers(unsubscribe_url),
    )


@dataclass(frozen=True)
class WeekSummary:
    sessions: int
    by_section: dict[str, int]
    average: int | None
    best_score: int | None
    best_topic: str | None
    best_section: str | None


def summarise_week(rows: list[tuple[str, str, dict[str, Any]]]) -> WeekSummary:
    """(source, topic, scores) of a week's reports → the numbers a parent sees."""
    scored = [
        (source, topic, round(value))
        for source, topic, scores in rows
        if source in SCORED_SOURCES and (value := _number(_dict(scores).get("overall"))) is not None
    ]
    by_section: dict[str, int] = {}
    for source, _, _ in scored:
        by_section[SECTIONS[source]] = by_section.get(SECTIONS[source], 0) + 1
    best = max(scored, key=lambda row: row[2], default=None)
    return WeekSummary(
        sessions=len(scored),
        by_section=by_section,
        average=round(sum(row[2] for row in scored) / len(scored)) if scored else None,
        best_score=best[2] if best else None,
        best_topic=(_text(best[1], 100) or SECTIONS[best[0]]) if best else None,
        best_section=SECTIONS[best[0]] if best else None,
    )


def parent_summary_email(
    *, to: str, student: str, week_of: date, summary: WeekSummary, unsubscribe_url: str, sender: str | None
) -> Email:
    first = student.split(" ")[0] if student else "Your child"
    week = f"{week_of.day} {week_of:%B}"
    sessions = f"{summary.sessions} scored session{'s' if summary.sessions != 1 else ''}"
    sections = ", ".join(f"{count} {name}" for name, count in summary.by_section.items())
    lines = [
        f"{first} practised on Speak Your Mind in the week of {week}: {sessions} ({sections}).",
        f"Average score: {summary.average}/100." if summary.average is not None else "",
        (
            f"Highlight: {summary.best_score}/100 on '{summary.best_topic}' ({summary.best_section})."
            if summary.best_score is not None
            else ""
        ),
        "Recordings aren't kept on our servers: only the scores and the written feedback are.",
    ]
    lines = [line for line in lines if line]
    why = "You get this because you asked for a weekly summary. To stop it, unsubscribe:"
    text = "\n\n".join(["Hello,", *lines, f"{why} {unsubscribe_url}", "Speak Your Mind · SYM Education"])
    body = (
        f'<div style="{STYLE}"><p>Hello,</p>'
        + "".join(f"<p>{html.escape(line)}</p>" for line in lines)
        + _unsubscribe_html(why, unsubscribe_url)
        + "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(
        to=to,
        subject=f"{first}'s week on Speak Your Mind: {sessions}",
        text=text,
        html=body,
        sender=sender,
        headers=links.unsubscribe_headers(unsubscribe_url),
    )


def summary_invite_email(*, to: str, student: str, link: str, sender: str | None) -> Email:
    """Sent when the student asks: would the parent like the weekly summary? Nothing more is sent unless they
    say yes."""
    first = student.split(" ")[0] if student else "Your child"
    paragraphs = [
        "Hello,",
        f"{first} practises speaking, debate and Model UN on Speak Your Mind, SYM Education's app, and asked "
        "us to offer you a short weekly summary: the number of sessions, the scores and one highlight, every "
        "Monday.",
        "If you'd like it, follow the link below. If not, ignore this email and nothing more is sent.",
    ]
    text = "\n\n".join(
        [*paragraphs, f"Send me the weekly summary: {link}", "Speak Your Mind · SYM Education"]
    )
    body = (
        f'<div style="{STYLE}">'
        + "".join(f"<p>{html.escape(item)}</p>" for item in paragraphs)
        + f'<p><a href="{html.escape(link)}" style="{BUTTON}">Send me the weekly summary</a></p>'
        + "<p>Speak Your Mind · SYM Education</p></div>"
    )
    return Email(
        to=to, subject=f"A weekly summary of {first}'s practice?", text=text, html=body, sender=sender
    )
