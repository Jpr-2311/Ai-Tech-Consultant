"""Data shapes shared by every agent. Everything an agent hands to the next one is validated against these."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# What the CLIENT finally decided about a request, as of the end of the meeting.
ReqStatus = Literal[
    "active",        # wants it in this project
    "out_of_scope",  # consultant (or client) said: not in this project / separate project
    "deferred",      # explicitly postponed to a later phase ("not for launch", "phase two")
    "future",        # a someday / just-so-you-know remark; nothing to build
    "question",      # open: someone must check or decide before it can be scoped
    "removed",       # client withdraws something asked for in an EARLIER meeting
]
ReqKind = Literal["feature", "content", "integration", "commercial", "process"]


class Requirement(BaseModel):
    id: str                       # e.g. "m1-R03" (meeting 1, requirement 3)
    text: str = Field(min_length=3, description="One self-contained sentence in plain English.")
    kind: ReqKind = "feature"
    status: ReqStatus = "active"
    quote: str = Field(description="Exact words from the transcript that support this.")
    speaker: str = ""
    at: str = ""                  # timestamp of the quote
    platform_check: bool = False  # does it depend on what the platform can do?


class Constraints(BaseModel):
    budget_usd: int | None = None
    weeks: int | None = None
    deadline: str | None = None
    notes: list[str] = Field(default_factory=list)


class Analysis(BaseModel):
    meeting_id: str
    title: str
    date: str
    attendees: list[str]
    requirements: list[Requirement]
    constraints: Constraints
    chunks: int = 1
    dropped_unverified: int = 0   # model claims whose quote was not in the transcript


Verdict = Literal["supported", "partial", "custom_needed", "not_supported", "unknown"]


class Feasibility(BaseModel):
    requirement_id: str
    verdict: Verdict
    explanation: str
    sources: list[str] = Field(default_factory=list)   # help-center URLs from Task 1
    needs_human: bool = False


class ScopeItem(BaseModel):
    id: str                         # stable across versions: "S01"
    title: str
    description: str
    requirement_ids: list[str]
    acceptance: list[str] = Field(default_factory=list)


class OutOfScope(BaseModel):
    title: str
    reason: str
    requirement_ids: list[str] = Field(default_factory=list)


class OpenQuestion(BaseModel):
    question: str
    requirement_ids: list[str] = Field(default_factory=list)


class Scope(BaseModel):
    items: list[ScopeItem]
    out_of_scope: list[OutOfScope] = Field(default_factory=list)
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class Estimate(BaseModel):
    item_id: str
    low: float
    likely: float
    high: float
    assumptions: str = ""
    reused: bool = False            # copied unchanged from the approved baseline

    @property
    def expected(self) -> float:    # three-point (PERT) estimate
        return (self.low + 4 * self.likely + self.high) / 6


class Totals(BaseModel):
    low_hours: float
    likely_hours: float
    high_hours: float
    contingency_pct: int
    pm_pct: int
    rate_usd: int
    price_low: int
    price_likely: int
    price_high: int
    budget_usd: int | None = None
    within_budget: bool | None = None
    over_by_usd: int = 0


class ReviewIssue(BaseModel):
    severity: Literal["blocking", "warning"]
    message: str


class Review(BaseModel):
    passed: bool
    issues: list[ReviewIssue] = Field(default_factory=list)


class Change(BaseModel):
    item_id: str
    title: str
    detail: str = ""
    because: list[str] = Field(default_factory=list)   # requirement ids that explain it


class Diff(BaseModel):
    baseline_version: int | None
    added: list[Change] = Field(default_factory=list)
    modified: list[Change] = Field(default_factory=list)
    removed: list[Change] = Field(default_factory=list)
    out_of_scope_added: list[str] = Field(default_factory=list)
    hours_before: float | None = None
    hours_after: float | None = None
    price_before: int | None = None
    price_after: int | None = None
