"""The study-guide library (C10): retrieval ranking with fake embeddings, the copyright rule, caucus topics,
the agenda helper, the research pack and its cache, students' private guides, and the admin pages."""

import hashlib
import json
import math
import re
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import func, select, update

from app.ai import embeddings
from app.ai.gemini import AiUnavailable
from app.core.db import SessionLocal
from app.main import app
from app.models import AiCall, Guide, GuideSection, ResearchPack
from app.models.base import utcnow
from app.modules.guides import ai as guides_ai
from app.modules.guides import retrieval
from app.modules.guides.library import GuideInput, add_guide, split_sections
from app.modules.guides.seeding import load, seed_rows
from app.modules.mun import ai as mun_ai
from tests.test_chanakya_api import set_language
from tests.test_student_auth import PASSWORD, auth, signed_up_and_verified

AGENDA = "Protecting people displaced by climate change"
PREP = {"committee": "UN General Assembly", "committee_slug": "unga", "agenda": AGENDA, "country": "India"}

CLIMATE_TEXT = (
    "Rising seas and stronger cyclones force families from coastal villages. People displaced by climate "
    "change often cross no border, so refugee law does not cover them. Small island states ask for planned "
    "relocation and a fund for climate displacement, while host countries ask who will pay for shelter."
)
NUCLEAR_TEXT = (
    "The treaty on the non-proliferation of nuclear weapons rests on disarmament, non-proliferation and "
    "peaceful use of nuclear energy. Warheads, enrichment and verification by inspectors are the core issues."
)
# A conference guide's sentence that must never reach a student.
SECRET = (
    "Delegates should weigh the tension between sovereign border control and the moral duty owed to "
    "communities whose homelands are disappearing beneath the ocean"
)


# ---------- Fakes ----------


def fake_vector(text: str) -> list[float]:
    """A bag of words hashed into 768 numbers, plus a constant so every pair is a little alike."""
    vector = [0.0] * embeddings.DIMENSIONS
    vector[0] = 1.0
    for word in re.findall(r"[a-z]{4,}", text.lower()):
        vector[1 + int(hashlib.sha256(word.encode()).hexdigest(), 16) % (embeddings.DIMENSIONS - 1)] += 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector]


@pytest.fixture
def fake_embeddings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def embed(texts: list[str], *, purpose: str, feature: str, user_id: int | None = None) -> Any:
        calls.extend(texts)
        return [fake_vector(text) for text in texts]

    monkeypatch.setattr(embeddings, "embed", embed)
    # Bag-of-words similarities run lower than Gemini's; the cut-off still separates related from unrelated.
    monkeypatch.setattr(retrieval, "MIN_SIMILARITY", 0.2)
    return calls


def fake_generate(answers: dict[str, Any], prompts: dict[str, str] | None = None) -> Any:
    async def generate(*, feature: str, shape: type[BaseModel], prompt: str = "", **_: Any) -> BaseModel:
        if prompts is not None:
            prompts[feature] = prompt
        if feature not in answers:
            raise AiUnavailable("no fake answer")
        answer = answers[feature]
        return shape.model_validate(answer() if callable(answer) else answer)

    return generate


def make_pdf(lines: list[str]) -> bytes:
    """A small one-page PDF with real text, built by hand."""
    stream = (
        "BT /F1 11 Tf 50 780 Td 14 TL "
        + " ".join(
            "(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj T*"
            for line in lines
        )
        + " ET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] "
        "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


GUIDE_LINES = [
    "Background Guide: Climate Displacement",
    "The Pacific island of Tuvalu is planning managed retreat as sea levels rise each year.",
    "Delegates should consider a regional visa for climate-displaced Pacific islanders.",
    "Funding for relocation of islanders could come from the loss and damage fund agreed at COP27.",
    "Coastal Bangladesh sees millions displaced by cyclones and river erosion every monsoon season.",
]


async def add(text: str, **fields: Any) -> Guide:
    async with SessionLocal() as session:
        guide, _, _ = await add_guide(
            session, GuideInput(**{"kind": "un", "can_show_text": True, **fields}), text
        )
        await session.commit()
        return guide


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def headers(client: httpx.AsyncClient) -> dict[str, str]:
    return auth(await signed_up_and_verified(client))


def topics(based: list[list[str]], why: str = "It matters to India's coastal states.") -> dict[str, Any]:
    titles = [
        "Why sea-level rise is driving people from Pacific atolls",
        "Legal status of people who cross borders after disasters",
        "A regional relocation framework under the Global Compact for Migration",
        "Using the loss and damage fund to pay for planned relocation",
    ]
    return {
        "topics": [
            {"title": title, "why": why, "angle": angle, "based_on": refs}
            for title, angle, refs in zip(titles, guides_ai.ANGLES, based, strict=True)
        ]
    }


# ---------- Splitting and retrieval ----------


def test_split_sections_follows_headings_and_keeps_sections_small() -> None:
    text = (
        "INTRODUCTION\n\n"
        + ("Climate change displaces people. " * 60)
        + "\n\nFunding Options\n\n"
        + ("A fund pays for relocation. " * 5)
    )
    sections = split_sections(text)
    assert sections[0][0] == "INTRODUCTION"
    assert all(len(body) <= 1800 for _, body in sections)
    assert sections[-1][0] == "Funding Options"


async def test_retrieval_ranks_matching_sections_and_drops_unrelated(fake_embeddings: list[str]) -> None:
    climate = await add(
        CLIMATE_TEXT,
        title="Climate displacement explainer",
        committee="UN General Assembly",
        committee_slug="unga",
    )
    await add(NUCLEAR_TEXT, title="Non-proliferation primer", committee="DISEC", committee_slug="disec")
    # The same text written for another committee ranks just below the matching committee's guide.
    other = await add(
        CLIMATE_TEXT, title="UNHRC climate guide", committee="UN Human Rights Council", committee_slug="unhrc"
    )
    async with SessionLocal() as session:
        hits = await retrieval.search(
            session, committee="UN General Assembly", committee_slug="unga", agenda=AGENDA
        )
    assert [hit.guide_id for hit in hits] == [climate.id, other.id]
    assert hits[0].score > hits[1].score
    assert all("non-proliferation" not in hit.guide_title.lower() for hit in hits)


async def test_keyword_search_when_embeddings_are_unavailable() -> None:
    await add(CLIMATE_TEXT, title="Climate displacement explainer")
    await add(NUCLEAR_TEXT, title="Non-proliferation primer")
    async with SessionLocal() as session:  # no Gemini key in tests: embed() raises, keywords take over
        hits = await retrieval.search(session, committee="UN General Assembly", agenda=AGENDA)
    assert [hit.guide_title for hit in hits] == ["Climate displacement explainer"]


async def test_seed_sources_load_once_with_links(fake_embeddings: list[str]) -> None:
    async with SessionLocal() as session:
        first = await load(session, seed_rows())
        again = await load(session, seed_rows())
        await session.commit()
        urls = list(await session.scalars(select(Guide.source_url)))
    assert len(first.added) == 4 and first.embedded == 4 and not first.problems
    assert len(again.skipped) == 4 and not again.added
    assert all(url and url.startswith("https://") for url in urls)


# ---------- Caucus topics ----------


async def test_caucus_topics_show_their_real_sources_only(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guide = await add(
        CLIMATE_TEXT,
        title="Climate displacement explainer",
        source_url="https://example.org/climate",
        committee_slug="unga",
    )
    prompts: dict[str, str] = {}
    # S9 doesn't exist: it is dropped, never turned into a made-up source.
    monkeypatch.setattr(
        guides_ai,
        "generate",
        fake_generate({"mun.caucus_topics": topics([["S1"], ["S9"], [], ["s1"]])}, prompts),
    )
    response = await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["grounded"] == "guides"
    assert [item["angle"] for item in data["topics"]] == ["causes", "people", "solutions", "funding"]
    first = data["topics"][0]["based_on"]
    assert first == [
        {
            "guide_id": str(guide.id),
            "section_id": first[0]["section_id"],
            "guide_title": "Climate displacement explainer",
            "url": "https://example.org/climate",
        }
    ]
    assert data["topics"][1]["based_on"] == [] and data["topics"][2]["based_on"] == []
    assert "Rising seas and stronger cyclones" in prompts["mun.caucus_topics"]


async def test_template_topics_are_refused(
    client: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = topics([[], [], [], []])
    answer["topics"][3]["title"] = f"Funding and resources: {AGENDA}"
    monkeypatch.setattr(guides_ai, "generate", fake_generate({"mun.caucus_topics": answer}))
    response = await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "ai_unavailable"

    missing_angle = topics([[], [], [], []])
    missing_angle["topics"][3]["angle"] = "causes"
    monkeypatch.setattr(guides_ai, "generate", fake_generate({"mun.caucus_topics": missing_angle}))
    assert (await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)).status_code == 503


async def test_no_close_match_falls_back_to_un_sources_then_none(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        guides_ai, "generate", fake_generate({"mun.caucus_topics": topics([["S1"], [], [], []])})
    )
    empty = (await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)).json()
    assert empty["grounded"] == "none" and all(not item["based_on"] for item in empty["topics"])

    async with SessionLocal() as session:
        await load(session, seed_rows())
        await session.commit()
    monkeypatch.setattr(retrieval, "MIN_SIMILARITY", 0.99)  # no section is close enough
    data = (await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)).json()
    assert data["grounded"] == "un"
    assert data["topics"][0]["based_on"][0]["url"].startswith("https://")


# ---------- Copyright ----------


async def test_reference_only_guides_never_leak_their_text(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await add(
        f"{CLIMATE_TEXT} {SECRET}.",
        title="Example MUN 2025 UNGA background guide",
        kind="conference",
        can_show_text=False,
        source_url="https://example-mun.org/unga-guide.pdf",
        committee_slug="unga",
    )
    copied = f"{SECRET}. India supports a regional fund."
    answer = topics([["S1"], ["S1"], [], []], why=copied)
    pack = {
        "background": f"Climate change displaces millions. {SECRET}.",
        "key_facts": [
            {"text": "Cyclones displace millions in South Asia.", "source": "S1"},
            {"text": SECRET, "source": "S1"},
        ],
        "country_position": "India backs planned relocation and finance.",
        "stakeholder_role": "An affected state and a regional power.",
        "past_un_action": [{"text": "The Human Rights Committee ruled on Teitiota in 2020.", "source": ""}],
        "blocs": ["AOSIS: wants a fund"],
        "questions_to_expect": ["Will India accept climate migrants?"],
        "questions_to_ask": ["Who should pay for relocation?"],
    }
    monkeypatch.setattr(
        guides_ai, "generate", fake_generate({"mun.caucus_topics": answer, "mun.research_pack": pack})
    )
    topics_out = await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)
    pack_out = await client.post("/v1/mun/research-pack", headers=headers, json=PREP)
    mine = await client.get("/v1/mun/research-packs", headers=headers)
    for response in (topics_out, pack_out, mine):
        assert response.status_code == 200, response.text
        assert "homelands are disappearing" not in response.text
    assert topics_out.json()["topics"][0]["why"] == "India supports a regional fund."
    assert topics_out.json()["topics"][0]["based_on"][0]["url"] == "https://example-mun.org/unga-guide.pdf"
    body = pack_out.json()
    assert [fact["text"] for fact in body["key_facts"]] == ["Cyclones displace millions in South Asia."]
    assert body["sources"] == [
        {
            "title": "Example MUN 2025 UNGA background guide",
            "url": "https://example-mun.org/unga-guide.pdf",
            "kind": "conference",
        }
    ]

    # A topic title copied from the guide is refused (the phone's own topics are used instead).
    answer["topics"][0]["title"] = SECRET[:110]
    monkeypatch.setattr(guides_ai, "generate", fake_generate({"mun.caucus_topics": answer}))
    assert (await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)).status_code == 503


# ---------- Students' own guides ----------


async def test_own_guide_is_private_steers_topics_and_is_deleted_with_the_account(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await add(CLIMATE_TEXT, title="Climate displacement explainer", source_url="https://example.org/climate")
    upload = await client.post(
        "/v1/mun/guides",
        headers=headers,
        files={"file": ("Pacific_MUN_UNGA.pdf", make_pdf(GUIDE_LINES), "application/pdf")},
        data={"committee": "UN General Assembly", "agenda": AGENDA},
    )
    assert upload.status_code == 201, upload.text
    guide = upload.json()
    assert guide["sections"] >= 1 and guide["title"] == "Pacific MUN UNGA" and guide["expires_at"]

    prompts: dict[str, str] = {}
    monkeypatch.setattr(
        guides_ai, "generate", fake_generate({"mun.caucus_topics": topics([["S1"], [], [], []])}, prompts)
    )
    with_guide = await client.post(
        "/v1/mun/caucus-topics", headers=headers, json={**PREP, "session_guide_id": guide["id"]}
    )
    assert with_guide.status_code == 200, with_guide.text
    assert "Tuvalu" in prompts["mun.caucus_topics"]
    first = with_guide.json()["topics"][0]["based_on"][0]
    assert first["guide_id"] == guide["id"] and first["url"] is None  # the student's own guide comes first

    await client.post("/v1/mun/caucus-topics", headers=headers, json=PREP)
    assert "Tuvalu" not in prompts["mun.caucus_topics"], "only the session that chose it uses the guide"

    other = auth(await signed_up_and_verified(client, "kabir@school.in"))
    stolen = await client.post(
        "/v1/mun/caucus-topics", headers=other, json={**PREP, "session_guide_id": guide["id"]}
    )
    assert stolen.status_code == 404
    assert (await client.get("/v1/mun/guides", headers=other)).json() == []
    async with SessionLocal() as session:
        hits = await retrieval.search(
            session, committee="UNGA", agenda=AGENDA, user_id=999, guide_id=uuid.UUID(guide["id"])
        )
    assert all(not hit.own for hit in hits)

    assert [item["id"] for item in (await client.get("/v1/mun/guides", headers=headers)).json()] == [
        guide["id"]
    ]
    deleted = await client.request("DELETE", "/v1/me", headers=headers, json={"password": PASSWORD})
    assert deleted.status_code == 204, deleted.text
    async with SessionLocal() as session:
        assert await session.scalar(select(func.count()).where(Guide.owner_user_id.is_not(None))) == 0


async def test_upload_refuses_non_pdfs_and_keeps_three(
    client: httpx.AsyncClient, headers: dict[str, str], fake_embeddings: list[str]
) -> None:
    bad = await client.post(
        "/v1/mun/guides", headers=headers, files={"file": ("notes.txt", b"hello" * 100, "text/plain")}
    )
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "not_pdf"
    for number in range(4):
        response = await client.post(
            "/v1/mun/guides",
            headers=headers,
            files={"file": (f"guide-{number}.pdf", make_pdf(GUIDE_LINES), "application/pdf")},
        )
        assert response.status_code == 201
    titles = [item["title"] for item in (await client.get("/v1/mun/guides", headers=headers)).json()]
    assert titles == ["guide 3", "guide 2", "guide 1"]


async def test_expired_own_guides_are_cleaned_up(fake_embeddings: list[str]) -> None:
    from app.jobs import clean_up

    await add(
        CLIMATE_TEXT,
        title="Old upload",
        kind="student",
        owner_user_id=7,
        expires_at=utcnow() - timedelta(days=1),
    )
    await add(CLIMATE_TEXT, title="Library guide")
    counts = await clean_up()
    assert counts["own_guides"] == 1
    async with SessionLocal() as session:
        assert list(await session.scalars(select(Guide.title))) == ["Library guide"]
        assert await session.scalar(select(func.count()).select_from(GuideSection)) == 1


# ---------- POIs ----------


async def test_pois_draw_on_guide_sections(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await add(CLIMATE_TEXT, title="Climate displacement explainer")
    prompts: dict[str, str] = {}
    point = {
        "country_code": "fr",
        "based_on": "a fund",
        "question": "Thank you, Chair. Who pays for the fund?",
    }
    monkeypatch.setattr(mun_ai, "generate", fake_generate({"mun.pois": {"points": [point]}}, prompts))
    body = {
        **PREP,
        "text": "India proposes a fund for climate displacement.",
        "analysis": {
            "arguments": ["A fund"],
            "proposals": [],
            "claims": [{"text": "A fund", "supported": False}],
            "mentioned_countries": [],
        },
        "opponents": [{"code": "fr", "name": "France", "stance": "ally", "position": ""}],
    }
    response = await client.post("/v1/mun/pois", headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert "Rising seas and stronger cyclones" in prompts["mun.pois"]


# ---------- Agenda helper ----------


async def test_agenda_suggest_and_tidy(
    client: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: dict[str, str] = {}
    options = {"options": [{"title": f"Agenda number {n}.", "why": "Live issue."} for n in (1, 2, 2, 3)]}
    tidy = {
        "agenda": "Imposing binding sanctions on states that emit the most",
        "outside_powers": True,
        "reason": "The GA can only recommend.",
    }
    monkeypatch.setattr(
        guides_ai,
        "generate",
        fake_generate({"mun.agenda_suggest": options, "mun.agenda_tidy": tidy}, prompts),
    )
    suggested = await client.post(
        "/v1/mun/agenda/suggest",
        headers=headers,
        json={"committee": "UN General Assembly", "country": "India"},
    )
    assert suggested.status_code == 200, suggested.text
    assert [item["title"] for item in suggested.json()["options"]] == [
        "Agenda number 1",
        "Agenda number 2",
        "Agenda number 3",
    ]

    tidied = await client.post(
        "/v1/mun/agenda/tidy",
        headers=headers,
        json={"committee": "UN General Assembly", "agenda": "impose sanctions on big emitters"},
    )
    assert tidied.json() == {
        "agenda": "Imposing binding sanctions on states that emit the most",
        "changed": True,
        "outside_powers": True,
        "reason": "The GA can only recommend.",
    }
    tidy.update(agenda="Impose sanctions on big emitters", outside_powers=False, reason="ignored")
    same = await client.post(
        "/v1/mun/agenda/tidy",
        headers=headers,
        json={"committee": "UN General Assembly", "agenda": "Impose sanctions on big emitters."},
    )
    assert same.json() == {
        "agenda": "Impose sanctions on big emitters",
        "changed": False,
        "outside_powers": False,
        "reason": None,
    }

    monkeypatch.setattr(guides_ai, "generate", fake_generate({}))
    assert (
        await client.post("/v1/mun/agenda/suggest", headers=headers, json={"committee": "UNGA"})
    ).status_code == 503


@pytest.mark.usefixtures("seeded")
async def test_agenda_suggest_offers_the_catalogue(
    client: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: dict[str, str] = {}
    options = {"options": [{"title": f"Agenda {n}", "why": "Live."} for n in range(3)]}
    monkeypatch.setattr(guides_ai, "generate", fake_generate({"mun.agenda_suggest": options}, prompts))
    await client.post(
        "/v1/mun/agenda/suggest",
        headers=headers,
        json={"committee": "UN General Assembly", "committee_slug": "unga"},
    )
    assert "Agendas this committee has used" in prompts["mun.agenda_suggest"]


# ---------- Research pack ----------


PACK = {
    "background": "Climate change forces people from their homes.",
    "key_facts": [
        {"text": "The Americas recorded 14.5 million internal displacements in 2024.", "source": "S2"},
        {"text": "Kiribati is a low-lying state.", "source": ""},
    ],
    "country_position": "India supports adaptation finance.",
    "stakeholder_role": "An affected state with long coasts.",
    "past_un_action": [{"text": "The Human Rights Committee decided Teitiota in 2020.", "source": "S1"}],
    "blocs": ["AOSIS: relocation and finance", "G77: finance first"],
    "questions_to_expect": ["Will India host climate migrants?"],
    "questions_to_ask": ["Who funds relocation?"],
}


async def test_research_pack_is_cached_saved_and_summarised(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    fake_embeddings: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with SessionLocal() as session:
        await load(session, seed_rows())
        await session.commit()
    calls: list[str] = []

    def pack() -> dict[str, Any]:
        calls.append("pack")
        return PACK

    prompts: dict[str, str] = {}
    summary = {
        "background": "Climate maatram makkalai veetai vittu povatharku kaaranam.",
        "key_facts": ["Americas-la 14.5 million."],
    }
    monkeypatch.setattr(
        guides_ai,
        "generate",
        fake_generate({"mun.research_pack": pack, "mun.research_summary": summary}, prompts),
    )
    first = await client.post("/v1/mun/research-pack", headers=headers, json=PREP)
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["cached"] is False and data["summary_language"] is None
    urls = {source["url"] for source in data["sources"]}
    library = {row["source_url"] for row in seed_rows()}
    assert urls and urls <= library, "every link comes from the library"
    fact = data["key_facts"][0]
    assert data["sources"][fact["source"]]["url"] in library
    assert data["key_facts"][1]["source"] is None

    # Same committee, agenda and country (different spacing and case): served from the cache.
    again = await client.post(
        "/v1/mun/research-pack", headers=headers, json={**PREP, "agenda": f"  {AGENDA.upper()} "}
    )
    assert again.json()["cached"] is True and again.json()["id"] == data["id"] and calls == ["pack"]

    mine = (await client.get("/v1/mun/research-packs", headers=headers)).json()
    assert [item["id"] for item in mine] == [data["id"]] and mine[0]["sources"] == data["sources"]

    # English students get the English text back; Tamil students get a summary made once, then kept.
    english = await client.post(f"/v1/mun/research-packs/{data['id']}/summary", headers=headers)
    assert english.json()["language"] == "en" and english.json()["background"] == PACK["background"]
    await set_language(client, headers, "ta_latn")
    for _ in range(2):
        tamil = await client.post(f"/v1/mun/research-packs/{data['id']}/summary", headers=headers)
        assert tamil.json() == {"language": "ta_latn", **summary}
    assert (await client.get("/v1/mun/research-packs", headers=headers)).json()[0][
        "summary_language"
    ] == "ta_latn"

    # Older than 30 days: written again, in place (so "My research" keeps pointing at it).
    async with SessionLocal() as session:
        await session.execute(update(ResearchPack).values(generated_at=utcnow() - timedelta(days=31)))
        await session.commit()
    stale = (await client.post("/v1/mun/research-pack", headers=headers, json=PREP)).json()
    assert stale["cached"] is False and stale["id"] == data["id"] and calls == ["pack", "pack"]

    # Another student can't read this student's summary by id until they open the pack themselves.
    other = auth(await signed_up_and_verified(client, "kabir@school.in"))
    assert (
        await client.post(f"/v1/mun/research-packs/{data['id']}/summary", headers=other)
    ).status_code == 404
    assert (await client.delete(f"/v1/mun/research-packs/{data['id']}", headers=headers)).status_code == 204
    assert (await client.get("/v1/mun/research-packs", headers=headers)).json() == []


async def test_research_pack_falls_back_cleanly(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    response = await client.post("/v1/mun/research-pack", headers=headers, json=PREP)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "ai_unavailable"


# ---------- Embeddings helper ----------


async def test_embed_logs_usage_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        embeddings,
        "get_settings",
        lambda: type("S", (), {"gemini_api_key": "x", "gemini_embedding_model": "gemini-embedding-001"})(),
    )
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(500, text="busy")
        count = len(json.loads(request.content)["requests"])
        return httpx.Response(200, json={"embeddings": [{"values": [0.1] * 768} for _ in range(count)]})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        embeddings.httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handler), **kwargs),
    )
    vectors = await embeddings.embed(["a" * 400, "b"], purpose="document", feature="guides.embed")
    assert len(vectors) == 2 and len(vectors[0]) == 768
    async with SessionLocal() as session:
        rows = list(
            await session.scalars(
                select(AiCall).where(AiCall.feature == "guides.embed").order_by(AiCall.created_at)
            )
        )
    assert [row.ok for row in rows] == [False, True]
    assert rows[1].input_tokens == 101 and rows[1].model == "gemini-embedding-001"


# ---------- Admin ----------


async def test_admin_adds_tags_embeds_and_removes_guides(
    admin_client: Any, fake_embeddings: list[str]
) -> None:
    admin = await admin_client("content_manager")
    created = await admin.post(
        "/admin/api/guides",
        json={
            "title": "SYM UNGA study guide",
            "kind": "sym",
            "committee": "UN General Assembly",
            "committee_slug": "UNGA",
            "agenda": AGENDA,
            "tags": ["Climate", "climate", "displacement"],
            "text": CLIMATE_TEXT,
        },
    )
    assert created.status_code == 201, created.text
    guide = created.json()
    assert (guide["can_show_text"], guide["committee_slug"], guide["tags"], guide["embedded"]) == (
        True,
        "unga",
        ["climate", "displacement"],
        guide["sections"],
    )

    uploaded = await admin.post(
        "/admin/api/guides/upload",
        files={"file": ("guide.pdf", make_pdf(GUIDE_LINES), "application/pdf")},
        data={
            "meta": json.dumps(
                {
                    "title": "Pacific MUN background guide",
                    "kind": "conference",
                    "source_url": "https://example-mun.org/g.pdf",
                }
            )
        },
    )
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["can_show_text"] is False, "conference guides are reference-only by default"

    detail = (await admin.get(f"/admin/api/guides/{uploaded.json()['id']}")).json()
    assert "Tuvalu" in " ".join(section["text"] for section in detail["section_list"])
    patched = await admin.patch(f"/admin/api/guides/{guide['id']}", json={"tags": ["oceans"], "year": 2026})
    assert patched.json()["tags"] == ["oceans"] and patched.json()["year"] == 2026
    assert (await admin.post(f"/admin/api/guides/{guide['id']}/embed")).json() == {
        "embedded": 0,
        "missing": 0,
    }

    # Students' private uploads never show up here.
    await add(
        CLIMATE_TEXT,
        title="A student's guide",
        kind="student",
        owner_user_id=1,
        expires_at=utcnow() + timedelta(days=1),
    )
    listed = (await admin.get("/admin/api/guides")).json()
    assert {item["title"] for item in listed} == {"SYM UNGA study guide", "Pacific MUN background guide"}

    assert (await admin.delete(f"/admin/api/guides/{guide['id']}")).status_code == 204
    async with SessionLocal() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(GuideSection)
                .where(GuideSection.guide_id == uuid.UUID(guide["id"]))
            )
            == 0
        )

    analyst = await admin_client("analyst")
    assert (await analyst.get("/admin/api/guides")).status_code == 200
    assert (
        await analyst.post("/admin/api/guides", json={"title": "Nope", "kind": "un", "excerpt": "x"})
    ).status_code == 403
