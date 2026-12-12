"""A scripted model and a fake knowledge base, so the whole team can be tested without any API."""
from __future__ import annotations

import json
from typing import Callable

import httpx

from scope_agent.config import Settings
from scope_agent.kb import KbClient
from scope_agent.llm import LLMResult
from scope_agent.pipeline import Deps


class ScriptedLLM:
    """Maps an agent name to a function(prompt) -> reply text (dict/list are turned into JSON)."""

    def __init__(self, **handlers: Callable[[str], object]):
        self.handlers = handlers
        self.calls: list[tuple[str, str]] = []

    def complete(self, agent: str, system: str, prompt: str, max_tokens: int = 3000) -> LLMResult:
        self.calls.append((agent, prompt))
        out = self.handlers[agent](prompt)
        text = out if isinstance(out, str) else json.dumps(out)
        return LLMResult(text, "fake", "fake-1", 5, 100, 50)

    def count(self, agent: str) -> int:
        return sum(1 for a, _ in self.calls if a == agent)


def fake_kb(answers: dict[str, dict] | None = None, default: dict | None = None) -> KbClient:
    """`answers` maps a phrase to a /query response; anything unmatched gets `default` (insufficient evidence)."""
    default = default or {"status": "insufficient_evidence", "answer": "", "sources": [], "needs_human": True, "escalation_id": 7}

    def handler(request: httpx.Request) -> httpx.Response:
        q = json.loads(request.content)["question"].lower()
        for phrase, resp in (answers or {}).items():
            if phrase.lower() in q:
                return httpx.Response(200, json=resp)
        return httpx.Response(200, json=default)

    return KbClient("http://kb.test", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)


def answered(text: str, url: str = "https://support.brilliantdirectors.test/a/1") -> dict:
    return {"status": "answered", "answer": text, "sources": [{"n": 1, "title": "t", "url": url, "section": "s", "relevance": 1.0}],
            "needs_human": False, "escalation_id": None}


def deps(llm: ScriptedLLM, kb: KbClient | None = None, **settings) -> Deps:
    s = Settings()
    for k, v in settings.items():
        setattr(s, k, v)
    return Deps(llm, kb or fake_kb(), s)
