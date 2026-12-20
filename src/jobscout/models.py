"""Core data types shared by every layer."""
from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field, field_validator

# Free-text fields are cut to fit their DB columns (storage/db.py). Postgres
# enforces these limits, so an oversized value would otherwise abort the write.
_TRUNCATE = {"title": 500, "location": 500, "department": 300, "salary_currency": 10}


class Job(BaseModel):
    """One posting, normalized from any source."""

    # Identifiers are never truncated: a cut id or URL would be wrong, not just shorter.
    # Max uid length = 30 + 200 + 64 + 2 separators = 296, within JobRow.uid's 300.
    source: str = Field(max_length=30)       # "greenhouse" | "lever" | "ashby" | ...
    company: str = Field(max_length=200)
    external_id: str = Field(max_length=64)  # the source's own id
    title: str
    url: str = Field(max_length=2000)
    location: str = ""
    remote: bool = False
    department: str = ""
    description: str = ""            # plain text, HTML already stripped
    posted_at: datetime | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None

    @field_validator(*_TRUNCATE, mode="after")
    @classmethod
    def _fit_column(cls, v: str | None, info) -> str | None:
        return v[:_TRUNCATE[info.field_name]] if v else v

    @property
    def uid(self) -> str:
        """Stable id for this exact posting."""
        return f"{self.source}:{self.company.lower()}:{self.external_id}"

    @property
    def fingerprint(self) -> str:
        """Same role reposted or cross-listed gets the same fingerprint."""
        key = "|".join(
            " ".join(s.lower().split()) for s in (self.company, self.title, self.location)
        )
        return hashlib.sha256(key.encode()).hexdigest()[:24]


class Verdict(str, Enum):
    PASS = "pass"
    REJECT = "reject"
    REVIEW = "review"   # unclear; candidate for LLM / manual check


class FilterResult(BaseModel):
    filter: str
    verdict: Verdict
    reason: str = ""
    score: float | None = None


class Decision(str, Enum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    REVIEW = "review"


class Evaluation(BaseModel):
    decision: Decision
    results: list[FilterResult] = Field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        return [f"{r.filter}: {r.reason}" for r in self.results if r.verdict != Verdict.PASS]

    def result_for(self, name: str) -> FilterResult | None:
        return next((r for r in self.results if r.filter == name), None)
