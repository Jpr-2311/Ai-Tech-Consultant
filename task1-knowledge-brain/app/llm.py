"""Model router: the ONE place in Task 1 that talks to an LLM.

Why: the brief wants Claude at the center, but while developing we use a free
Gemini key. Every call goes through `complete()`, so switching is one env
variable (LLM_PROVIDER=gemini|claude|nvidia). It also records latency and token
usage for every call, which the evals need for cost and speed numbers.
"""
from __future__ import annotations

import asyncio
import base64
import os
import time
from dataclasses import dataclass

import httpx

RETRY_STATUS = {429, 500, 502, 503, 529}
MAX_ATTEMPTS = 4


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None
    attempts: int


class LLMError(RuntimeError):
    pass


async def _post_with_retry(client: httpx.AsyncClient, url: str, **kw) -> tuple[httpx.Response, int]:
    """POST, retrying temporary errors with exponential backoff (1s, 2s, 4s)."""
    last: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = await client.post(url, **kw)
            if resp.status_code not in RETRY_STATUS:
                return resp, attempt
            last = LLMError(f"HTTP {resp.status_code}")
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = exc
        if attempt < MAX_ATTEMPTS:
            await asyncio.sleep(2 ** (attempt - 1))
    raise LLMError(f"LLM call failed after {MAX_ATTEMPTS} attempts: {last}")


async def _gemini(prompt: str, system: str | None, model: str, client: httpx.AsyncClient):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise LLMError("GEMINI_API_KEY is not set (see .env.example)")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    resp, attempts = await _post_with_retry(client, url, json=body, headers={"x-goog-api-key": key})
    if resp.status_code != 200:
        raise LLMError(f"Gemini error {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as exc:
        raise LLMError(f"Unexpected Gemini response: {str(data)[:300]}") from exc
    usage = data.get("usageMetadata", {})
    return text, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"), attempts


async def _claude(prompt: str, system: str | None, model: str, client: httpx.AsyncClient):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise LLMError("ANTHROPIC_API_KEY is not set (see .env.example)")
    body: dict = {"model": model, "max_tokens": 1500,
                  "messages": [{"role": "user", "content": prompt}]}
    if system:
        body["system"] = system
    resp, attempts = await _post_with_retry(
        client, "https://api.anthropic.com/v1/messages", json=body,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
    )
    if resp.status_code != 200:
        raise LLMError(f"Claude error {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    usage = data.get("usage", {})
    return text, usage.get("input_tokens"), usage.get("output_tokens"), attempts


async def _nvidia(prompt: str, system: str | None, model: str, client: httpx.AsyncClient):
    key = os.environ.get("NVIDIA_API_KEY")
    if not key:
        raise LLMError("NVIDIA_API_KEY is not set (put it in .env)")
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    resp, attempts = await _post_with_retry(
        client, "https://integrate.api.nvidia.com/v1/chat/completions",
        json={"model": model, "max_tokens": 1500, "temperature": 0.2, "messages": messages},
        headers={"Authorization": f"Bearer {key}"})
    if resp.status_code != 200:
        raise LLMError(f"NVIDIA error {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        text = data["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError) as exc:
        raise LLMError(f"Unexpected NVIDIA response: {str(data)[:300]}") from exc
    usage = data.get("usage", {})
    return text, usage.get("prompt_tokens"), usage.get("completion_tokens"), attempts


async def complete(prompt: str, system: str | None = None, *, provider: str | None = None,
                   model: str | None = None, timeout: float = 60.0) -> LLMResult:
    """Run one prompt through the chosen provider and return text plus metrics."""
    provider = (provider or os.environ.get("LLM_PROVIDER", "gemini")).lower()
    start = time.perf_counter()
    async with httpx.AsyncClient(timeout=max(timeout, 240.0) if provider == "nvidia" else timeout) as client:
        if provider == "gemini":
            model = model or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
            out = await _gemini(prompt, system, model, client)
        elif provider == "claude":
            model = model or os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
            out = await _claude(prompt, system, model, client)
        elif provider == "nvidia":
            model = model or os.environ.get("NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
            out = await _nvidia(prompt, system, model, client)
        else:
            raise LLMError(f"Unknown LLM_PROVIDER '{provider}' (use gemini, claude or nvidia)")
    text, in_tok, out_tok, attempts = out
    return LLMResult(text, provider, model, int((time.perf_counter() - start) * 1000),
                     in_tok, out_tok, attempts)


async def _gemini_vision(prompt, image: bytes, mime: str, system, model, client):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise LLMError("GEMINI_API_KEY is not set (see .env.example)")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts = [{"inlineData": {"mimeType": mime, "data": base64.b64encode(image).decode()}},
             {"text": prompt}]
    body: dict = {"contents": [{"role": "user", "parts": parts}]}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    resp, attempts = await _post_with_retry(client, url, json=body, headers={"x-goog-api-key": key})
    if resp.status_code != 200:
        raise LLMError(f"Gemini error {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as exc:
        raise LLMError(f"Unexpected Gemini response: {str(data)[:300]}") from exc
    usage = data.get("usageMetadata", {})
    return text, usage.get("promptTokenCount"), usage.get("candidatesTokenCount"), attempts


async def _claude_vision(prompt, image: bytes, mime: str, system, model, client):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise LLMError("ANTHROPIC_API_KEY is not set (see .env.example)")
    content = [{"type": "image", "source": {"type": "base64", "media_type": mime,
                                            "data": base64.b64encode(image).decode()}},
               {"type": "text", "text": prompt}]
    body: dict = {"model": model, "max_tokens": 600, "messages": [{"role": "user", "content": content}]}
    if system:
        body["system"] = system
    resp, attempts = await _post_with_retry(
        client, "https://api.anthropic.com/v1/messages", json=body,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    if resp.status_code != 200:
        raise LLMError(f"Claude error {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    usage = data.get("usage", {})
    return text, usage.get("input_tokens"), usage.get("output_tokens"), attempts


async def complete_vision(prompt: str, image: bytes, mime: str, system: str | None = None, *,
                          provider: str | None = None, model: str | None = None,
                          timeout: float = 90.0) -> LLMResult:
    """Like complete(), but the model also looks at one image."""
    provider = (provider or os.environ.get("VISION_PROVIDER") or os.environ.get("LLM_PROVIDER", "gemini")).lower()
    start = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout) as client:
        if provider == "gemini":
            model = model or os.environ.get("VISION_MODEL") or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
            out = await _gemini_vision(prompt, image, mime, system, model, client)
        elif provider == "claude":
            model = model or os.environ.get("VISION_MODEL") or os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
            out = await _claude_vision(prompt, image, mime, system, model, client)
        else:
            raise LLMError(f"Unknown provider '{provider}' (use gemini or claude)")
    text, in_tok, out_tok, attempts = out
    return LLMResult(text, provider, model, int((time.perf_counter() - start) * 1000),
                     in_tok, out_tok, attempts)
