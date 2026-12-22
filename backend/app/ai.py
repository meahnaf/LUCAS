import logging
import os

import httpx
from openai import AsyncAzureOpenAI, AzureOpenAI

from .config import required

logger = logging.getLogger(__name__)
EMBEDDING_DIMENSIONS = 1536


def embedding_client(*, asynchronous: bool = False):
    client = AsyncAzureOpenAI if asynchronous else AzureOpenAI
    return client(
        azure_endpoint=required("AZURE_OPENAI_ENDPOINT"),
        api_key=required("AZURE_OPENAI_API_KEY"),
        api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"),
        timeout=20,
        max_retries=1,
    )


def embedding_vectors(response, expected: int = 1) -> list[list[float]]:
    # Validate each batch before concatenation so no missing or duplicate index
    # can associate a vector with the wrong source passage.
    items = sorted(response.data, key=lambda item: item.index)
    if len(items) != expected or any(item.index != i for i, item in enumerate(items)):
        raise ValueError("Unexpected embedding response indices")
    vectors = [item.embedding for item in items]
    if any(len(vector) != EMBEDDING_DIMENSIONS for vector in vectors):
        raise ValueError(f"The embeddings deployment must return {EMBEDDING_DIMENSIONS}-dimension vectors")
    return vectors


async def rerank(client: httpx.AsyncClient, api_key: str | None, query: str, rows: list[dict]) -> list[dict]:
    if api_key and rows:
        try:
            response = await client.post(
                "https://api.cohere.com/v2/rerank",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": "rerank-english-v3.0",
                    "query": query,
                    "documents": [row["document"] for row in rows],
                    "top_n": 15,
                },
            )
            response.raise_for_status()
            indices = [result["index"] for result in response.json()["results"]]
            if (
                not indices
                or any(i < 0 or i >= len(rows) for i in indices)
                or len(set(indices)) != len(indices)
            ):
                raise ValueError("Invalid reranking result")
            return [rows[i] for i in indices[:15]]
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            logger.warning("Reranking unavailable (%s), using vector results", type(exc).__name__)
    return rows[:15]
