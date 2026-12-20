import asyncio
import sqlite3
import threading
import time

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from jobscout.filters import default_chain
from jobscout.http import SafeHTTP
from jobscout.pipeline import Pipeline
from jobscout.sources import build_sources
from jobscout.storage import Repository, make_engine
from jobscout.storage.db import JobRow, RunRow

from conftest import ASHBY, GREENHOUSE, LEVER, make_transport

ROUTES = {"greenhouse.io/v1/boards/acme": GREENHOUSE, "lever.co/v0/postings/beta": LEVER,
          "ashbyhq.com/posting-api/job-board/gamma": ASHBY}


async def run_once(settings, profile, companies, routes):
    repo = Repository(make_engine(settings.database_url))
    async with SafeHTTP(settings, transport=make_transport(routes)) as http:
        pipe = Pipeline(build_sources(http), default_chain(settings, profile), repo)
        return await pipe.run(companies), repo


async def test_full_run(settings, profile, companies):
    report, repo = await run_once(settings, profile, companies, ROUTES)
    titles = {j.title for j in report.new_accepted}
    # only the clean, fresh, targeted, no-citizenship job survives
    assert titles == {"Software Engineer, New Grad"}
    assert [j.title for j, _ in report.new_review] == ["Backend Engineer"]   # "able to obtain clearance"
    assert report.stats["fetched"] == 6                                        # unlisted Ashby job skipped
    assert report.errors == []

    rejected = {r.title: r.reasons for r in repo.list_jobs(decision="rejected")}
    assert any("citizenship" in x for x in rejected["Security Engineer"])
    assert any("title" in x for x in rejected["Senior Software Engineer"])
    assert any("freshness" in x for x in rejected["IT Support Specialist"])
    assert any("scam" in x for x in rejected["Software Developer"])


async def test_second_run_not_new_and_closes_removed(settings, profile, companies):
    await run_once(settings, profile, companies, ROUTES)
    gh_minus_one = {"jobs": GREENHOUSE["jobs"][1:]}           # job 1 taken down
    routes = {**ROUTES, "greenhouse.io/v1/boards/acme": gh_minus_one}
    report, repo = await run_once(settings, profile, companies, routes)
    assert report.stats["new"] == 0
    assert report.stats["closed"] == 1
    with Session(repo.engine) as s:
        assert s.get(JobRow, "greenhouse:acme:1").closed_at is not None


async def test_failed_board_does_not_close_its_jobs(settings, profile, companies):
    await run_once(settings, profile, companies, ROUTES)
    routes = {**ROUTES, "greenhouse.io/v1/boards/acme": 500}
    settings.max_retries = 0
    report, repo = await run_once(settings, profile, companies, routes)
    assert report.stats["companies_failed"] == 1 and report.stats["closed"] == 0
    assert len(report.errors) == 1


async def test_missing_board_reported(settings, profile, companies):
    report, _ = await run_once(settings, profile, companies, {})
    assert report.stats["companies_failed"] == 3
    assert all("not found" in e for e in report.errors)


# --- regression tests for review findings -------------------------------------------------


@pytest.mark.parametrize("route, error_body", [
    ("lever.co/v0/postings/beta", {"ok": False, "error": "rate limited"}),
    ("greenhouse.io/v1/boards/acme", {"status": 500, "error": "Internal Server Error"}),
    ("ashbyhq.com/posting-api/job-board/gamma", {"success": False, "errors": ["unavailable"]}),
    ("greenhouse.io/v1/boards/acme", {"jobs": None}),
])
async def test_unexpected_response_shape_fails_board_without_closing(settings, profile, companies,
                                                                     route, error_body):
    await run_once(settings, profile, companies, ROUTES)
    report, _ = await run_once(settings, profile, companies, {**ROUTES, route: error_body})
    assert report.stats["companies_failed"] == 1
    assert report.stats["closed"] == 0
    assert len(report.errors) == 1 and "unexpected" in report.errors[0]


async def test_genuinely_empty_board_still_closes_jobs(settings, profile, companies):
    await run_once(settings, profile, companies, ROUTES)
    report, _ = await run_once(settings, profile, companies,
                               {**ROUTES, "lever.co/v0/postings/beta": []})
    assert report.stats["companies_failed"] == 0
    assert report.stats["closed"] == 2


def _gh_job(job_id, **kw):
    base = dict(GREENHOUSE["jobs"][0], id=job_id,
                absolute_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}")
    return {**base, **kw}


async def test_distinct_openings_with_same_title_and_location_are_all_kept(settings, profile, companies):
    gh = {"jobs": [_gh_job(1), _gh_job(2)]}             # same title + location, different reqs
    report, repo = await run_once(settings, profile, companies[:1],
                                  {"greenhouse.io/v1/boards/acme": gh})
    assert [j.external_id for j in report.new_accepted] == ["1", "2"]
    assert report.stats["duplicates"] == 0
    with Session(repo.engine) as s:
        assert not s.get(JobRow, "greenhouse:acme:2").is_repost

    report, _ = await run_once(settings, profile, companies[:1], {"greenhouse.io/v1/boards/acme": gh})
    assert report.stats["new"] == 0 and report.stats["closed"] == 0


async def test_same_posting_listed_twice_counted_once(settings, profile, companies):
    gh = {"jobs": [_gh_job(1), _gh_job(1)]}
    report, _ = await run_once(settings, profile, companies[:1], {"greenhouse.io/v1/boards/acme": gh})
    assert len(report.new_accepted) == 1 and report.stats["duplicates"] == 1


async def test_db_error_on_one_board_keeps_the_others(settings, profile, companies, monkeypatch):
    from jobscout.storage import repository

    real_upsert = repository.Repository.upsert

    def flaky_upsert(self, s, job, ev, now):
        if job.company == "Beta":
            raise OperationalError("INSERT ...", {}, Exception("value too long for type"))
        return real_upsert(self, s, job, ev, now)

    monkeypatch.setattr(repository.Repository, "upsert", flaky_upsert)
    report, repo = await run_once(settings, profile, companies, ROUTES)

    assert report.stats["companies_ok"] == 2 and report.stats["companies_failed"] == 1
    assert len(report.errors) == 1 and report.errors[0].startswith("Beta: database error")
    assert {j.title for j in report.new_accepted} == {"Software Engineer, New Grad"}   # Acme kept
    assert report.stats["fetched"] == 4            # Beta's 2 jobs not counted: rolled back
    with Session(repo.engine) as s:
        assert s.get(JobRow, "lever:beta:abc") is None
        assert s.get(JobRow, "greenhouse:acme:1") is not None
        run = s.query(RunRow).one()
        assert run.finished_at is not None and run.errors == report.errors


async def test_malformed_posting_is_skipped_not_the_whole_board(settings, profile, companies):
    gh = {"jobs": [_gh_job(1, absolute_url="https://boards.greenhouse.io/x?" + "a" * 2100), _gh_job(2)]}
    report, repo = await run_once(settings, profile, companies, {**ROUTES, "greenhouse.io/v1/boards/acme": gh})
    assert report.stats["companies_ok"] == 3 and report.errors == []
    assert [j.external_id for j in report.new_accepted] == ["2"]


async def test_run_waits_for_another_process_holding_the_db(settings, profile, companies):
    """A cron run that overlaps a slow one used to fail with 'database is locked' after sqlite's
    default 5s wait, losing the whole run. Now it queues (SQLITE_LOCK_TIMEOUT) and completes."""
    db_path = settings.database_url.removeprefix("sqlite:///")
    make_engine(settings.database_url)                  # create the schema
    locked, release_after = threading.Event(), 5.5       # longer than sqlite3's default timeout

    def other_process():
        con = sqlite3.connect(db_path, isolation_level=None)
        con.execute("BEGIN IMMEDIATE")                   # hold the write lock
        locked.set()
        time.sleep(release_after)
        con.execute("COMMIT")
        con.close()

    holder = threading.Thread(target=other_process)
    holder.start()
    locked.wait(5)
    started = time.monotonic()
    report, _ = await asyncio.to_thread(asyncio.run, run_once(settings, profile, companies, ROUTES))
    holder.join()

    assert time.monotonic() - started >= release_after - 0.5   # it really did wait
    assert report.errors == [] and report.stats["companies_ok"] == 3
