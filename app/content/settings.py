"""Rules and settings the app reads from /v1/config, editable in the admin console.

Each group is validated with its own model, so an admin can't save a value the app can't use. Defaults
match the app's built-in behaviour, so an empty table changes nothing.
"""

import re
from datetime import date
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


class _Group(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SpeechSettings(_Group):
    """Opening speech in a MUN session."""

    target_seconds: int = Field(90, ge=30, le=300, description="The Chair's stated speaking time.")
    warn_seconds_left: int = Field(15, ge=5, le=60, description="Amber warning before the target.")
    hard_stop_seconds: int = Field(120, ge=30, le=420, description="Recording stops here.")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.hard_stop_seconds < self.target_seconds:
            raise ValueError("The hard stop can’t be before the target time.")
        if self.warn_seconds_left >= self.target_seconds:
            raise ValueError("The warning must come before the target time.")
        return self


class PoiSettings(_Group):
    """Points of Information on the committee floor."""

    count: int = Field(3, ge=1, le=6, description="Questions per session.")
    answer_seconds: int = Field(45, ge=15, le=180)
    follow_up_seconds: int = Field(15, ge=0, le=60, description="0 turns follow-ups off.")
    conclude_warning_seconds: int = Field(10, ge=0, le=30, description="Chair says “Please conclude”.")
    floor_cue_seconds: int = Field(3, ge=0, le=10, description="Pause before the mic opens.")
    allow_repeat: bool = Field(True, description="One “Ask to repeat” per session.")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.conclude_warning_seconds >= self.answer_seconds:
            raise ValueError("The conclude warning must come before the answer time runs out.")
        return self


Phase = Literal["opening", "crossex", "rebuttal", "rapid", "closing"]
Side = Literal["for", "against"]


class Turn(_Group):
    phase: Phase
    side: Side
    seconds: int = Field(ge=15, le=600)


class LiveFormat(_Group):
    id: Literal["quick", "standard", "rapid"]
    name: str = Field(min_length=1, max_length=40)
    summary: str = Field(max_length=160)
    best_for: str = Field(max_length=80)
    enabled: bool = True
    turns: list[Turn] = Field(min_length=2, max_length=20)

    @model_validator(mode="after")
    def _fair(self) -> Self:
        time = {"for": 0, "against": 0}
        for turn in self.turns:
            time[turn.side] += turn.seconds
        if time["for"] != time["against"]:
            raise ValueError(f"{self.name}: both sides must get the same total speaking time.")
        return self


def _turns(*spec: tuple[Phase, Side, int]) -> list[Turn]:
    return [Turn(phase=phase, side=side, seconds=seconds) for phase, side, seconds in spec]


class LiveFormats(_Group):
    formats: list[LiveFormat] = Field(
        default_factory=lambda: [
            LiveFormat(
                id="quick",
                name="Quick Clash",
                summary="Opening, rebuttal and closing — 2:00 each.",
                best_for="A great first live debate",
                turns=_turns(
                    ("opening", "for", 120),
                    ("opening", "against", 120),
                    ("rebuttal", "for", 120),
                    ("rebuttal", "against", 120),
                    ("closing", "against", 120),
                    ("closing", "for", 120),
                ),
            ),
            LiveFormat(
                id="standard",
                name="Standard",
                summary="Adds cross-examination: question your opponent directly.",
                best_for="Closest to school competitions",
                turns=_turns(
                    ("opening", "for", 180),
                    ("opening", "against", 180),
                    ("crossex", "against", 120),
                    ("crossex", "for", 120),
                    ("rebuttal", "for", 180),
                    ("rebuttal", "against", 180),
                    ("closing", "against", 120),
                    ("closing", "for", 120),
                ),
            ),
            LiveFormat(
                id="rapid",
                name="Rapid Fire",
                summary="Eight 60-second turns, then short closings.",
                best_for="Fast, high-clash practice",
                turns=[
                    *_turns(*[("rapid", "for" if index % 2 == 0 else "against", 60) for index in range(8)]),
                    *_turns(("closing", "against", 60), ("closing", "for", 60)),
                ],
            ),
        ],
        min_length=1,
    )

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [item.id for item in self.formats]
        if len(ids) != len(set(ids)):
            raise ValueError("Each format can only appear once.")
        if not any(item.enabled for item in self.formats):
            raise ValueError("At least one format must stay enabled.")
        return self


class LiveRules(_Group):
    grace_seconds: int = Field(5, ge=0, le=15, description="“Wrap up” time after a turn hits 0:00.")
    amber_seconds: int = Field(30, ge=5, le=120)
    red_seconds: int = Field(10, ge=3, le=60)
    crossex_answer_seconds: int = Field(30, ge=10, le=90)
    timeout_seconds: int = Field(
        30, ge=0, le=120, description="One prep time-out per debater. 0 turns it off."
    )
    lobby_open_minutes: int = Field(10, ge=1, le=60)
    no_show_grace_minutes: int = Field(5, ge=1, le=30)
    disconnect_pause_seconds: int = Field(60, ge=0, le=300)
    challenge_expiry_hours: int = Field(48, ge=1, le=336)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.red_seconds >= self.amber_seconds:
            raise ValueError("Red must come after amber (fewer seconds left).")
        return self


class Features(_Group):
    mun_single: bool = True
    mun_multi: bool = True
    debate_ai: bool = True
    debate_live: bool = True


class AppVersions(_Group):
    min_supported: str = Field("1.0.0", description="Older apps must update before continuing.")
    latest: str = Field("1.2.0", description="Newer than the installed app shows an optional update.")
    update_message: str = Field("A new version of Speak Your Mind is available.", max_length=200)

    @model_validator(mode="after")
    def _versions(self) -> Self:
        for value in (self.min_supported, self.latest):
            if not VERSION.match(value):
                raise ValueError(f"“{value}” isn’t a version like 1.2.0.")
        if version_tuple(self.min_supported) > version_tuple(self.latest):
            raise ValueError("The minimum supported version can’t be newer than the latest version.")
        return self


class AiCosts(_Group):
    """Used only to estimate spend on the dashboard; check your providers' current prices."""

    gemini_input_per_million: float = Field(0.30, ge=0, le=100, description="USD per 1M input tokens")
    gemini_output_per_million: float = Field(2.50, ge=0, le=100, description="USD per 1M output tokens")
    deepgram_per_minute: float = Field(0.0077, ge=0, le=1, description="USD per minute of audio")
    daily_budget_usd: float = Field(10.0, ge=0, le=10_000, description="Dashboard warns above this")


# Plan settings the founder retired. A saved "plans" row may still hold them, so they're dropped on reading.
RETIRED_PLAN_SETTINGS = frozenset({"free_daily_chanakya_tries", "free_pro_feedbacks"})


class PlanSettings(_Group):
    """Plans, limits and prices (founder C6, free limits from v3.2 part 7). Read on every check, so a change
    applies at once."""

    launch_offer_ends: date | None = Field(
        None,
        description=(
            "Last day of a launch offer (YYYY-MM-DD, India time): until then Single Player MUN is free "
            "without counting. Empty: no offer, the free limits below apply."
        ),
    )
    free_weekly_chanakya_sessions: int = Field(
        5,
        ge=0,
        le=100,
        description=(
            "A session = one scored recording or translation. Starts again every Monday 00:00 India time."
        ),
    )
    fair_use_daily_tries: int = Field(30, ge=1, le=500, description="Quiet daily cap on “unlimited” plans.")
    daily_chat_messages: int = Field(
        20, ge=1, le=500, description="Chanakya chat messages a day on the free plan."
    )
    unlimited_daily_chat_messages: int = Field(
        100, ge=1, le=1000, description="Chat messages a day on Unlimited."
    )
    free_model_speech_per_day: int = Field(1, ge=0, le=20)
    free_daily_judge_reports: int = Field(
        3,
        ge=0,
        le=50,
        description="Full judge reports a day (1 vs 1 and against the AI), counted once per debate.",
    )
    free_ai_debates: int = Field(5, ge=0, le=100, description="Debates against the AI, free for life.")
    free_mun_single_sessions: int = Field(
        5, ge=0, le=100, description="Single Player MUN sessions, free for life."
    )
    mun_sessions_per_month: int = Field(
        10, ge=1, le=100, description="Single Player sessions on the MUN Plan."
    )
    trial_days: int = Field(
        7, ge=0, le=31, description="Free trial on each subscription. 0 turns trials off."
    )
    price_chanakya_monthly: int = Field(250, ge=1, le=100_000, description="₹ a month, GST included.")
    price_mun_monthly: int = Field(250, ge=1, le=100_000, description="₹ a month, GST included.")
    price_mun_3_pack: int = Field(149, ge=1, le=100_000, description="₹, GST included.")
    price_pro_feedback_5_pack: int = Field(99, ge=1, le=100_000, description="₹, GST included.")
    group_mun_enabled: bool = Field(False, description="Group MUN, when it launches (MUN Plan only).")

    @model_validator(mode="before")
    @classmethod
    def _drop_retired(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: item for key, item in value.items() if key not in RETIRED_PLAN_SETTINGS}
        return value

    @field_validator("launch_offer_ends", mode="before")
    @classmethod
    def _blank_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.unlimited_daily_chat_messages < self.daily_chat_messages:
            raise ValueError("Unlimited chat can’t be lower than the free chat limit.")
        return self


class EmailSettings(_Group):
    """Feedback emails (v3.2 part 6), sent by the scheduled job a few minutes after each scored session."""

    feedback_emails: bool = Field(
        True,
        description=(
            "Email each scored session's feedback to students with a verified email who haven't "
            "switched it off."
        ),
    )
    feedback_emails_per_day: int = Field(
        10, ge=1, le=100, description="At most this many feedback emails to one student a day."
    )
    parent_summaries: bool = Field(
        True, description="Monday's weekly summary to under-18s' parents who asked for it."
    )


SETTINGS: dict[str, type[_Group]] = {
    "speech": SpeechSettings,
    "pois": PoiSettings,
    "live_formats": LiveFormats,
    "live_rules": LiveRules,
    "features": Features,
    "app_versions": AppVersions,
    "ai_costs": AiCosts,
    "plans": PlanSettings,
    "emails": EmailSettings,
}

LABELS: dict[str, str] = {
    "speech": "Opening speech",
    "pois": "Points of Information",
    "live_formats": "Live debate formats",
    "live_rules": "Live debate rules",
    "features": "Feature switches",
    "app_versions": "App versions",
    "ai_costs": "AI cost estimates",
    "plans": "Plans, limits & prices",
    "emails": "Feedback emails",
}
