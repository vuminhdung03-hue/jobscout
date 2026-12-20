"""Fetch -> (details for new jobs) -> filter -> store -> close missing -> report."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .filters import Filter, evaluate
from .http import FetchError, NotFound
from .models import Decision, Job
from .settings import Company
from .sources import Listing, Source
from .storage import Repository

log = logging.getLogger(__name__)


@dataclass
class RunReport:
    new_accepted: list[Job] = field(default_factory=list)
    new_review: list[tuple[Job, list[str]]] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=lambda: {
        "companies_ok": 0, "companies_failed": 0, "fetched": 0, "duplicates": 0,
        "new": 0, "accepted": 0, "rejected": 0, "review": 0, "closed": 0, "deferred": 0,
    })
    errors: list[str] = field(default_factory=list)

    def merge(self, other: "RunReport") -> None:
        self.new_accepted += other.new_accepted
        self.new_review += other.new_review
        for k, v in other.stats.items():
            self.stats[k] += v
        self.errors += other.errors


@dataclass
class BoardFetch:
    """One board's crawl, ready to be stored."""
    listing: Listing
    deferred: set[str] = field(default_factory=set)   # on the board, details still to come
    gone: set[str] = field(default_factory=set)       # partial boards: confirmed closed
    still_open: set[str] = field(default_factory=set) # partial boards: confirmed open


class Pipeline:
    def __init__(self, sources: dict[str, Source], chain: list[Filter], repo: Repository) -> None:
        self.sources, self.chain, self.repo = sources, chain, repo

    async def _fetch_one(self, c: Company) -> tuple[Company, BoardFetch | None, str | None]:
        """Fetch one board. Returns (company, result, error)."""
        source = self.sources[c.ats.value]
        try:
            result = await source.fetch(c)
            listing = result if isinstance(result, Listing) else Listing(result)
            board = BoardFetch(listing)
            if source.needs_detail:
                board.listing, board.deferred = await self._add_details(source, c, listing)
            if not listing.complete:
                board.gone, board.still_open = await self._verify_missing(
                    source, c, {j.uid for j in listing.jobs} | board.deferred)
            return c, board, None
        except NotFound:
            return c, None, f"{c.name}: board '{c.slug}' not found on {c.ats.value}"
        except FetchError as e:
            log.warning("fetch failed for %s: %s", c.name, e)
            return c, None, f"{c.name}: {e}"
        except Exception as e:  # one bad board must never kill the run
            log.exception("fetch failed for %s", c.name)
            return c, None, f"{c.name}: {type(e).__name__}: {e}"

    async def _verify_missing(self, source: Source, c: Company,
                              listed: set[str]) -> tuple[set[str], set[str]]:
        """For a board read only in part: check stored open jobs that weren't listed.

        Not being on the pages we read doesn't prove a job closed (the board may not
        really be newest first), so each one is checked on its own detail page. Up to
        max_details_per_board per run, least recently confirmed first.
        """
        candidates = self.repo.unlisted_open_jobs(source.name, c.name, listed,
                                                  limit=source.http.s.max_details_per_board)
        results = await asyncio.gather(
            *(source.is_open(c, ext_id, url) for _, ext_id, url in candidates), return_exceptions=True)
        gone, still_open = set(), set()
        for (uid, _, url), res in zip(candidates, results):
            if res is False:
                gone.add(uid)
            elif res is True:
                still_open.add(uid)
            elif isinstance(res, BaseException):
                log.warning("could not check whether %s is still open: %s", url, res)
        return gone, still_open

    async def _add_details(self, source: Source, c: Company,
                           listing: Listing) -> tuple[Listing, set[str]]:
        """Fill in descriptions for a board whose listing has none.

        Known jobs reuse what's stored. New jobs get a detail request only if they pass
        the filters that work on listing data (title, freshness), up to
        max_details_per_board per run. The rest are deferred: left out of this run but
        not closed, so they are picked up next time.
        """
        stored = self.repo.stored_details([j.uid for j in listing.jobs])
        listing_filters = [f for f in self.chain if f.listing_safe]
        cap = source.http.s.max_details_per_board
        ready: list[Job] = []
        to_fetch: list[Job] = []
        deferred: set[str] = set()
        for job in listing.jobs:
            if job.uid in stored:
                ready.append(Job.model_validate({**job.model_dump(), **stored[job.uid]}))
            elif evaluate(job, listing_filters).decision == Decision.REJECTED:
                ready.append(job)  # rejected on title/date alone: no description needed
            elif len(to_fetch) < cap:
                to_fetch.append(job)
            else:
                deferred.add(job.uid)

        results = await asyncio.gather(*(source.fetch_detail(c, j) for j in to_fetch),
                                       return_exceptions=True)
        for job, res in zip(to_fetch, results):
            if isinstance(res, Job):
                ready.append(res)
            else:
                log.warning("detail fetch failed for %s (%s): %s", job.url, c.name, res)
                deferred.add(job.uid)
        if deferred:
            log.info("%s: %d new jobs deferred to the next run", c.name, len(deferred))
        return Listing(ready, complete=listing.complete), deferred

    async def run(self, companies: list[Company]) -> RunReport:
        now = datetime.now(timezone.utc)
        report = RunReport()
        run_id = self.repo.start_run(now)

        try:
            results = await asyncio.gather(*(self._fetch_one(c) for c in companies))
            for company, board, err in results:
                if err:
                    report.errors.append(err)
                    report.stats["companies_failed"] += 1
                    continue  # don't close jobs for a board we couldn't read
                try:
                    part = self._store_board(company, board, now)
                except SQLAlchemyError as e:
                    # This board's writes are rolled back; boards already committed are kept.
                    log.exception("database write failed for %s", company.name)
                    report.errors.append(f"{company.name}: database error ({type(e).__name__}); "
                                         "this board was not updated")
                    report.stats["companies_failed"] += 1
                    continue
                report.merge(part)
        finally:
            # Always close out the run row, even if something above raised.
            try:
                self.repo.finish_run(run_id, report.stats, report.errors, datetime.now(timezone.utc))
            except SQLAlchemyError:
                log.exception("could not record run %s as finished", run_id)
        return report

    def _store_board(self, company: Company, board: BoardFetch, now: datetime) -> RunReport:
        """Filter and store one board's jobs in its own transaction.

        Returns that board's results, which only count once the transaction commits.
        """
        listing, deferred = board.listing, board.deferred
        part = RunReport()
        part.stats["companies_ok"] = 1
        part.stats["deferred"] = len(deferred)
        part.stats["fetched"] = len(deferred)  # found on the board, details still to come
        seen_uids: set[str] = set()
        with Session(self.repo.engine) as s, s.begin():
            for job in listing.jobs:
                part.stats["fetched"] += 1
                # Same posting listed twice in one response. Distinct postings that
                # share a title and location are separate openings and are all kept.
                if job.uid in seen_uids:
                    part.stats["duplicates"] += 1
                    continue
                seen_uids.add(job.uid)

                ev = evaluate(job, self.chain)
                part.stats[ev.decision.value] += 1
                if self.repo.upsert(s, job, ev, now):
                    part.stats["new"] += 1
                    if ev.decision == Decision.ACCEPTED:
                        part.new_accepted.append(job)
                    elif ev.decision == Decision.REVIEW:
                        part.new_review.append((job, ev.reasons))
            if listing.complete:
                # Deferred jobs are still on the board: never close them.
                part.stats["closed"] = self.repo.close_missing(
                    s, company.ats.value, company.name, seen_uids | deferred, now)
            else:
                part.stats["closed"] = self.repo.mark_checked(s, board.gone, board.still_open, now)
        return part
