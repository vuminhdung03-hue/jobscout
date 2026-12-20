"""Reject postings older than N days (by the source's posted date)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..models import FilterResult, Job
from .base import Filter


class FreshnessFilter(Filter):
    name = "freshness"
    listing_safe = True

    def __init__(self, max_age_days: int, now: datetime | None = None) -> None:
        self.max_age = timedelta(days=max_age_days)
        self._now = now

    def evaluate(self, job: Job) -> FilterResult:
        if job.posted_at is None:
            return self.ok("no posted date")
        now = self._now or datetime.now(timezone.utc)
        age = now - job.posted_at
        if age > self.max_age:
            return self.reject(f"posted {age.days} days ago")
        return self.ok(f"posted {max(age.days, 0)} days ago")
