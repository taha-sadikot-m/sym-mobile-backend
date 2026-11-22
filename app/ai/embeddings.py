"""Search embeddings from Gemini, for the study-guide library (app.modules.guides).

`embed()` turns texts into 768-number vectors: "document" for guide sections when they are stored, "query"
for what we search with (committee + agenda). Every request is logged to `mobile.ai_calls` like the other
AI calls; Gemini doesn't report token counts for embeddings, so the log estimates them (about 4 characters
a token), which is what the cost view needs. Raises `AiUnavailable` when there's no key or the service
fails twice; callers then fall back to keyword search.
"""

import logging
import time
from typing import Any, Literal

import httpx

from app.ai.gemini import AiUnavailable
from app.ai.usage import record
from app.core.config import get_settings

log = logging.getLogger("sym.ai")

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
DIMENSIONS = 768
BATCH = 100  # Gemini's limit per batch request
MAX_CHARS = 6000  # well under the model's 2,048-token input limit
TIMEOUT_SECONDS = 30

Purpose = Literal["document", "query"]
TASKS: dict[Purpose, str] = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}


def estimate_tokens(texts: list[str]) -> int:
    return sum(max(1, len(text) // 4) for text in texts)


async def _batch(
    client: httpx.AsyncClient, texts: list[str], purpose: Purpose, feature: str, user_id: int | None
) -> list[list[float]]:
    settings = get_settings()
    model = settings.gemini_embedding_model
    body = {
        "requests": [
            {
                "model": f"models/{model}",
                "content": {"parts": [{"text": text[:MAX_CHARS]}]},
                "taskType": TASKS[purpose],
                "outputDimensionality": DIMENSIONS,
            }
            for text in texts
        ]
    }
    last_error = "unknown"
    for attempt in (1, 2):
        started = time.perf_counter()
        try:
            response = await client.post(
                ENDPOINT.format(model=model), headers={"x-goog-api-key": settings.gemini_api_key}, json=body
            )
            if response.status_code >= 400:
                raise AiUnavailable(f"HTTP {response.status_code}: {response.text[:200]}")
            data: dict[str, Any] = response.json()
            vectors = [[float(value) for value in item["values"]] for item in data["embeddings"]]
            if len(vectors) != len(texts) or any(len(vector) != DIMENSIONS for vector in vectors):
                raise AiUnavailable("Embeddings didn't match the request")
            await record(
                provider="gemini",
                feature=feature,
                model=model,
                user_id=user_id,
                input_tokens=estimate_tokens(texts),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return vectors
        except (httpx.HTTPError, AiUnavailable, KeyError, TypeError, ValueError) as error:
            last_error = f"{type(error).__name__}: {str(error)[:200]}"
            log.warning("Gemini embeddings %s attempt %s failed: %s", feature, attempt, last_error)
            await record(
                provider="gemini",
                feature=feature,
                model=model,
                user_id=user_id,
                latency_ms=int((time.perf_counter() - started) * 1000),
                ok=False,
                error=last_error[:300],
            )
    raise AiUnavailable(last_error)


async def embed(
    texts: list[str], *, purpose: Purpose, feature: str, user_id: int | None = None
) -> list[list[float]]:
    """One vector per text, in order. Sent in batches of 100."""
    if not texts:
        return []
    if not get_settings().gemini_api_key:
        raise AiUnavailable("No Gemini key configured")
    vectors: list[list[float]] = []
    async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
        for start in range(0, len(texts), BATCH):
            vectors += await _batch(client, texts[start : start + BATCH], purpose, feature, user_id)
    return vectors
