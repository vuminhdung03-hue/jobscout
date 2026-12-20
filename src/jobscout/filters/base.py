"""Filter contract. Each filter looks at one job and returns a FilterResult."""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import FilterResult, Job, Verdict


class Filter(ABC):
    name: str
    # True if the filter only needs what a board's listing page gives (title, posted date).
    # Used to decide which new jobs are worth an extra request for their full description.
    listing_safe: bool = False

    @abstractmethod
    def evaluate(self, job: Job) -> FilterResult: ...

    def ok(self, reason: str = "", score: float | None = None) -> FilterResult:
        return FilterResult(filter=self.name, verdict=Verdict.PASS, reason=reason, score=score)

    def reject(self, reason: str, score: float | None = None) -> FilterResult:
        return FilterResult(filter=self.name, verdict=Verdict.REJECT, reason=reason, score=score)

    def review(self, reason: str, score: float | None = None) -> FilterResult:
        return FilterResult(filter=self.name, verdict=Verdict.REVIEW, reason=reason, score=score)
