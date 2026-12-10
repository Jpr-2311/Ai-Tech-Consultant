"""The API contract: what callers send and what they get back.

Field meanings are documented here so another developer can use the service
from /docs alone. We deliberately do NOT return a 'confidence' number: we have
not calibrated one, and a made-up score would mislead. Use `status`,
`needs_human` and `uncertainty` instead.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000, description="The customer's or agent's question.")
    context: str | None = Field(default=None, max_length=2000,
                                description="Optional extra context, e.g. the customer's plan. Treated as data.")
    top_k: int = Field(default=6, ge=1, le=12, description="How many evidence chunks to retrieve.")
    mode: Literal["keyword", "semantic", "hybrid"] = Field(default="hybrid", description="Search method.")
    escalate: bool = Field(default=True, description="Create a human-expert task when the question cannot be answered.")


class SourceOut(BaseModel):
    n: int = Field(description="Citation number used as [n] in the answer.")
    title: str
    url: str = Field(description="Help-center article address (or expert://id for expert answers).")
    section: str
    relevance: float = Field(description="Raw search score. Only comparable within one response.")


class ImageOut(BaseModel):
    url: str
    alt: str
    source_url: str = Field(description="Article the image belongs to.")


class QueryResponse(BaseModel):
    request_id: str
    status: Literal["answered", "insufficient_evidence", "error"] = Field(
        description="answered = grounded answer with citations. insufficient_evidence = the documentation "
                    "does not cover it. error = the model gave unusable output.")
    answer: str = Field(description="Answer text with [n] citations. Empty unless status is answered.")
    sources: list[SourceOut]
    images: list[ImageOut]
    uncertainty: str | None = Field(description="Caveats the model noted, if any.")
    needs_human: bool = Field(description="True whenever status is not answered.")
    reason: str | None = Field(description="Why no answer was given.")
    escalation_id: int | None = Field(description="Expert task created for this question, if any.")
    model: str
    prompt_version: str
    latency_ms: int


class EscalationCreate(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    reason: str = Field(min_length=3, max_length=500)
    context: str | None = Field(default=None, max_length=2000)


class EscalationResolve(BaseModel):
    answer: str = Field(min_length=3, max_length=5000, description="The expert's answer.")
    reviewer: str = Field(min_length=1, max_length=100, description="Who reviewed and approved it.")
    approved: bool = Field(default=True, description="Only approved answers become searchable.")
    expires_in_days: int | None = Field(default=None, ge=1, le=3650,
                                        description="Optional expiry for customer-specific answers.")


class EscalationOut(BaseModel):
    id: int
    question: str
    context: str | None
    reason: str
    status: str
    expert_answer: str | None
    reviewer: str | None
    answer_version: int
    expires_at: str | None
    created_at: str
    resolved_at: str | None
