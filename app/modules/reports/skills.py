"""How each source's stored scores feed My Growth's six skill charts.

Each report stores flat scores (out of 100 unless noted). For every skill a source lists alternatives in
order; the first alternative whose keys are all present wins, and its keys are averaged. A source that says
nothing about a skill adds no point to that chart.

- confidence: chanakya/academy `confidence`; mun `confidence` (the GSL speech).
- voice: chanakya/academy `voice`; mun `tone` (GSL), else `speechClarity` (older reports); debate/debate_ai
  `delivery`.
- content: chanakya/academy `content`; mun `content` (GSL), else `research`; debate/debate_ai the mean of
  `argument`, `evidence` and `structure`.
- english: chanakya/academy `english`*; mun `diction` (GSL); translate `english`, else `overall`.
- debate: debate (live 1 vs 1) and debate_ai `overall`.
- mun: mun `overall`.

* The app sets `english` on a Chanakya or Academy report only when Chanakya checked the words: 95 with no
  grammar fixes, 15 less for each one (at most three).

Counts such as `fillers`, `wpm` and `pauses` aren't skills; they show in "Before and after".
"""

from typing import Literal

Skill = Literal["confidence", "voice", "content", "english", "debate", "mun"]

SKILLS: tuple[Skill, ...] = ("confidence", "voice", "content", "english", "debate", "mun")
LABELS: dict[Skill, str] = {
    "confidence": "Confidence",
    "voice": "Voice and tone",
    "content": "Content",
    "english": "English",
    "debate": "Debate",
    "mun": "MUN",
}

_SPEECH: dict[Skill, list[tuple[str, ...]]] = {
    "confidence": [("confidence",)],
    "voice": [("voice",)],
    "content": [("content",)],
    "english": [("english",)],
}
_DEBATE: dict[Skill, list[tuple[str, ...]]] = {
    "voice": [("delivery",)],
    "content": [("argument", "evidence", "structure")],
    "debate": [("overall",)],
}
MAPPING: dict[str, dict[Skill, list[tuple[str, ...]]]] = {
    "chanakya": _SPEECH,
    "academy": _SPEECH,
    "mun": {
        "confidence": [("confidence",)],
        "voice": [("tone",), ("speechClarity",)],
        "content": [("content",), ("research",)],
        "english": [("diction",)],
        "mun": [("overall",)],
    },
    "debate": _DEBATE,
    "debate_ai": _DEBATE,
    "translate": {"english": [("english",), ("overall",)]},
}


def skill_values(source: str, scores: dict[str, float]) -> dict[Skill, int]:
    """This report's point (out of 100) on each skill chart it feeds."""
    values: dict[Skill, int] = {}
    for skill, alternatives in MAPPING.get(source, {}).items():
        for keys in alternatives:
            found = [scores[key] for key in keys if isinstance(scores.get(key), int | float)]
            if len(found) == len(keys):
                values[skill] = max(0, min(100, round(sum(found) / len(found))))
                break
    return values
