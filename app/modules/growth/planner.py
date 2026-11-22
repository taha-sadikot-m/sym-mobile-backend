"""My Plan (spec 7c): a 4-week plan with a focus skill and a measurable target each week, and one or two tasks
a day that open straight into Chanakya, Debate, MUN or the Academy.

Targets are things the reports can check ("Fillers below 4 a minute", "Voice score 65 or more", "Practise on
5 of 7 days"), so every Monday the plan can see what happened: a target met makes the next one harder and
moves the focus on; a missed one keeps the focus with an easier target; tasks from skipped days move
forward. Within 14 days of an event (a MUN, interview or competition) the plan prepares for it, with a
countdown. Pure functions, no database or AI.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from app.modules.growth.profile import GROWTH_SKILLS, SKILL_NAMES, GrowthSkill, Profile, Row
from app.modules.reports import skills as report_skills

Mode = Literal["regular", "event"]
EventKind = Literal["mun", "debate", "interview", "speech"]
TaskType = Literal[
    "chanakya_practice", "chanakya_chat", "say_it", "translate", "academy", "mun", "debate_ai", "resources"
]
TASK_TYPES: tuple[str, ...] = TaskType.__args__  # type: ignore[attr-defined]

WEEKS = 4
EVENT_WINDOW_DAYS = 14
MINUTES_CHOICES = (10, 20, 30)

GOAL_SKILLS: dict[str, GrowthSkill] = {
    "confidence": "confidence",
    "voice": "voice",
    "content": "content",
    "presentations": "content",
    "interviews": "content",
    "english": "english",
    "debate": "debate",
    "mun": "mun",
}
DEFAULT_ORDER: tuple[GrowthSkill, ...] = ("confidence", "voice", "content", "english")


@dataclass(frozen=True)
class Event:
    name: str
    day: date
    topic: str = ""

    @property
    def kind(self) -> EventKind:
        text = f"{self.name} {self.topic}".lower()
        if "mun" in text.split() or "model un" in text or "model united" in text:
            return "mun"
        if "interview" in text or "viva" in text:
            return "interview"
        if "debate" in text:
            return "debate"
        return "speech"


@dataclass(frozen=True)
class Inputs:
    goals: tuple[str, ...]
    event: Event | None
    minutes_per_day: int
    language: str

    def to_json(self) -> dict[str, Any]:
        return {
            "goals": list(self.goals),
            "event": {"name": self.event.name, "date": self.event.day.isoformat(), "topic": self.event.topic}
            if self.event
            else None,
            "minutes_per_day": self.minutes_per_day,
            "language": self.language,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Inputs":
        event = data.get("event")
        return cls(
            goals=tuple(data.get("goals") or ()),
            event=Event(
                name=event["name"], day=date.fromisoformat(event["date"]), topic=event.get("topic") or ""
            )
            if event
            else None,
            minutes_per_day=int(data.get("minutes_per_day") or 10),
            language=str(data.get("language") or "en"),
        )


# ---------- Targets ----------


def target_for(skill: GrowthSkill, value: float) -> dict[str, Any]:
    """A measurable target for a skill: what is measured, which way, how much, and the words for it."""
    number = round(value)
    if skill == "confidence":
        return {
            "skill": skill,
            "metric": "fillersPerMin",
            "comparator": "below",
            "value": number,
            "label": f"Fillers below {number} a minute",
        }
    if skill == "consistency":
        return {
            "skill": skill,
            "metric": "days",
            "comparator": "at_least",
            "value": number,
            "label": f"Practise on {number} of 7 days",
        }
    if skill in ("debate", "mun") and number <= 3:
        noun = "debates" if skill == "debate" else "MUN sessions"
        if number == 1:
            noun = "debate" if skill == "debate" else "MUN session"
        return {
            "skill": skill,
            "metric": f"count:{skill}",
            "comparator": "at_least",
            "value": number,
            "label": f"Finish {number} {noun}",
        }
    return {
        "skill": skill,
        "metric": "score",
        "comparator": "at_least",
        "value": number,
        "label": f"{SKILL_NAMES['en'][skill]} score {number} or more",
    }


def starting_value(skill: GrowthSkill, profile: Profile) -> float:
    if skill == "confidence":
        fillers = profile.habits.get("fillersPerMin")
        return max(2.0, round(fillers) - 1) if fillers is not None else 4.0
    if skill == "consistency":
        return 5.0
    current = profile.scores.get(skill)
    if skill in ("debate", "mun") and current is None:
        return 1.0 if skill == "mun" else 2.0
    return float(min(95, (current or 55) + 5))


def adjusted(target: dict[str, Any], met: bool) -> float:
    """The next value: harder after a met target, easier after a missed one."""
    value = float(target["value"])
    metric = str(target["metric"])
    if metric == "fillersPerMin":
        return max(1.0, value - 1) if met else min(10.0, value + 1)
    if metric == "days":
        return min(7.0, value + 1) if met else max(3.0, value - 1)
    if metric.startswith("count:"):
        return min(3.0, value + 1) if met else max(1.0, value - 1)
    return min(98.0, value + 3) if met else max(40.0, value - 3)


def measure(target: dict[str, Any], rows: Sequence[Row]) -> float | None:
    """What the reports show for a target over some rows (a week), or None with nothing to measure."""
    metric = str(target["metric"])
    if metric == "fillersPerMin":
        values = [
            float(row.scores["fillersPerMin"])
            for row in rows
            if row.source in ("chanakya", "academy")
            and isinstance(row.scores.get("fillersPerMin"), int | float)
        ]
        return round(sum(values) / len(values), 1) if values else None
    if metric == "days":
        return float(len({row.day for row in rows}))
    if metric.startswith("count:"):
        kind = metric.split(":", 1)[1]
        sources = ("debate", "debate_ai") if kind == "debate" else (kind,)
        return float(sum(1 for row in rows if row.source in sources))
    skill = target["skill"]
    points = [
        value
        for row in rows
        for name, value in report_skills.skill_values(row.source, row.scores).items()
        if name == skill
    ]
    return round(sum(points) / len(points), 1) if points else None


def is_met(target: dict[str, Any], actual: float | None) -> bool:
    if actual is None:
        return False
    if target["comparator"] == "below":
        return actual < float(target["value"])
    return actual >= float(target["value"])


# ---------- Tasks ----------


def _practice(reason: str, title: str) -> dict[str, Any]:
    return {"type": "chanakya_practice", "title": title, "deep_link": f"/chanakya/attempt?reason={reason}"}


SKILL_TASKS: dict[GrowthSkill, list[dict[str, Any]]] = {
    "confidence": [
        _practice("stage_fear", "Beat stage fear: one 60-second take"),
        _practice("extempore", "Extempore: a surprise topic, no notes"),
        _practice("speaking_in_class", "Answer a question out loud, as in class"),
        {
            "type": "say_it",
            "title": "Say it in your language, then in English",
            "deep_link": "/chanakya/say-it",
        },
    ],
    "voice": [
        _practice("assembly_news", "Read today's headlines like assembly news"),
        _practice("story_well", "Tell a short story with your voice"),
        _practice("elocution", "Elocution: vary your pace on the big lines"),
    ],
    "content": [
        _practice("class_presentation", "A 3-minute talk: point, example, link back"),
        {
            "type": "chanakya_chat",
            "title": "Plan your next speech with Chanakya",
            "deep_link": "/chanakya/chat",
        },
        _practice("extempore", "Extempore: plan in 10 seconds, then speak"),
    ],
    "english": [
        _practice("english_fluency", "Speak for a minute in clear English"),
        {
            "type": "say_it",
            "title": "Say it in your language, then in English",
            "deep_link": "/chanakya/say-it",
        },
        {
            "type": "translate",
            "title": "Translate a Tamil or Hindi speech into English",
            "deep_link": "/chanakya/translate",
        },
    ],
    "debate": [
        {"type": "debate_ai", "title": "Debate the AI on a new motion", "deep_link": "/debate"},
        _practice("debate_competition", "Claim, reason, evidence: one debate speech"),
        {
            "type": "resources",
            "title": "Read: how to answer the other side",
            "deep_link": "/(tabs)/resources",
        },
    ],
    "mun": [
        {"type": "mun", "title": "A Single Player MUN session", "deep_link": "/mun"},
        _practice("model_un", "Your country's opening speech, 60 seconds"),
        {"type": "academy", "title": "One MUN Academy lesson", "deep_link": "/academy"},
    ],
    "consistency": [
        _practice("general", "Any 60-second practice: keep the streak going"),
    ],
}

EVENT_TASKS: dict[EventKind, list[dict[str, Any]]] = {
    "mun": SKILL_TASKS["mun"],
    "debate": SKILL_TASKS["debate"],
    "interview": [
        _practice("college_interview", "Interview answer: tell me about yourself"),
        _practice("scholarship_interview", "Why should we choose you? One strong answer"),
        {
            "type": "chanakya_chat",
            "title": "Ask Chanakya for likely questions",
            "deep_link": "/chanakya/chat",
        },
    ],
    "speech": [
        _practice("class_presentation", "Run through your speech once, timed"),
        _practice("stage_fear", "Calm start: your first 30 seconds"),
        {
            "type": "chanakya_chat",
            "title": "Polish your opening with Chanakya",
            "deep_link": "/chanakya/chat",
        },
    ],
}
EVENT_SKILL: dict[EventKind, GrowthSkill] = {
    "mun": "mun",
    "debate": "debate",
    "interview": "content",
    "speech": "confidence",
}


def _with(task: dict[str, Any], skill: GrowthSkill, minutes: int, **extra: Any) -> dict[str, Any]:
    return {**task, "skill": skill, "minutes": minutes, **extra}


def daily_tasks(
    focus: GrowthSkill, start: date, minutes_per_day: int, *, event: Event | None = None, offset: int = 0
) -> list[tuple[date, dict[str, Any]]]:
    """Seven days of tasks for a week's focus: one task for 10 minutes a day, two for 20 or 30."""
    per_day = 1 if minutes_per_day <= 10 else 2
    minutes = 10 if minutes_per_day <= 20 else 15
    pool = EVENT_TASKS[event.kind] if event else SKILL_TASKS[focus]
    extra = SKILL_TASKS[focus] if event and EVENT_SKILL[event.kind] != focus else []
    tasks: list[tuple[date, dict[str, Any]]] = []
    for day_index in range(7):
        day = start + timedelta(days=day_index)
        if event and day > event.day:
            break
        if event and day == event.day:
            tasks.append(
                (
                    day,
                    _with(
                        {
                            "type": "chanakya_practice",
                            "title": f"{event.name} is today: one warm-up take, then go shine",
                            "deep_link": "/chanakya/attempt?reason=stage_fear",
                        },
                        focus,
                        5,
                    ),
                )
            )
            continue
        for slot in range(per_day):
            source = pool if slot == 0 or not extra else extra
            task = source[(day_index + offset + slot) % len(source)]
            tasks.append((day, _with(task, focus, minutes)))
    return tasks


# ---------- The plan ----------


@dataclass(frozen=True)
class LastWeek:
    """What last week's plan asked for, and what the reports show."""

    target: dict[str, Any]
    actual: float | None
    before: float | None  # the same measure the week before, for "from 9 to 5"
    met: bool
    undone: list[dict[str, Any]]


@dataclass
class Built:
    plan: dict[str, Any]
    tasks: list[tuple[date, dict[str, Any]]]
    message: str


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def focus_order(profile: Profile, goals: Sequence[str]) -> list[GrowthSkill]:
    """Weakest measured skills first, then the student's goals, then the basics."""
    measured = sorted(
        (value, skill)
        for skill, value in profile.scores.items()
        if value is not None and skill != "consistency"
    )
    order: list[GrowthSkill] = [skill for _, skill in measured]
    for goal in goals:
        skill = GOAL_SKILLS.get(goal)
        if skill and skill not in order:
            order.append(skill)
    for skill in DEFAULT_ORDER:
        if skill not in order:
            order.append(skill)
    # Goals the student named come first among skills with no score yet, but a weak measured skill leads.
    return order


def build_plan(
    inputs: Inputs,
    profile: Profile,
    today: date,
    *,
    targets_state: dict[str, float] | None = None,
    last_week: LastWeek | None = None,
) -> Built:
    start = monday_of(today)
    state: dict[str, float] = dict(targets_state or {})
    order = focus_order(profile, inputs.goals)
    review: GrowthSkill | None = None
    if last_week is not None:
        skill = last_week.target["skill"]
        state[skill] = adjusted(last_week.target, last_week.met)
        if last_week.met and skill in order:
            # Target met: the next weakest skill leads; this one returns in week 4 with a harder target.
            order.remove(skill)
            order.append(skill)
            review = skill
        elif not last_week.met:
            order = [skill, *[item for item in order if item != skill]]
    if profile.streak == 0 and profile.practice_days_28 < 6 and "consistency" not in order[:2]:
        order.insert(1, "consistency")

    event = (
        inputs.event if inputs.event and 0 <= (inputs.event.day - today).days <= EVENT_WINDOW_DAYS else None
    )
    mode: Mode = "event" if event else "regular"
    if event:
        lead = EVENT_SKILL[event.kind]
        order = [lead, *[item for item in order if item != lead]]

    weeks: list[dict[str, Any]] = []
    tasks: list[tuple[date, dict[str, Any]]] = []
    total_weeks = WEEKS if not event else max(1, (monday_of(event.day) - start).days // 7 + 1)
    for index in range(total_weeks):
        focus = order[index % len(order)] if index < 3 or event else (review or order[0])
        week_start = start + timedelta(days=7 * index)
        value = state.get(focus, starting_value(focus, profile))
        target = target_for(focus, value)
        weeks.append(
            {
                "index": index + 1,
                "start": week_start.isoformat(),
                "focus": focus,
                "focus_label": SKILL_NAMES["en"][focus],
                "target": target,
            }
        )
        tasks.extend(daily_tasks(focus, week_start, inputs.minutes_per_day, event=event, offset=index))
    # Tasks from skipped days move forward to the start of this week.
    if last_week is not None:
        for position, task in enumerate(last_week.undone[:2]):
            tasks.insert(0, (start + timedelta(days=position), {**task, "carried": True}))
    tasks = [(day, task) for day, task in tasks if day >= today]

    plan: dict[str, Any] = {
        "mode": mode,
        "event": {
            "name": event.name,
            "date": event.day.isoformat(),
            "kind": event.kind,
            "topic": event.topic,
        }
        if event
        else None,
        "weeks": weeks,
        "targets_state": state,
        "last_week": {
            "target": last_week.target,
            "actual": last_week.actual,
            "before": last_week.before,
            "met": last_week.met,
        }
        if last_week
        else None,
    }
    return Built(plan=plan, tasks=tasks, message=message_for(plan, today))


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def _change(target: dict[str, Any], before: float | None, actual: float | None) -> str:
    metric = str(target["metric"])
    if actual is None:
        return "you didn’t get a chance to practise this"
    if metric == "fillersPerMin":
        if before is not None and before != actual:
            verb = "dropped" if actual < before else "went up"
            return f"your fillers {verb} from {_number(before)} to {_number(actual)} a minute"
        return f"you used {_number(actual)} fillers a minute"
    if metric == "days":
        return f"you practised on {_number(actual)} of 7 days"
    if metric.startswith("count:"):
        noun = "debates" if metric.endswith("debate") else "MUN sessions"
        return f"you finished {_number(actual)} {noun}"
    name = SKILL_NAMES["en"][target["skill"]].lower()
    if before is not None and before != actual:
        return f"your {name} score went from {_number(before)} to {_number(actual)}"
    return f"your {name} score was {_number(actual)}"


def message_for(plan: dict[str, Any], today: date) -> str:
    """Chanakya's note about the plan (English); the comfort-language version is written from it."""
    week = plan["weeks"][0]
    label = week["target"]["label"]
    this_week = f"This week: {week['focus_label'].lower()}, {label[0].lower()}{label[1:]}."
    event = plan.get("event")
    lead = ""
    if event:
        days = (date.fromisoformat(event["date"]) - today).days
        when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
        lead = f"{event['name']} is {when}, so your plan now prepares you for it. "
    last = plan.get("last_week")
    if last is None:
        return f"{lead}Here is your plan. {this_week}".strip()
    change = _change(last["target"], last["before"], last["actual"])
    verdict = (
        "Target met, so the next one is a step harder."
        if last["met"]
        else "Let’s make it a little easier and try again."
    )
    return f"{lead}Last week {change}. {verdict} {this_week}".strip()


def valid_task_type(value: str) -> bool:
    return value in TASK_TYPES


__all__ = [
    "GROWTH_SKILLS",
    "Built",
    "Event",
    "Inputs",
    "LastWeek",
    "build_plan",
    "is_met",
    "measure",
    "monday_of",
]
