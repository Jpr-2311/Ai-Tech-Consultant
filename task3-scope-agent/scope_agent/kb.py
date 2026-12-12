"""Client for Task 1's HTTP API. Task 3 never imports Task 1's code; it only calls the API."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import httpx


class KbUnavailable(RuntimeError):
    pass


@dataclass
class KbAnswer:
    status: str                       # answered | insufficient_evidence | error
    answer: str = ""
    sources: list[dict] = field(default_factory=list)
    needs_human: bool = False
    escalation_id: int | None = None


class KbClient:
    def __init__(self, base_url: str, api_key: str | None = None, *, client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep, attempts: int = 3):
        self.base = base_url.rstrip("/")
        self.headers = {"X-API-Key": api_key} if api_key else {}
        self.client = client or httpx.Client(timeout=60.0)
        self.sleep = sleep
        self.attempts = attempts

    def ask(self, question: str, context: str | None = None, request_id: str | None = None) -> KbAnswer:
        body: dict = {"question": question[:1000], "escalate": True}
        if context:
            body["context"] = context[:2000]
        headers = dict(self.headers)
        if request_id:
            headers["X-Request-ID"] = request_id
        last = "unknown"
        for attempt in range(1, self.attempts + 1):
            try:
                r = self.client.post(f"{self.base}/query", json=body, headers=headers)
                if r.status_code in (429, 500, 502, 503):
                    last = f"HTTP {r.status_code}"
                elif r.status_code != 200:
                    raise KbUnavailable(f"knowledge base answered HTTP {r.status_code}: {r.text[:200]}")
                else:
                    d = r.json()
                    return KbAnswer(status=d["status"], answer=d.get("answer", ""), sources=d.get("sources", []),
                                    needs_human=bool(d.get("needs_human")), escalation_id=d.get("escalation_id"))
            except (httpx.TransportError, httpx.TimeoutException) as exc:
                last = str(exc) or type(exc).__name__
            if attempt < self.attempts:
                self.sleep(2.0 ** attempt)
        raise KbUnavailable(f"knowledge base unreachable after {self.attempts} attempts: {last}")
