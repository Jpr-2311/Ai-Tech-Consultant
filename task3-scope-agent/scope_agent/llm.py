"""The ONE place in Task 3 that talks to a model.

Each agent asks for a model by name ("analyst", "estimator", ...), so the model for each decision can be
changed (and compared in the evals) with one setting: SCOPE_MODELS="analyst=claude:claude-haiku-5-5,default=gemini:...".
Every call records time and tokens so the evals can report speed and cost.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .config import Settings

RETRY_STATUS = {429, 500, 502, 503, 529}
MAX_ATTEMPTS = 5
T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


class LLMOutputError(LLMError):
    pass


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    latency_ms: int
    input_tokens: int | None
    output_tokens: int | None


class LLM(Protocol):
    def complete(self, agent: str, system: str, prompt: str, max_tokens: int = 3000) -> LLMResult: ...


@dataclass
class Usage:
    """Running totals for one pipeline run, per agent."""
    calls: dict[str, int] = field(default_factory=dict)
    input_tokens: dict[str, int] = field(default_factory=dict)
    output_tokens: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0
    models: dict[str, str] = field(default_factory=dict)

    def add(self, agent: str, r: LLMResult) -> None:
        self.calls[agent] = self.calls.get(agent, 0) + 1
        self.input_tokens[agent] = self.input_tokens.get(agent, 0) + (r.input_tokens or 0)
        self.output_tokens[agent] = self.output_tokens.get(agent, 0) + (r.output_tokens or 0)
        self.latency_ms += r.latency_ms
        self.models[agent] = f"{r.provider}:{r.model}"

    def cost_usd(self, prices: dict[str, dict[str, float]]) -> float | None:
        total = 0.0
        for agent, spec in self.models.items():
            model = spec.split(":", 1)[1]
            p = prices.get(model)
            if p is None:
                return None
            total += (self.input_tokens.get(agent, 0) * p["input"] + self.output_tokens.get(agent, 0) * p["output"]) / 1e6
        return total


def _post(client: httpx.Client, url: str, sleep: Callable[[float], None], **kw) -> httpx.Response:
    last = "unknown"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait = 0.0
        try:
            resp = client.post(url, **kw)
            if resp.status_code not in RETRY_STATUS:
                return resp
            last = f"HTTP {resp.status_code}"
            retry_after = float(resp.headers.get("retry-after", 0) or 0)
            wait = max(retry_after, 10.0 * attempt) if resp.status_code == 429 else 2.0 ** (attempt - 1)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last = str(exc) or type(exc).__name__
            wait = 2.0 ** (attempt - 1)
        if attempt < MAX_ATTEMPTS:
            sleep(min(wait, 60.0))
    raise LLMError(f"LLM call failed after {MAX_ATTEMPTS} attempts: {last}")


class Router:
    """Real model calls. `agent` picks the provider and model through Settings."""

    def __init__(self, settings: Settings, sleep: Callable[[float], None] = time.sleep):
        self.s = settings
        self.sleep = sleep

    def complete(self, agent: str, system: str, prompt: str, max_tokens: int = 3000) -> LLMResult:
        provider, model = self.s.model_for(agent)
        start = time.perf_counter()
        with httpx.Client(timeout=300.0 if provider == "nvidia" else 90.0) as client:   # the big hosted models can take minutes
            if provider == "gemini":
                key = os.environ.get("GEMINI_API_KEY")
                if not key:
                    raise LLMError("GEMINI_API_KEY is not set (see .env.example)")
                # +4096: thinking models spend part of the limit on hidden reasoning
                body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "systemInstruction": {"parts": [{"text": system}]},
                        "generationConfig": {"maxOutputTokens": max_tokens + 4096, "temperature": 0.2}}
                resp = _post(client, f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                             self.sleep, json=body, headers={"x-goog-api-key": key})
                if resp.status_code != 200:
                    raise LLMError(f"Gemini error {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                try:
                    text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
                except (KeyError, IndexError) as exc:
                    raise LLMError(f"Unexpected Gemini response: {str(data)[:300]}") from exc
                u = data.get("usageMetadata", {})
                tin, tout = u.get("promptTokenCount"), (u.get("candidatesTokenCount") or 0) + (u.get("thoughtsTokenCount") or 0)
            elif provider == "claude":
                key = os.environ.get("ANTHROPIC_API_KEY")
                if not key:
                    raise LLMError("ANTHROPIC_API_KEY is not set (see .env.example)")
                resp = _post(client, "https://api.anthropic.com/v1/messages", self.sleep,
                             json={"model": model, "max_tokens": max_tokens, "system": system, "temperature": 0.2,
                                   "messages": [{"role": "user", "content": prompt}]},
                             headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
                if resp.status_code != 200:
                    raise LLMError(f"Claude error {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
                u = data.get("usage", {})
                tin, tout = u.get("input_tokens"), u.get("output_tokens")
            elif provider == "nvidia":
                key = os.environ.get("NVIDIA_API_KEY")
                if not key:
                    raise LLMError("NVIDIA_API_KEY is not set (put it in .env)")
                resp = _post(client, "https://integrate.api.nvidia.com/v1/chat/completions", self.sleep,
                             json={"model": model, "max_tokens": max_tokens, "temperature": 0.2,
                                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]},
                             headers={"Authorization": f"Bearer {key}"})
                if resp.status_code != 200:
                    raise LLMError(f"NVIDIA error {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                try:
                    text = data["choices"][0]["message"].get("content") or ""
                except (KeyError, IndexError) as exc:
                    raise LLMError(f"Unexpected NVIDIA response: {str(data)[:300]}") from exc
                u = data.get("usage", {})
                tin, tout = u.get("prompt_tokens"), u.get("completion_tokens")
            else:
                raise LLMError(f"Unknown provider '{provider}' (use gemini, claude or nvidia)")
        return LLMResult(text, provider, model, int((time.perf_counter() - start) * 1000), tin, tout)


def extract_json(text: str) -> object:
    """Pull the first JSON value out of a reply, tolerating code fences and chatter."""
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = t.find(opener), t.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise LLMOutputError(f"no JSON found in model reply: {text[:200]!r}")


def _why(err: Exception) -> str:
    """Short, readable reason: which fields failed (pydantic) or the parse error."""
    if isinstance(err, ValidationError):
        return "; ".join(f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in err.errors()[:4])
    return str(err)[:300]


def call_json(llm: LLM, usage: Usage, agent: str, system: str, prompt: str, schema: type[T], max_tokens: int = 3000) -> T:
    """Ask for JSON and validate it. If the reply is unusable, show the model its mistake once."""
    r = llm.complete(agent, system, prompt, max_tokens)
    usage.add(agent, r)
    try:
        return schema.model_validate(extract_json(r.text))
    except (LLMOutputError, ValidationError) as first:
        fix = (f"{prompt}\n\nYour previous reply could not be used: {str(first)[:600]}\n"
               f"Reply again with ONE valid JSON object only.")
        r2 = llm.complete(agent, system, fix, max_tokens)
        usage.add(agent, r2)
        try:
            return schema.model_validate(extract_json(r2.text))
        except (LLMOutputError, ValidationError) as second:
            raise LLMOutputError(f"{agent}: model gave unusable output twice: {_why(second)} | reply started: {r2.text[:150]!r} ... ended: {r2.text[-100:]!r}") from second
