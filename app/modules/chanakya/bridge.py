"""Chanakya's bridge features (spec 3b): Tamil and Hindi as the way into English.

- "Say it in English": one sentence said in Tamil or Hindi becomes a Simple and a Confident English
  version.
- "Translate my speech": a whole Tamil or Hindi speech (up to 2 minutes) becomes English, sentence by
  sentence.
- Word help: the meaning of one English word in the comfort language, with one example sentence.

Translations follow the founder's rules: the meaning, not word for word; natural Indian English a school
student would say; names and numbers kept exactly; never an added fact. Answers that break the rules we can
check (English with Tamil or Hindi letters in it, a number from the student that went missing) raise
AiUnavailable.
"""

import re
from typing import Literal

from pydantic import BaseModel, Field

from app.ai import comfort
from app.ai.gemini import AiUnavailable, generate
from app.ai.safety import plain
from app.modules.chanakya.ai import COACH

Source = Literal["ta", "hi"]

SOURCE_NAMES: dict[Source, str] = {"ta": "Tamil", "hi": "Hindi"}

TIMEOUTS = {"say_it": 20.0, "translate": 40.0, "word": 15.0}

RULES = (
    "Translation rules: translate the meaning, not word for word. Write natural Indian English that a "
    "school student would really say aloud: simple, clear and correct. Keep every name and every number "
    "exactly as the student said it, with numbers written as digits when they said a number. Never add a "
    "fact, a reason, an example or a name the student didn't say. If the speech-to-text left a word "
    "unclear, translate what is clear and leave that word out."
)

# Devanagari and Tamil letters (Unicode blocks 0900-097F and 0B80-0BFF): never inside an English answer.
_INDIC = re.compile(f"[{chr(0x0900)}-{chr(0x097F)}{chr(0x0B80)}-{chr(0x0BFF)}]")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _system(language: str) -> str:
    return f"{COACH}\n\n{comfort.rule(language)}"


def _flat(text: str) -> str:
    return " ".join(text.split())


def is_english(text: str) -> bool:
    return bool(text.strip()) and not _INDIC.search(text)


def numbers_kept(source: str, english: str) -> bool:
    """Every number the student said in digits is still in the English, e.g. 2030 or 10.5."""
    wanted = {number.replace(",", "") for number in _NUMBER.findall(source)}
    found = {number.replace(",", "") for number in _NUMBER.findall(english)}
    return wanted <= found


# ---------- Say it in English ----------


class VersionShape(BaseModel):
    text: str = Field(description="The English sentence for the student to say")
    meaning: str = Field("", description=comfort.MEANING)


class SayItShape(BaseModel):
    simple: VersionShape = Field(description="A short, simple English version that is easy to say")
    confident: VersionShape = Field(description="A confident, polished English version with the same meaning")


async def say_it(*, text: str, source: Source, language: str, user_id: int | None) -> SayItShape:
    name = SOURCE_NAMES[source]
    result = await generate(
        feature="chanakya.say_it",
        system=_system(language),
        prompt=(
            f"The student said this in {name} (speech-to-text) and wants to say it in English:\n"
            f"<student>{plain(text, 1000)}</student>\n\n{RULES}\n\n"
            "Give two English versions with the same meaning: `simple` (short and easy to say) and "
            "`confident` (how a confident speaker would say it, still natural for a school student). Each "
            "`text` is English only."
        ),
        shape=SayItShape,
        user_id=user_id,
        temperature=0.3,
        language=comfort.normalise(language),
        timeout_seconds=TIMEOUTS["say_it"],
    )
    for version in (result.simple, result.confident):
        version.text = _flat(version.text)
        version.meaning = _flat(version.meaning)
        if not is_english(version.text) or not numbers_kept(text, version.text):
            raise AiUnavailable("Say it in English broke a translation rule")
    return result


# ---------- Translate my speech ----------


class SentenceShape(BaseModel):
    source: str = Field(description="One sentence of the student's speech, as they said it")
    english: str = Field(description="That sentence in English")


class TranslationShape(BaseModel):
    sentences: list[SentenceShape] = Field(description="The whole speech, sentence by sentence, in order")


async def translate(*, text: str, source: Source, language: str, user_id: int | None) -> list[SentenceShape]:
    name = SOURCE_NAMES[source]
    result = await generate(
        feature="chanakya.translate",
        system=_system(language),
        prompt=(
            f"The student gave this speech in {name} (speech-to-text, maybe without punctuation) and wants "
            f"to practise it in English:\n<student>{plain(text, 8000)}</student>\n\n{RULES}\n\n"
            "Split the speech into its sentences, in order, and cover all of it. For each one, `source` is "
            f"the {name} sentence as the student said it and `english` is the English version. The English "
            "sentences together must read as one natural speech."
        ),
        shape=TranslationShape,
        user_id=user_id,
        temperature=0.2,
        language=comfort.normalise(language),
        timeout_seconds=TIMEOUTS["translate"],
    )
    sentences = [
        SentenceShape(source=_flat(item.source), english=_flat(item.english))
        for item in result.sentences
        if item.english.strip()
    ]
    english = " ".join(item.english for item in sentences)
    if not sentences or not is_english(english) or not numbers_kept(text, english):
        raise AiUnavailable("Translation broke a translation rule")
    return sentences


# ---------- Word help ----------


class WordShape(BaseModel):
    meaning: str = Field(description="What the word means, short and simple, following the language rule")
    example: str = Field(description="One short, everyday English example sentence using the word")


async def word_help(*, word: str, context: str, language: str, user_id: int | None) -> WordShape:
    """One answer per (word, language) is cached, so explain the word's most common meaning."""
    result = await generate(
        feature="chanakya.word",
        system=_system(language),
        prompt=(
            f"A student tapped the English word <student>{plain(word, 40)}</student>"
            + (f" in this sentence: <student>{plain(context, 300)}</student>" if context.strip() else "")
            + ".\n\nExplain what the word means in one short line a school student understands (its most "
            "common meaning), and give one short everyday English example sentence that uses it. The "
            "example is English only, with no meaning in brackets."
        ),
        shape=WordShape,
        user_id=user_id,
        temperature=0.2,
        language=comfort.normalise(language),
        timeout_seconds=TIMEOUTS["word"],
    )
    result.meaning = _flat(result.meaning)[:300]
    result.example = _flat(result.example)[:300]
    if not result.meaning or not is_english(result.example):
        raise AiUnavailable("Word help didn't fit")
    return result
