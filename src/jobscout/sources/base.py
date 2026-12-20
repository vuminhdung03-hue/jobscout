"""Source adapter contract. Add a new ATS = add one subclass + register it."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import ValidationError

from ..http import FetchError, SafeHTTP
from ..models import Job
from ..settings import Company

log = logging.getLogger(__name__)


@dataclass
class Listing:
    """What a source found on one board.

    complete=True: every published job is in `jobs`, so any stored job missing from
    it has closed. complete=False: only part of the board was read, so a missing job
    is closed only once Source.is_open() confirms it.
    """
    jobs: list[Job]
    complete: bool = True


class Source(ABC):
    name: str  # matches ATS enum value
    # True if the board's listing has no descriptions (or only partial locations), so
    # each job needs fetch_detail() before the full filter chain can judge it.
    needs_detail: bool = False

    def __init__(self, http: SafeHTTP) -> None:
        self.http = http

    @abstractmethod
    async def fetch(self, company: Company) -> list[Job] | Listing:
        """Return the currently published jobs for this company."""

    async def fetch_detail(self, company: Company, job: Job) -> Job:
        """Return `job` completed with its description (only for needs_detail sources)."""
        return job

    async def is_open(self, company: Company, external_id: str, url: str) -> bool | None:
        """Is this stored posting still published? None if this source can't tell.

        Used for boards read only in part, where missing from the listing isn't proof.
        """
        return None

    def make_job(self, company: Company, **fields) -> Job | None:
        """Build a Job, or skip this one posting (logged) if it's malformed.

        One bad posting must not fail the whole board.
        """
        try:
            return Job(source=self.name, company=company.name, **fields)
        except ValidationError as e:
            bad = ", ".join(str(err["loc"][0]) for err in e.errors() if err["loc"])
            log.warning("skipping malformed %s posting %r at %s (%s)",
                        self.name, fields.get("external_id"), company.name, bad)
            return None


PageFetcher = Callable[[int], Awaitable[tuple[list[tuple[dict, datetime | None]], bool]]]


async def page_newest_first(get_page: PageFetcher, *, max_pages: int, max_age: timedelta,
                            now: datetime) -> tuple[list[dict], bool]:
    """Page through a board that lists newest first, stopping once postings are too old.

    get_page(i) returns ([(raw posting, posted_at)], has_more). Returns
    (raw postings, complete). Stopping early is only an efficiency shortcut: a board
    that isn't really newest first may hide fresh jobs further down, so a partial
    read never closes jobs by itself (see Pipeline._verify_missing). If the pages
    seen so far are out of order, paging continues up to max_pages.
    """
    cutoff = now - max_age
    slack = timedelta(days=1)          # some boards only give whole days ("Posted 3 Days Ago")
    raws: list[dict] = []
    prev: datetime | None = None
    oldest: datetime | None = None
    ordered = True
    for i in range(max_pages):
        page, has_more = await get_page(i)
        for raw, posted in page:
            raws.append(raw)
            if posted is None:
                continue
            if prev is not None and posted > prev + slack:
                ordered = False
            prev = posted
            oldest = posted if oldest is None else min(oldest, posted)
        if not has_more or not page:
            return raws, True
        if ordered and oldest is not None and oldest < cutoff:
            return raws, False
    log.info("stopped after %d pages without reaching the end of the board", max_pages)
    return raws, False


def job_list(data: Any, key: str | None, source: str) -> list:
    """Return the list of raw postings, or raise FetchError if the response isn't the expected shape.

    An error body (e.g. {"ok": false} during an outage) must never be read as
    "this board has no jobs": the pipeline would then close every stored job.
    """
    items = data.get(key) if key is not None and isinstance(data, dict) else data
    if not isinstance(items, list):
        found = type(data).__name__ if key is None or not isinstance(data, dict) \
            else f"keys {sorted(data)[:5]}"
        expected = "a JSON list" if key is None else f"an object with a '{key}' list"
        raise FetchError(f"unexpected {source} response: expected {expected}, got {found}")
    return [j for j in items if isinstance(j, dict)]


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_epoch_ms(value) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def looks_remote(*texts: str) -> bool:
    return any("remote" in (t or "").lower() for t in texts)
