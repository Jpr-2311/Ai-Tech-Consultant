"""Turn text into vectors (embeddings) so we can search by meaning.

Anthropic has no embeddings API, so we use Google's free Gemini embeddings.
The Embedder interface is tiny, so another model can be swapped in and
compared in the evals.
"""
from __future__ import annotations

import asyncio
import math
import os
from typing import Protocol

import httpx

from app.llm import LLMError, _post_with_retry


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str], is_query: bool = False) -> list[list[float]]: ...


def normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


class GeminiEmbedder:
    def __init__(self, model: str | None = None, dim: int = 768,
                 client: httpx.AsyncClient | None = None):
        self.model = model or os.environ.get("EMBEDDING_MODEL", "gemini-embedding-001")
        self.dim = dim
        self._client = client

    async def embed(self, texts: list[str], is_query: bool = False) -> list[list[float]]:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY is not set (see .env.example)")
        task = "RETRIEVAL_QUERY" if is_query else "RETRIEVAL_DOCUMENT"
        body = {"requests": [{
            "model": f"models/{self.model}",
            "content": {"parts": [{"text": t}]},
            "taskType": task,
            "outputDimensionality": self.dim,
        } for t in texts]}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:batchEmbedContents"
        client = self._client or httpx.AsyncClient(timeout=60.0)
        try:
            resp, _ = await _post_with_retry(client, url, json=body,
                                             headers={"x-goog-api-key": key})
        finally:
            if self._client is None:
                await client.aclose()
        if resp.status_code != 200:
            raise LLMError(f"Embedding error {resp.status_code}: {resp.text[:300]}")
        data = resp.json().get("embeddings", [])
        if len(data) != len(texts):
            raise LLMError(f"Expected {len(texts)} embeddings, got {len(data)}")
        # Shortened vectors are not unit length, so normalise before cosine search.
        return [normalize(e["values"]) for e in data]


class LocalEmbedder:
    """Free embeddings that run on this computer (no key, no daily limit).

    Uses fastembed (ONNX, no PyTorch). The model (~130 MB) downloads once on
    first use. BGE models want a special prefix on *questions*, which
    fastembed's query_embed() adds for us.
    """

    def __init__(self, model: str = "BAAI/bge-small-en-v1.5", engine=None):
        self.model = model
        self._engine = engine  # injectable so tests need no download

    def _load(self):
        if self._engine is None:
            from fastembed import TextEmbedding
            self._engine = TextEmbedding(model_name=self.model)
        return self._engine

    def _run(self, texts: list[str], is_query: bool) -> list[list[float]]:
        engine = self._load()
        vectors = engine.query_embed(texts) if is_query else engine.embed(texts)
        return [normalize([float(x) for x in v]) for v in vectors]

    async def embed(self, texts: list[str], is_query: bool = False) -> list[list[float]]:
        return await asyncio.to_thread(self._run, texts, is_query)


def make_embedder(provider: str | None = None) -> Embedder:
    """Pick the embedding model from EMBEDDING_PROVIDER (local | gemini)."""
    provider = (provider or os.environ.get("EMBEDDING_PROVIDER", "local")).lower()
    if provider == "gemini":
        return GeminiEmbedder()
    if provider == "local":
        return LocalEmbedder(os.environ.get("LOCAL_EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5"))
    raise ValueError(f"Unknown EMBEDDING_PROVIDER '{provider}' (use local or gemini)")
