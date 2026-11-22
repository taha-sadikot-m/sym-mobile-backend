"""The skill profile (spec 7a): seven skills, each 0 to 100, worked out from the student's saved reports.

Six skills are a rolling average of the latest 10 points from reports (mapping in app.modules.reports.skills);
Consistency comes from practice days in the last 4 weeks and the current streak. Pure functions, no database.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from app.modules.reports import skills as report_skills
from app.plans.entitlements import INDIA

GrowthSkill = Literal["confidence", "voice", "content", "english", "debate", "mun", "consistency"]
GROWTH_SKILLS: tuple[GrowthSkill, ...] = (*report_skills.SKILLS, "consistency")
ROLLING = 10
FULL_DAYS = 20  # practice days in 4 weeks for a full Consistency score
FULL_STREAK = 7

Level = Literal["Starter", "Building", "Confident"]


@dataclass(frozen=True)
class Row:
    """A saved report, as much as My Growth needs of it."""

    id: str
    source: str
    topic: str
    scores: dict[str, float]
    report: dict[str, Any]
    created_at: datetime

    @property
    def day(self) -> date:
        return self.created_at.astimezone(INDIA).date()


@dataclass
class Profile:
    scores: dict[GrowthSkill, int | None]
    attempts: dict[GrowthSkill, int]
    level: Level
    streak: int
    practice_days_28: int
    minutes_this_week: int
    strongest: GrowthSkill | None
    weakest: GrowthSkill | None
    # Recent speaking habits, for measurable plan targets.
    habits: dict[str, float] = field(default_factory=dict)


def practice_days(rows: Iterable[Row]) -> set[date]:
    return {row.day for row in rows}


def streak(days: set[date], today: date) -> int:
    """Days in a row with practice, ending today (or yesterday: a streak isn't lost before today's
    practice)."""
    start = today if today in days else today - timedelta(days=1)
    count = 0
    while start - timedelta(days=count) in days:
        count += 1
    return count


def consistency(days: set[date], today: date) -> int:
    recent = sum(1 for day in days if today - timedelta(days=27) <= day <= today)
    run = streak(days, today)
    return round(min(recent, FULL_DAYS) / FULL_DAYS * 70 + min(run, FULL_STREAK) / FULL_STREAK * 30)


def level_of(scores: dict[GrowthSkill, int | None]) -> Level:
    known = [value for value in scores.values() if value is not None]
    average = sum(known) / len(known) if known else 0
    if average >= 70:
        return "Confident"
    return "Building" if average >= 45 else "Starter"


def speaking_minutes(rows: Iterable[Row], since: date) -> int:
    """Minutes of recorded speaking (Chanakya and Academy takes, MUN speeches) since a day."""
    total_ms = 0.0
    for row in rows:
        if row.day < since:
            continue
        metrics = row.report.get("attempt", {}).get("metrics") if isinstance(row.report, dict) else None
        duration = (metrics or row.report.get("metrics") or {}).get("durationMs")
        if isinstance(duration, int | float):
            total_ms += duration
    return round(total_ms / 60_000)


def habits(rows: Sequence[Row]) -> dict[str, float]:
    """Averages of the latest 5 speech takes: fillers a minute and words a minute (when counted)."""
    speech = [row for row in rows if row.source in ("chanakya", "academy")]
    result: dict[str, float] = {}
    for key in ("fillersPerMin", "wpm"):
        values = [float(row.scores[key]) for row in speech if isinstance(row.scores.get(key), int | float)][
            -5:
        ]
        if values:
            result[key] = round(sum(values) / len(values), 1)
    return result


def build(rows: Sequence[Row], today: date) -> Profile:
    """The profile from reports, oldest first."""
    points: dict[GrowthSkill, list[int]] = {skill: [] for skill in GROWTH_SKILLS}
    for row in rows:
        for skill, value in report_skills.skill_values(row.source, row.scores).items():
            points[skill].append(value)
    scores: dict[GrowthSkill, int | None] = {}
    for skill in report_skills.SKILLS:
        recent = points[skill][-ROLLING:]
        scores[skill] = round(sum(recent) / len(recent)) if recent else None
    days = practice_days(rows)
    scores["consistency"] = consistency(days, today) if days else None
    attempts = {skill: len(points[skill]) for skill in GROWTH_SKILLS}
    attempts["consistency"] = len(days)
    ranked = [
        (value, skill) for skill, value in scores.items() if value is not None and skill != "consistency"
    ]
    strongest = max(ranked)[1] if len(ranked) >= 2 else None
    weakest = min(ranked)[1] if len(ranked) >= 2 else None
    monday = today - timedelta(days=today.weekday())
    return Profile(
        scores=scores,
        attempts=attempts,
        level=level_of({k: v for k, v in scores.items() if k != "consistency"}),
        streak=streak(days, today),
        practice_days_28=sum(1 for day in days if today - timedelta(days=27) <= day <= today),
        minutes_this_week=speaking_minutes(rows, monday),
        strongest=strongest,
        weakest=weakest,
        habits=habits(rows),
    )


# ---------- Milestones (spec 7b: "First MUN", "Fillers under 3 a minute", "First debate win") ----------


@dataclass(frozen=True)
class Milestone:
    id: str
    label: str
    at: datetime
    report_id: str | None


def _won(row: Row) -> bool:
    if row.source == "debate":
        return bool(row.report.get("won"))
    if row.source == "debate_ai":
        mine, theirs = row.scores.get("overall"), row.scores.get("opponent")
        return isinstance(mine, int | float) and isinstance(theirs, int | float) and mine > theirs
    return False


def milestones(rows: Sequence[Row]) -> list[Milestone]:
    """The first time each milestone happened, oldest first."""
    rules: list[tuple[str, str, Any]] = [
        ("first_practice", "First practice with Chanakya", lambda r: r.source in ("chanakya", "academy")),
        ("first_mun", "First MUN", lambda r: r.source == "mun"),
        ("first_debate", "First debate", lambda r: r.source in ("debate", "debate_ai")),
        ("first_debate_win", "First debate win", _won),
        (
            "fillers_under_3",
            "Fillers under 3 a minute",
            lambda r: (
                r.source in ("chanakya", "academy")
                and isinstance(r.scores.get("fillersPerMin"), int | float)
                and r.scores["fillersPerMin"] < 3
                and (r.scores.get("wpm") or 0) > 0
            ),
        ),
        ("score_80", "First score of 80 or more", lambda r: (r.scores.get("overall") or 0) >= 80),
    ]
    found: list[Milestone] = []
    for key, label, test in rules:
        row = next((row for row in rows if test(row)), None)
        if row is not None:
            found.append(Milestone(id=key, label=label, at=row.created_at, report_id=row.id))
    days = sorted(practice_days(rows))
    run = 0
    for index, day in enumerate(days):
        run = run + 1 if index and days[index - 1] == day - timedelta(days=1) else 1
        if run == FULL_STREAK:
            at = datetime.combine(day, datetime.min.time(), tzinfo=INDIA)
            found.append(Milestone(id="streak_7", label="7 days in a row", at=at, report_id=None))
            break
    found.sort(key=lambda item: item.at)
    return found


# ---------- Words for the student (English and the comfort language) ----------

SKILL_NAMES: dict[str, dict[GrowthSkill, str]] = {
    "en": {
        "confidence": "Confidence",
        "voice": "Voice",
        "content": "Content",
        "english": "English",
        "debate": "Debate",
        "mun": "MUN",
        "consistency": "Consistency",
    },
    "hi": {
        "confidence": "आत्मविश्वास",
        "voice": "आवाज़",
        "content": "विषय-वस्तु",
        "english": "अंग्रेज़ी",
        "debate": "डिबेट",
        "mun": "MUN",
        "consistency": "नियमितता",
    },
    "hi_latn": {
        "confidence": "Aatmavishwas",
        "voice": "Awaaz",
        "content": "Content",
        "english": "English",
        "debate": "Debate",
        "mun": "MUN",
        "consistency": "Regular practice",
    },
    "ta": {
        "confidence": "தன்னம்பிக்கை",
        "voice": "குரல்",
        "content": "உள்ளடக்கம்",
        "english": "ஆங்கிலம்",
        "debate": "விவாதம்",
        "mun": "MUN",
        "consistency": "தொடர் பயிற்சி",
    },
    "ta_latn": {
        "confidence": "Thannambikkai",
        "voice": "Kural",
        "content": "Content",
        "english": "English",
        "debate": "Vivaadham",
        "mun": "MUN",
        "consistency": "Thodar payirchi",
    },
}

STRONGEST: dict[str, str] = {
    "en": "{skill} is your strongest skill. Keep leaning on it in every speech.",
    "hi": "{skill} आपकी सबसे मज़बूत स्किल है। हर भाषण में इसका सहारा लेते रहिए।",
    "hi_latn": "{skill} aapki sabse strong skill hai. Har speech mein iska sahara lete rahiye.",
    "ta": "{skill} தான் உங்கள் வலிமையான திறன். ஒவ்வொரு பேச்சிலும் இதைப் பயன்படுத்துங்கள்.",
    "ta_latn": "{skill} thaan ungal strong-aana skill. Ovvoru speech-layum idhai use pannunga.",
}
WORK_ON: dict[str, str] = {
    "en": "{skill} is where a little practice will help most this week.",
    "hi": "इस हफ़्ते थोड़े अभ्यास से सबसे ज़्यादा फ़ायदा {skill} में होगा।",
    "hi_latn": "Is hafte thodi practice se sabse zyada fayda {skill} mein hoga.",
    "ta": "இந்த வாரம் கொஞ்சம் பயிற்சி செய்தால் {skill} தான் அதிகம் மேம்படும்.",
    "ta_latn": "Indha vaaram konjam practice senjaa {skill} thaan adhigam improve aagum.",
}


def sentence(kind: Literal["strongest", "weakest"], skill: GrowthSkill, language: str) -> dict[str, str]:
    """The line in English, and in the comfort language when it isn't English."""
    templates = STRONGEST if kind == "strongest" else WORK_ON
    english = templates["en"].format(skill=SKILL_NAMES["en"][skill])
    lang = language if language in templates else "en"
    comfort = templates[lang].format(skill=SKILL_NAMES[lang][skill])
    return {"en": english, "comfort": comfort} if lang != "en" else {"en": english}
