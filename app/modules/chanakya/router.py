"""Chanakya, the speaking coach, for the app: chat turns, the "Before you record" card, scoring a practice
attempt (with the model speech), the bridge features (Say it in English, Translate my speech, Word help) and
the free allowance (5 scored sessions a week and 20 chat messages a day on the free plan).

Everything answers in the student's comfort language (set on the profile). When Gemini fails or AI is
switched off, the endpoints return 503 `ai_unavailable` and the app uses its on-phone coach.
"""

import asyncio
import logging
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.ai import comfort
from app.ai.gemini import AiUnavailable
from app.core import daily_limits, ratelimit
from app.models import WordMeaning
from app.modules.auth.deps import CurrentStudent, Session
from app.modules.chanakya import ai, bridge, model_speech
from app.modules.chanakya.model_speech import ModelSpeechOut

log = logging.getLogger("sym.chanakya")

router = APIRouter(prefix="/v1/chanakya", tags=["chanakya"])

DAY = 24 * 60 * 60
MIN_WORDS = 5


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"message": "Chanakya is busy; using the built-in coach.", "code": "ai_unavailable"},
    )


class EnglishLineOut(BaseModel):
    text: str = Field(description="English, for the student to say")
    meaning: str | None = Field(description="Its meaning in the comfort language; null for English")


def _line(language: str, line: ai.EnglishLineShape | None) -> EnglishLineOut | None:
    if line is None:
        return None
    return EnglishLineOut(text=line.text, meaning=comfort.meaning(language, line.meaning))


# ---------- Chat ----------


class AnswersIn(BaseModel):
    topic: str | None = Field(None, max_length=300)
    date: str | None = Field(None, max_length=80)
    time: str | None = Field(None, max_length=80)
    audience: str | None = Field(None, max_length=200)
    fear: str | None = Field(None, max_length=300)


class HistoryIn(BaseModel):
    role: Literal["student", "chanakya"]
    text: str = Field(max_length=2000)


class ReplyIn(BaseModel):
    reason_id: str = Field(min_length=1, max_length=64)
    reason_label: str = Field(min_length=1, max_length=120)
    stage: ai.Stage
    answers: AnswersIn = Field(default_factory=AnswersIn)
    message: str = Field(min_length=1, max_length=2000)
    history: list[HistoryIn] = Field(default_factory=list, max_length=20)
    next_question: str | None = Field(
        None, max_length=300, description="The app's next follow-up question, asked in the comfort language"
    )


class ReplyOut(BaseModel):
    reply: str
    english_line: EnglishLineOut | None
    remaining: int = Field(description="Chanakya messages left today")


@router.post("/reply")
async def chat_reply(body: ReplyIn, student: CurrentStudent) -> ReplyOut:
    """One chat turn. Counts as one of today's 20 Chanakya messages (given back if the AI can't answer)."""
    if not body.message.strip():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "Type or say something first.", "code": "invalid_input"},
        )
    language = comfort.normalise(student.profile.comfort_language)
    ticket = await daily_limits.take(student.id, "chat_messages")
    try:
        result = await ai.reply(
            reason_label=body.reason_label,
            stage=body.stage,
            answers={key: value for key, value in body.answers.model_dump().items() if value},
            message=body.message,
            history=[(item.role, item.text) for item in body.history[-10:]],
            next_question=body.next_question,
            language=language,
            user_id=student.id,
        )
    except AiUnavailable as error:
        await daily_limits.give_back(ticket)
        raise _unavailable() from error
    return ReplyOut(
        reply=result.reply,
        english_line=_line(language, result.english_line),
        remaining=ticket.remaining or 0,
    )


# ---------- The "Before you record" card ----------


class BriefIn(BaseModel):
    reason_id: str = Field(min_length=1, max_length=64)
    reason_label: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=300)
    time_limit_sec: int = Field(ge=10, le=1800)
    level: ai.Level = "building"


class BriefOut(BaseModel):
    tips: list[str]
    structure: list[str]
    opening_line: EnglishLineOut
    warm_up: str


@router.post("/brief")
async def record_brief(body: BriefIn, student: CurrentStudent) -> BriefOut:
    """Doesn't count toward the daily limits (only a guard against runaway use)."""
    await ratelimit.hit(f"ai:chanakya-brief:{student.id}", limit=100, per_seconds=DAY)
    language = comfort.normalise(student.profile.comfort_language)
    try:
        result = await ai.brief(
            reason_label=body.reason_label,
            topic=body.topic,
            time_limit_sec=body.time_limit_sec,
            level=body.level,
            language=language,
            user_id=student.id,
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    opening = _line(language, result.opening_line)
    assert opening is not None
    return BriefOut(
        tips=result.tips, structure=result.structure, opening_line=opening, warm_up=result.warm_up
    )


# ---------- Scoring a practice attempt ----------


class ContextIn(BaseModel):
    reason_id: str = Field(min_length=1, max_length=64)
    reason_label: str = Field(min_length=1, max_length=120)
    topic: str = Field("", max_length=300)
    time_limit_sec: int | None = Field(None, ge=0, le=1800)


class MetricsIn(BaseModel):
    """The phone's measures (src/features/speech/metrics.ts)."""

    duration_sec: float = Field(ge=0, le=3600)
    words_per_minute: float = Field(ge=0, le=1000)
    fillers_per_minute: float = Field(ge=0, le=1000)
    filler_words: dict[str, int] = Field(default_factory=dict, max_length=30)
    long_pauses: int = Field(0, ge=0, le=1000)
    volume_mean: float = Field(description="dBFS, e.g. -24")
    quiet_share: float = Field(ge=0, le=1)
    ending_strength: float | None = Field(None, ge=0, le=5)
    time_use: float | None = Field(None, ge=0, le=20)


class PhoneScoresIn(BaseModel):
    confidence: int = Field(ge=0, le=100)
    voice_tone: int = Field(ge=0, le=100)


class ScoreIn(BaseModel):
    transcript: str = Field(max_length=12000)
    context: ContextIn
    metrics: MetricsIn
    phone_scores: PhoneScoresIn


class GrammarOut(BaseModel):
    said: str
    better: str
    why: str


class BetterVersionOut(BaseModel):
    quote: str
    rewrite: str
    meaning: str | None


class ScoreOut(BaseModel):
    confidence: int
    voice_tone: int
    content: int
    overall: int
    tip: str
    best_line: str | None
    better_version: BetterVersionOut | None
    grammar: list[GrammarOut]
    remaining: int = Field(
        description="Scored sessions left in the free allowance (this week on the free plan)"
    )
    model_speech: ModelSpeechOut | None = Field(
        None, description="The speech done well (founder C3); null when it couldn't be written"
    )


def _measures(metrics: MetricsIn) -> str:
    fillers = ", ".join(
        f"“{word[:30]}” ×{count}"
        for word, count in sorted(metrics.filler_words.items(), key=lambda item: -item[1])[:5]
    )
    lines = [
        f"- Length: {round(metrics.duration_sec)} s, {round(metrics.words_per_minute)} words per minute",
        f"- Fillers: {metrics.fillers_per_minute:.1f} per minute" + (f" ({fillers})" if fillers else ""),
        f"- Pauses longer than 3 seconds: {metrics.long_pauses}",
        f"- Volume: {metrics.volume_mean:.0f} dB average, "
        f"{round(metrics.quiet_share * 100)}% of the speech too quiet",
    ]
    if metrics.ending_strength is not None:
        lines.append(f"- Sentence endings: {round(metrics.ending_strength * 100)}% of the opening loudness")
    if metrics.time_use is not None:
        lines.append(f"- Time used: {round(metrics.time_use * 100)}% of the time limit")
    return "\n".join(lines)


@router.post("/score")
async def score_attempt(body: ScoreIn, student: CurrentStudent) -> ScoreOut:
    """The AI part of a practice score. Counts as one of the week's free scored sessions (given back on
    503)."""
    if len(body.transcript.split()) < MIN_WORDS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "That was too short to score. Try speaking for a little longer.",
                "code": "too_short",
            },
        )
    language = comfort.normalise(student.profile.comfort_language)
    ticket = await daily_limits.take(student.id, "scored_attempts")
    # The score and the model speech are written side by side; a failed model speech never fails the score.
    scoring, improving = await asyncio.gather(
        ai.score(
            transcript=body.transcript,
            reason_label=body.context.reason_label,
            topic=body.context.topic,
            time_limit_sec=body.context.time_limit_sec,
            measures=_measures(body.metrics),
            confidence=body.phone_scores.confidence,
            voice_tone=body.phone_scores.voice_tone,
            language=language,
            user_id=student.id,
        ),
        model_speech.improve(
            transcript=body.transcript,
            kind="chanakya",
            context=(
                f"Speaking situation: {body.context.reason_label}\n"
                f"Topic: {body.context.topic or 'free practice'}"
                + (
                    f"\nTime limit: {body.context.time_limit_sec} seconds"
                    if body.context.time_limit_sec
                    else ""
                )
            ),
            language=language,
            user_id=student.id,
        ),
        return_exceptions=True,
    )
    if isinstance(scoring, BaseException):
        await daily_limits.give_back(ticket)
        if isinstance(scoring, AiUnavailable):
            raise _unavailable() from scoring
        raise scoring
    result = scoring
    if isinstance(improving, BaseException) and not isinstance(improving, AiUnavailable):
        log.warning("Model speech failed: %r", improving)
    confidence = max(0, min(100, body.phone_scores.confidence + result.confidence_adjust))
    voice_tone = max(0, min(100, body.phone_scores.voice_tone + result.voice_tone_adjust))
    better = result.better_version
    return ScoreOut(
        confidence=confidence,
        voice_tone=voice_tone,
        content=result.content,
        # The same equal weighting as the phone's own score (src/features/speech/score.ts).
        overall=round((confidence + voice_tone + result.content) / 3),
        tip=result.tip,
        best_line=result.best_line or None,
        better_version=(
            BetterVersionOut(
                quote=better.quote, rewrite=better.rewrite, meaning=comfort.meaning(language, better.meaning)
            )
            if better
            else None
        ),
        grammar=[GrammarOut(said=item.said, better=item.better, why=item.why) for item in result.grammar],
        remaining=ticket.remaining or 0,
        model_speech=None if isinstance(improving, BaseException) else model_speech.out(improving),
    )


# ---------- Bridge: Say it in English, Translate my speech, Word help (spec 3b) ----------


def _nothing_said(text: str) -> None:
    if not text.strip():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "Say something first.", "code": "too_short"},
        )


class SayItIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000, description="What the student said in Tamil or Hindi")
    source_language: bridge.Source


class SayItOut(BaseModel):
    simple: EnglishLineOut
    confident: EnglishLineOut
    remaining: int = Field(
        description="Scored sessions left in the free allowance (this week on the free plan)"
    )


@router.post("/say-it")
async def say_it(body: SayItIn, student: CurrentStudent) -> SayItOut:
    """One Tamil or Hindi sentence as a Simple and a Confident English version. Counts as one of the week's
    free scored sessions (given back on 503)."""
    _nothing_said(body.text)
    language = comfort.normalise(student.profile.comfort_language)
    ticket = await daily_limits.take(student.id, "scored_attempts")
    try:
        result = await bridge.say_it(
            text=body.text, source=body.source_language, language=language, user_id=student.id
        )
    except AiUnavailable as error:
        await daily_limits.give_back(ticket)
        raise _unavailable() from error
    simple = EnglishLineOut(text=result.simple.text, meaning=comfort.meaning(language, result.simple.meaning))
    confident = EnglishLineOut(
        text=result.confident.text, meaning=comfort.meaning(language, result.confident.meaning)
    )
    return SayItOut(simple=simple, confident=confident, remaining=ticket.remaining)


class TranslateIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000, description="A Tamil or Hindi speech, up to 2 minutes")
    source_language: bridge.Source


class SentenceOut(BaseModel):
    source: str
    english: str


class TranslateOut(BaseModel):
    sentences: list[SentenceOut]
    english_text: str = Field(description="The English sentences as one speech")
    remaining: int = Field(
        description="Scored sessions left in the free allowance (this week on the free plan)"
    )


@router.post("/translate")
async def translate(body: TranslateIn, student: CurrentStudent) -> TranslateOut:
    """A whole Tamil or Hindi speech in English, sentence by sentence. Counts as one of the week's free scored
    sessions (given back on 503)."""
    _nothing_said(body.text)
    language = comfort.normalise(student.profile.comfort_language)
    ticket = await daily_limits.take(student.id, "scored_attempts")
    try:
        sentences = await bridge.translate(
            text=body.text, source=body.source_language, language=language, user_id=student.id
        )
    except AiUnavailable as error:
        await daily_limits.give_back(ticket)
        raise _unavailable() from error
    return TranslateOut(
        sentences=[SentenceOut(source=item.source, english=item.english) for item in sentences],
        english_text=" ".join(item.english for item in sentences),
        remaining=ticket.remaining,
    )


WORD = re.compile(r"[a-z][a-z'-]{0,39}")
EDGES = ".,!?;:\"'()[]“”‘’"


class WordIn(BaseModel):
    word: str = Field(min_length=1, max_length=60)
    context_sentence: str = Field("", max_length=300)


class WordOut(BaseModel):
    word: str
    meaning: str = Field(description="In the comfort language")
    example: str = Field(description="One English example sentence")


@router.post("/word")
async def word_help(body: WordIn, student: CurrentStudent, session: Session) -> WordOut:
    """Word help: one English word's meaning in the comfort language, asked once per (word, language) and then
    served from the cache. Doesn't count toward the daily limits."""
    word = body.word.replace("’", "'").strip().strip(EDGES).lower()
    if not WORD.fullmatch(word):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"message": "Tap one English word.", "code": "invalid_input"},
        )
    language = comfort.normalise(student.profile.comfort_language)
    cached = await session.scalar(
        select(WordMeaning).where(WordMeaning.word == word, WordMeaning.language == language)
    )
    if cached is not None:
        return WordOut(word=word, meaning=cached.meaning, example=cached.example)
    await ratelimit.hit(f"ai:chanakya-word:{student.id}", limit=200, per_seconds=DAY)
    try:
        result = await bridge.word_help(
            word=word, context=body.context_sentence, language=language, user_id=student.id
        )
    except AiUnavailable as error:
        raise _unavailable() from error
    await session.execute(
        insert(WordMeaning)
        .values(word=word, language=language, meaning=result.meaning, example=result.example)
        .on_conflict_do_nothing()
    )
    await session.commit()
    return WordOut(word=word, meaning=result.meaning, example=result.example)


# ---------- Today's allowance ----------


class AllowanceOut(BaseModel):
    used: int
    limit: int
    remaining: int
    period: str | None = Field(
        None, description="day or week (free scored sessions start again Monday 00:00 India time)"
    )


class UsageOut(BaseModel):
    day: str = Field(description="The India date the counts are for, YYYY-MM-DD")
    scored_attempts: AllowanceOut
    chat_messages: AllowanceOut


@router.get("/usage")
async def usage_today(student: CurrentStudent) -> UsageOut:
    """Today's counts and limits (from the admin's plan settings; the fair-use cap on Chanakya Unlimited)."""
    statuses = await daily_limits.allowance(student.id)

    def allowance(kind: daily_limits.Kind) -> AllowanceOut:
        status_ = statuses[kind]
        limit = status_.limit or 0
        return AllowanceOut(
            used=status_.used, limit=limit, remaining=max(0, limit - status_.used), period=status_.period
        )

    return UsageOut(
        day=daily_limits.today().isoformat(),
        scored_attempts=allowance("scored_attempts"),
        chat_messages=allowance("chat_messages"),
    )
