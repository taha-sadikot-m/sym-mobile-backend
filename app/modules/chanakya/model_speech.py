"""The model speech (founder C3): the student's own speech rewritten into a strong version they can hear,
read and shadow, shown after their feedback in Chanakya (any speaking situation) and MUN (GSL and caucus).

Same ideas, facts and length; better structure, grammar and phrasing. The speech and every improved
sentence are English; each change says `why` in the comfort language. A change is kept only when its
`original` is quoted exactly from the transcript (at least three words, ignoring case and punctuation) and
its `improved` sentence really is in the model text, so the app can highlight it.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.ai import comfort
from app.ai.gemini import AiUnavailable, generate
from app.ai.safety import plain
from app.modules.chanakya.ai import COACH, said_in

Kind = Literal["chanakya", "gsl", "caucus"]

TIMEOUT_SECONDS = 30.0
MAX_CHANGES = 8
MIN_QUOTE_WORDS = 3

STYLES: dict[Kind, str] = {
    "chanakya": (
        "Keep it in the student's own voice, as they would say it out loud at school: a clear opening, the "
        "main point with a reason or example, and a real ending."
    ),
    "gsl": (
        "This is a General Speakers' List (GSL) speech in Model UN. Use correct MUN phrasing: open with "
        "'Honourable Chair, fellow delegates', speak as the delegation in the third person ('The delegate "
        "of {country} firmly believes…', 'The delegation of {country} urges…'), never 'I' or 'my country', "
        "and close with 'The delegate of {country} yields the floor to the Chair.' Keep the delegation's "
        "position, its proposals and a strong close."
    ),
    "caucus": (
        "This is a moderated caucus speech in Model UN on one subtopic. Use correct MUN phrasing: open with "
        "'Thank you, Honourable Chair', speak as the delegation in the third person ('The delegate of "
        "{country} believes…'), never 'I' or 'my country', stay on the subtopic, make one clear point or "
        "proposal, and close with 'The delegate of {country} yields the floor to the Chair.'"
    ),
}


class ChangeShape(BaseModel):
    original: str = Field(
        description="One sentence exactly as the student said it, copied word for word from the speech"
    )
    improved: str = Field(description="The improved English sentence, copied exactly as it appears in `text`")
    why: str = Field(description="One short reason for the change, following the language rule")


class ModelSpeechShape(BaseModel):
    text: str = Field(description="The full improved speech, in English only")
    changes: list[ChangeShape] = Field(
        description="The sentences you changed most, in speech order; at most eight"
    )


class ChangeOut(BaseModel):
    original: str = Field(description="The student's sentence, quoted exactly from the transcript")
    improved: str = Field(description="The new sentence, exactly as it appears in `text`")
    why: str = Field(description="Why, in the comfort language")


class ModelSpeechOut(BaseModel):
    """What the app gets (Chanakya's score and MUN's model speech)."""

    text: str = Field(description="The student's own speech, improved, in English")
    changes: list[ChangeOut]


def out(result: ModelSpeechShape) -> ModelSpeechOut:
    return ModelSpeechOut(
        text=result.text,
        changes=[
            ChangeOut(original=item.original, improved=item.improved, why=item.why) for item in result.changes
        ],
    )


def _flat(text: str) -> str:
    return " ".join(text.split())


def _words(text: str) -> list[str]:
    return re.findall(r"[\w']+", text.lower())


def _word_count(text: str) -> int:
    return len(_words(text))


async def improve(
    *,
    transcript: str,
    kind: Kind,
    context: str,
    country: str = "",
    language: str,
    user_id: int | None,
) -> ModelSpeechShape:
    """The model speech for `transcript`, checked: similar length, exact quotes, highlightable changes."""
    style = STYLES[kind].format(country=plain(country, 120) or "the country")
    result = await generate(
        feature="mun.model_speech" if kind != "chanakya" else "chanakya.model_speech",
        system=f"{COACH}\n\n{comfort.rule(language)}",
        prompt=(
            f"{context}\n\nWhat the student said, in English (speech-to-text, may contain small errors):\n"
            f"<student>{plain(transcript, 6000)}</student>\n\n"
            "Rewrite the student's own speech into a strong model version they can listen to and copy. Keep "
            "their ideas, their facts, their examples and about the same length; never add new facts, "
            "numbers or names. Fix the structure, the grammar and weak phrases, and remove fillers and "
            "restarts. "
            f"{style}\n\n"
            "`text` is the whole improved speech in English only: no meanings, translations or brackets in "
            "it. List in `changes` the sentences you changed most (at most eight): `original` is the "
            "student's sentence copied word for word from what they said, `improved` is your new sentence "
            "copied "
            "exactly from `text`, and `why` is one short, kind reason. Only `why` follows the language rule; "
            "`original` and `improved` stay exactly as written."
        ),
        shape=ModelSpeechShape,
        user_id=user_id,
        temperature=0.3,
        language=comfort.normalise(language),
        timeout_seconds=TIMEOUT_SECONDS,
    )
    result.text = _flat(result.text)
    said = _word_count(transcript)
    words = _word_count(result.text)
    # MUN openings and closings add a few words; anything far longer or shorter isn't "their" speech.
    if not words or words < said * 0.5 or words > said * 1.6 + 25:
        raise AiUnavailable("Model speech didn't keep the length")
    kept: list[ChangeShape] = []
    seen: set[str] = set()
    for change in result.changes:
        change.original = _flat(change.original)
        change.improved = _flat(change.improved)
        change.why = _flat(change.why)
        keys = {" ".join(_words(change.original)), " ".join(_words(change.improved))}
        if (
            keys & seen
            or not change.why
            or len(_words(change.original)) < MIN_QUOTE_WORDS
            or not said_in(change.original, transcript)
            or not said_in(change.improved, result.text)
            or _words(change.improved) == _words(change.original)
        ):
            continue
        seen |= keys
        kept.append(change)
    result.changes = kept[:MAX_CHANGES]
    return result
