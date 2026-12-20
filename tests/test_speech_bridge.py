"""The model speech (founder C3), the bridge features (spec 3b: Say it in English, Translate my speech, Word
help) and Tamil and Hindi speech-to-text (founder C4). Gemini and Deepgram are faked."""

from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

from app.ai import deepgram
from app.core.db import SessionLocal
from app.models import WordMeaning
from app.modules.chanakya import ai, bridge, model_speech
from tests.test_chanakya_api import SCORE, SCORE_BODY, TRANSCRIPT, Student, fake, set_language, student

__all__ = ["student"]  # the fixture, shared with the Chanakya tests

MUN_CONTEXT = {
    "committee": "UN Security Council",
    "committee_slug": "unsc",
    "agenda": "Strengthening peacekeeping mandates",
    "country": "India",
}
MUN_SPEECH = (
    "India think peacekeeping mandate must be realistic. Missions without money they fail the civilians. "
    "So we want funding first."
)

MODEL = {
    "text": (
        "Good morning, everyone. I doubt that homework helps us. We must discuss sleep, because tired "
        "students learn less. So we should have less homework."
    ),
    "changes": [
        {
            "original": "I am having a doubt that homework helps us.",
            "improved": "I doubt that homework helps us.",
            "why": "‘am having’ இங்கே தேவையில்லை.",
        },
        {
            # Quoted from the speech without its punctuation or capitals: still an exact quote.
            "original": "so i think maybe we should have less homework",
            "improved": "So we should have less homework.",
            "why": "நேரடியாக சொல்லுங்கள்.",
        },
        {
            "original": "Homework is a burden.",
            "improved": "I doubt that homework helps us.",
            "why": "Invented.",
        },
        {"original": "We must discuss about sleep", "improved": "A sentence not in the text.", "why": "No."},
        {"original": "Good morning everyone.", "improved": "Good morning, everyone.", "why": "Same words."},
        {
            "original": "I am having",
            "improved": "I doubt that homework helps us.",
            "why": "Too short a quote.",
        },
    ],
}


def patch_ai(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], seen: dict[str, Any] | None = None
) -> None:
    generate = fake(answers, seen)
    for module in (ai, model_speech, bridge):
        monkeypatch.setattr(module, "generate", generate)


async def used_this_week(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    usage = (await client.get("/v1/chanakya/usage", headers=headers)).json()
    return int(usage["scored_attempts"]["used"])


# ---------- C3: the model speech ----------


async def test_score_returns_the_model_speech_with_only_exact_quotes(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    await set_language(client, headers, "ta")
    seen: dict[str, Any] = {}
    patch_ai(monkeypatch, {"chanakya.score": SCORE, "chanakya.model_speech": MODEL}, seen)
    response = await client.post("/v1/chanakya/score", headers=headers, json=SCORE_BODY)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["content"] == 70 and body["remaining"] == 4  # the score is unchanged
    speech = body["model_speech"]
    assert speech["text"] == MODEL["text"]
    # Kept: originals quoted exactly from the transcript whose improved sentence is in the text.
    assert [change["original"] for change in speech["changes"]] == [
        "I am having a doubt that homework helps us.",
        "so i think maybe we should have less homework",
    ]
    assert speech["changes"][0]["why"] == "‘am having’ இங்கே தேவையில்லை."
    call = seen["chanakya.model_speech"]
    assert call["language"] == "ta" and TRANSCRIPT in call["prompt"]
    assert "never add new facts" in call["prompt"] and "Class speech" in call["prompt"]


async def test_the_score_never_waits_on_a_failed_model_speech(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    patch_ai(monkeypatch, {"chanakya.score": SCORE})
    body = (await client.post("/v1/chanakya/score", headers=headers, json=SCORE_BODY)).json()
    assert body["content"] == 70 and body["model_speech"] is None


async def test_a_model_speech_that_changes_the_length_is_dropped(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    padded = MODEL | {"text": MODEL["text"] + " Also, sport and music matter a great deal to us all." * 8}
    patch_ai(monkeypatch, {"chanakya.score": SCORE, "chanakya.model_speech": padded})
    body = (await client.post("/v1/chanakya/score", headers=headers, json=SCORE_BODY)).json()
    assert body["model_speech"] is None


async def test_a_failed_score_gives_the_attempt_back_even_with_a_model_speech(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    patch_ai(monkeypatch, {"chanakya.model_speech": MODEL})
    failed = await client.post("/v1/chanakya/score", headers=headers, json=SCORE_BODY)
    assert failed.status_code == 503
    assert await used_this_week(client, headers) == 0


GSL_MODEL = {
    "text": (
        "Honourable Chair, fellow delegates. The delegate of India firmly believes that peacekeeping "
        "mandates must be realistic. Missions without funding fail civilians. The delegation of India "
        "therefore urges funding first. The delegate of India yields the floor to the Chair."
    ),
    "changes": [
        {
            "original": "India think peacekeeping mandate must be realistic.",
            "improved": "The delegate of India firmly believes that peacekeeping mandates must be realistic.",
            "why": "Speak as the delegation, in the third person.",
        },
        {
            "original": "India yields.",
            "improved": "Missions without funding fail civilians.",
            "why": "Invented.",
        },
    ],
}


async def test_mun_model_speech_uses_mun_phrasing(student: Student, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers = student
    await set_language(client, headers, "hi_latn")
    seen: dict[str, Any] = {}
    patch_ai(monkeypatch, {"mun.model_speech": GSL_MODEL}, seen)
    response = await client.post(
        "/v1/mun/model-speech", headers=headers, json={**MUN_CONTEXT, "kind": "gsl", "transcript": MUN_SPEECH}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["language"] == "hi_latn"
    assert body["model_speech"]["text"].startswith("Honourable Chair, fellow delegates.")
    assert [change["original"] for change in body["model_speech"]["changes"]] == [
        "India think peacekeeping mandate must be realistic."
    ]
    prompt = seen["mun.model_speech"]["prompt"]
    assert (
        "General Speakers' List" in prompt and "The delegate of India yields the floor to the Chair" in prompt
    )
    assert "UN Security Council" in prompt and seen["mun.model_speech"]["language"] == "hi_latn"


async def test_mun_caucus_model_speech_keeps_to_the_subtopic(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    seen: dict[str, Any] = {}
    patch_ai(monkeypatch, {"mun.model_speech": GSL_MODEL}, seen)
    body = {**MUN_CONTEXT, "kind": "caucus", "subtopic": "Funding missions", "transcript": MUN_SPEECH}
    assert (await client.post("/v1/mun/model-speech", headers=headers, json=body)).status_code == 200
    prompt = seen["mun.model_speech"]["prompt"]
    assert (
        "moderated caucus" in prompt
        and "Funding missions" in prompt
        and "Thank you, Honourable Chair" in prompt
    )


async def test_mun_model_speech_too_short_or_unavailable(student: Student) -> None:
    client, headers = student
    short = await client.post(
        "/v1/mun/model-speech",
        headers=headers,
        json={**MUN_CONTEXT, "kind": "gsl", "transcript": "India agrees."},
    )
    assert short.status_code == 422 and short.json()["detail"]["code"] == "too_short"
    failed = await client.post(
        "/v1/mun/model-speech", headers=headers, json={**MUN_CONTEXT, "kind": "gsl", "transcript": MUN_SPEECH}
    )
    assert failed.status_code == 503 and failed.json()["detail"]["code"] == "ai_unavailable"


# ---------- C4: Say it in English ----------

SAY_IT = {
    "simple": {"text": "I want to join the 2 clubs.", "meaning": "நான் 2 கிளப்புகளில் சேர விரும்புகிறேன்."},
    "confident": {"text": "I would love to join both clubs, all 2 of them.", "meaning": "இரண்டிலும் சேர ஆசை."},
}


async def test_say_it_gives_simple_and_confident_versions(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    await set_language(client, headers, "ta")
    seen: dict[str, Any] = {}
    patch_ai(monkeypatch, {"chanakya.say_it": SAY_IT}, seen)
    response = await client.post(
        "/v1/chanakya/say-it",
        headers=headers,
        json={"text": "நான் 2 கிளப்பில் சேர விரும்புகிறேன்", "source_language": "ta"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["simple"] == SAY_IT["simple"] and body["confident"] == SAY_IT["confident"]
    assert body["remaining"] == 4 and await used_this_week(client, headers) == 1  # one try
    prompt = seen["chanakya.say_it"]["prompt"]
    assert "in Tamil" in prompt and "not word for word" in prompt and "Never add a fact" in prompt


async def test_say_it_for_english_students_has_no_meanings(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    patch_ai(monkeypatch, {"chanakya.say_it": SAY_IT})
    body = (
        await client.post(
            "/v1/chanakya/say-it", headers=headers, json={"text": "मुझे 2 क्लब चाहिए", "source_language": "hi"}
        )
    ).json()
    assert body["simple"]["meaning"] is None and body["confident"]["meaning"] is None


@pytest.mark.parametrize(
    "answer",
    [
        # A number the student said went missing.
        SAY_IT | {"simple": {"text": "I want to join the clubs.", "meaning": ""}},
        # Tamil letters inside the English.
        SAY_IT | {"confident": {"text": "I want to join கிளப் 2.", "meaning": ""}},
    ],
)
async def test_say_it_that_breaks_the_rules_falls_back_and_gives_the_try_back(
    student: Student, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    client, headers = student
    patch_ai(monkeypatch, {"chanakya.say_it": answer})
    response = await client.post(
        "/v1/chanakya/say-it", headers=headers, json={"text": "நான் 2 கிளப்பில் சேர", "source_language": "ta"}
    )
    assert response.status_code == 503 and response.json()["detail"]["code"] == "ai_unavailable"
    assert await used_this_week(client, headers) == 0


async def test_say_it_checks_its_input(student: Student) -> None:
    client, headers = student
    blank = await client.post(
        "/v1/chanakya/say-it", headers=headers, json={"text": "  ", "source_language": "ta"}
    )
    assert blank.status_code == 422
    french = await client.post(
        "/v1/chanakya/say-it", headers=headers, json={"text": "Bonjour", "source_language": "fr"}
    )
    assert french.status_code == 422


# ---------- C4: Translate my speech ----------

TRANSLATION = {
    "sentences": [
        {"source": "எல்லாருக்கும் வணக்கம்", "english": "Good morning, everyone."},
        {"source": "நம் பள்ளியில் 300 மரங்கள் உள்ளன", "english": "Our school has 300 trees."},
        {"source": "", "english": "  "},  # empty: dropped
    ]
}


async def test_translate_gives_the_speech_sentence_by_sentence(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    seen: dict[str, Any] = {}
    patch_ai(monkeypatch, {"chanakya.translate": TRANSLATION}, seen)
    response = await client.post(
        "/v1/chanakya/translate",
        headers=headers,
        json={"text": "எல்லாருக்கும் வணக்கம் நம் பள்ளியில் 300 மரங்கள் உள்ளன", "source_language": "ta"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["english"] for item in body["sentences"]] == [
        "Good morning, everyone.",
        "Our school has 300 trees.",
    ]
    assert body["sentences"][1]["source"] == "நம் பள்ளியில் 300 மரங்கள் உள்ளன"
    assert body["english_text"] == "Good morning, everyone. Our school has 300 trees."
    assert body["remaining"] == 4 and await used_this_week(client, headers) == 1
    assert "keep every name and every number" in seen["chanakya.translate"]["prompt"].lower()


async def test_translate_that_loses_a_number_falls_back(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    wrong = {"sentences": [{"source": "300 மரங்கள்", "english": "Our school has many trees."}]}
    patch_ai(monkeypatch, {"chanakya.translate": wrong})
    response = await client.post(
        "/v1/chanakya/translate", headers=headers, json={"text": "300 மரங்கள்", "source_language": "ta"}
    )
    assert response.status_code == 503
    assert await used_this_week(client, headers) == 0


async def test_translations_count_toward_the_weekly_limit(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Translate and Say it share the 5 free Chanakya sessions a week (v3.2 part 7)."""
    client, headers = student
    patch_ai(monkeypatch, {"chanakya.translate": TRANSLATION, "chanakya.say_it": SAY_IT})
    text = {"text": "நம் பள்ளியில் மரங்கள் உள்ளன", "source_language": "ta"}
    for route in ("translate", "say-it", "translate", "say-it", "translate"):
        assert (await client.post(f"/v1/chanakya/{route}", headers=headers, json=text)).status_code == 200
    blocked = await client.post("/v1/chanakya/say-it", headers=headers, json=text)
    assert blocked.status_code == 429 and blocked.json()["detail"]["kind"] == "scored_attempts"


# ---------- Word help ----------


async def test_word_help_is_cached_per_word_and_language(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    async with SessionLocal() as session:
        await session.execute(delete(WordMeaning).where(WordMeaning.word == "mandate"))
        await session.commit()
    calls: list[dict[str, Any]] = []

    async def generate(*, feature: str, shape: type[Any], **kwargs: Any) -> Any:
        calls.append(kwargs)
        return shape.model_validate(
            {"meaning": "ஒரு அதிகாரப்பூர்வ உத்தரவு", "example": "The team has a clear mandate."}
        )

    monkeypatch.setattr(bridge, "generate", generate)
    await set_language(client, headers, "ta")
    first = await client.post(
        "/v1/chanakya/word",
        headers=headers,
        json={"word": "Mandate,", "context_sentence": "A realistic mandate."},
    )
    assert first.status_code == 200, first.text
    assert first.json() == {
        "word": "mandate",
        "meaning": "ஒரு அதிகாரப்பூர்வ உத்தரவு",
        "example": "The team has a clear mandate.",
    }
    again = await client.post("/v1/chanakya/word", headers=headers, json={"word": "mandate"})
    assert again.json() == first.json() and len(calls) == 1  # served from the cache
    assert calls[0]["language"] == "ta" and "A realistic mandate." in calls[0]["prompt"]

    await set_language(client, headers, "hi")
    await client.post("/v1/chanakya/word", headers=headers, json={"word": "mandate"})
    assert len(calls) == 2  # a new language asks again
    async with SessionLocal() as session:
        rows = (
            await session.scalars(select(WordMeaning.language).where(WordMeaning.word == "mandate"))
        ).all()
    assert sorted(rows) == ["hi", "ta"]


async def test_word_help_takes_one_english_word(student: Student, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers = student
    for word in ["two words", "வணக்கம்", "123", "!!"]:
        response = await client.post("/v1/chanakya/word", headers=headers, json={"word": word})
        assert response.status_code == 422, word
    unavailable = await client.post("/v1/chanakya/word", headers=headers, json={"word": "zebrafish"})
    assert unavailable.status_code == 503


# ---------- C4: Tamil and Hindi speech-to-text ----------


async def test_transcribe_takes_tamil_and_hindi_only_for_the_bridge(
    student: Student, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, headers = student
    seen: dict[str, Any] = {}

    async def transcribe(audio: bytes, content_type: str, **kwargs: Any) -> tuple[str, float]:
        seen.update(kwargs)
        return "எல்லாருக்கும் வணக்கம்", 3.0

    monkeypatch.setattr(deepgram, "transcribe", transcribe)
    audio = {"file": ("bridge.m4a", b"\0" * 4000, "audio/m4a")}
    wrong = await client.post(
        "/v1/mun/transcribe", headers=headers, data={"purpose": "speech", "language": "ta"}, files=audio
    )
    assert wrong.status_code == 422
    ok = await client.post(
        "/v1/mun/transcribe", headers=headers, data={"purpose": "bridge", "language": "ta"}, files=audio
    )
    assert ok.status_code == 200 and ok.json()["text"] == "எல்லாருக்கும் வணக்கம்"
    assert seen == {"feature": "chanakya.bridge", "user_id": seen["user_id"], "language": "ta"}
    line = await client.post("/v1/mun/transcribe", headers=headers, data={"purpose": "line"}, files=audio)
    assert line.status_code == 200 and seen["feature"] == "chanakya.line" and seen["language"] == "en"


async def test_deepgram_is_asked_in_the_students_language(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, Any] = {}

    class Response:
        status_code = 200
        text = ""

        def json(self) -> dict[str, Any]:
            return {
                "results": {"channels": [{"alternatives": [{"transcript": " नमस्ते "}]}]},
                "metadata": {"duration": 2.0},
            }

    class Client:
        def __init__(self, **_: Any) -> None:
            pass

        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> Response:
            sent.update(kwargs["params"])
            return Response()

    monkeypatch.setattr(deepgram.httpx, "AsyncClient", Client)
    monkeypatch.setattr(deepgram, "get_settings", lambda: type("S", (), {"deepgram_api_key": "key"})())
    text, seconds = await deepgram.transcribe(
        b"\0" * 10, "audio/m4a", feature="chanakya.bridge", user_id=None, language="hi"
    )
    assert (text, seconds) == ("नमस्ते", 2.0)
    assert sent["language"] == "hi" and sent["model"] == "nova-3"
