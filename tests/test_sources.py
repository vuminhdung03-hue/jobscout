"""New sources (Workday, SmartRecruiters, Workable, Recruitee), paging and details.

Mock responses copy the shape of real API responses (checked Dec 2026).
"""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from jobscout.filters import default_chain
from jobscout.http import FetchError, SafeHTTP
from jobscout.pipeline import Pipeline
from jobscout.settings import Company, Profile
from jobscout.sources import build_sources
from jobscout.sources.base import page_newest_first
from jobscout.sources.workday import parse_posted_on
from jobscout.storage import Repository, make_engine
from jobscout.storage.db import JobRow

from conftest import LONG, NOW

WD = Company(name="Nvidia", ats="workday", url="https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite")
WD_API = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite"
SR = Company(name="Bosch", ats="smartrecruiters", slug="BoschGroup")
WK = Company(name="Hugging Face", ats="workable", slug="huggingface")
RC = Company(name="bunq", ats="recruitee", slug="bunq")


@pytest.fixture
def us_profile():
    return Profile(title_include=["engineer"], title_exclude=["senior"], locations=["united states", "new york"])


class Board:
    """Mock transport: dispatches on method + URL, records every request."""

    def __init__(self, handler):
        self.calls: list[tuple[str, str, dict | None]] = []
        self._handler = handler
        self.transport = httpx.MockTransport(self._dispatch)

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, str(request.url), body))
        result = self._handler(request.method, str(request.url), body)
        if isinstance(result, int):
            return httpx.Response(result)
        return httpx.Response(200, content=json.dumps(result).encode())

    def count(self, method, contains):
        return sum(1 for m, u, _ in self.calls if m == method and contains in u)


# --- Workday ---------------------------------------------------------------------------------

def wd_posting(n, title, days_ago=0, locations_text="US, NY, New York"):
    posted = {0: "Posted Today", 1: "Posted Yesterday"}.get(days_ago, f"Posted {days_ago} Days Ago")
    if days_ago >= 30:
        posted = "Posted 30+ Days Ago"
    slug = title.replace(" ", "-")
    return {"title": title, "externalPath": f"/job/US-NY-New-York/{slug}_JR{n:07d}",
            "locationsText": locations_text, "postedOn": posted, "bulletFields": [f"JR{n:07d}"]}


def wd_detail(posting, description=LONG, start="2026-12-19"):
    return {"jobPostingInfo": {
        "title": posting["title"], "jobDescription": f"<p>{description}</p>",
        "location": "US, NY, New York", "additionalLocations": ["US, CA, Remote"],
        "startDate": start, "country": {"descriptor": "United States of America"}}}


def workday_board(postings, details=None, total=None):
    by_path = {p["externalPath"]: p for p in postings}

    def handler(method, url, body):
        if method == "POST" and url == f"{WD_API}/jobs":
            if body["limit"] > 20:
                return 400  # real Workday behaviour
            off = body["offset"]
            return {"total": (total if total is not None else len(postings)) if off == 0 else 0,
                    "jobPostings": postings[off:off + body["limit"]]}
        if method == "GET" and url.startswith(WD_API + "/job/"):
            path = url.removeprefix(WD_API)
            if details is not None and path in details:
                return details[path]
            return wd_detail(by_path[path]) if path in by_path else 404
        return 404
    return Board(handler)


async def crawl(settings, profile, companies, board, repo=None):
    repo = repo or Repository(make_engine(settings.database_url))
    async with SafeHTTP(settings, transport=board.transport) as http:
        report = await Pipeline(build_sources(http), default_chain(settings, profile), repo).run(companies)
    return report, repo


def test_workday_company_from_careers_url():
    assert WD.slug == "nvidia.wd5.NVIDIAExternalCareerSite"
    for bad in ["https://evil.com/NVIDIAExternalCareerSite", "http://nvidia.wd5.myworkdayjobs.com/Site",
                "https://nvidia.wd5.myworkdayjobs.com.evil.com/Site", "https://nvidia.myworkdayjobs.com/Site",
                "https://nvidia.wd5.myworkdayjobs.com/../x"]:
        with pytest.raises(ValidationError):
            Company(name="X", ats="workday", url=bad)
    with pytest.raises(ValidationError):
        Company(name="X", ats="workday", slug="nvidia")             # url required
    with pytest.raises(ValidationError):
        Company(name="X", ats="greenhouse", slug="x", url="https://x.wd5.myworkdayjobs.com/S")
    with pytest.raises(ValidationError):
        Company(name="X", ats="greenhouse")                          # slug required
    with pytest.raises(ValidationError):
        Company(name="X", ats="recruitee", slug="evil.com")          # becomes a hostname


@pytest.mark.parametrize("text, days", [("Posted Today", 0), ("Posted Yesterday", 1),
                                        ("Posted 3 Days Ago", 3), ("Posted 30+ Days Ago", 30)])
def test_workday_posted_on(text, days):
    assert parse_posted_on(text, NOW).date() == (NOW - timedelta(days=days)).date()


async def test_workday_details_only_for_new_matching_jobs(settings, us_profile):
    postings = [wd_posting(1, "Software Engineer", 0, "2 Locations"),
                wd_posting(2, "Senior Software Engineer", 0),   # title rejects: no detail request
                wd_posting(3, "Accountant", 1)]                 # title rejects: no detail request
    board = workday_board(postings)
    report, repo = await crawl(settings, us_profile, [WD], board)

    assert board.count("GET", "/job/") == 1
    assert [j.external_id for j in report.new_accepted] == ["JR0000001"]
    job = report.new_accepted[0]
    assert job.url == "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite" + postings[0]["externalPath"]
    assert job.location == "US, NY, New York; US, CA, Remote (United States of America)"   # not "2 Locations"
    assert job.remote and job.description.startswith("We build") and job.posted_at.date().isoformat() == "2026-12-19"

    # Second run: stored details are reused, nothing new, no detail requests.
    board2 = workday_board(postings)
    report, _ = await crawl(settings, us_profile, [WD], board2, repo)
    assert board2.count("GET", "/job/") == 0 and report.stats["new"] == 0
    with Session(repo.engine) as s:
        assert s.get(JobRow, "workday:nvidia:JR0000001").description.startswith("We build")


async def test_workday_stops_paging_at_old_postings(settings, us_profile):
    settings.max_job_age_days = 5
    settings.max_details_per_board = 100
    fresh = [wd_posting(i, f"Engineer {i}", days_ago=i // 20) for i in range(40)]   # pages 1-2: 0-1 days old
    old = [wd_posting(100 + i, f"Engineer old {i}", days_ago=10) for i in range(60)]  # page 3+: too old
    board = workday_board(fresh + old)
    report, _ = await crawl(settings, us_profile, [WD], board)
    assert board.count("POST", "/jobs") == 3          # page 3 shows postings are older: stop
    assert report.stats["fetched"] == 60


async def test_partly_read_board_closes_only_jobs_confirmed_gone(settings, us_profile):
    """Missing from the pages read isn't proof: the board may not really be newest first."""
    settings.max_job_age_days = 5
    fresh = [wd_posting(i, f"Engineer {i}") for i in range(3)]
    old = [wd_posting(100 + i, f"Engineer old {i}", days_ago=10) for i in range(20)]
    report, repo = await crawl(settings, us_profile, [WD], workday_board(fresh + old))
    assert report.stats["closed"] == 0

    # A stored job further down the board (never in the pages read), still published.
    hidden_path = "/job/US-NY-New-York/Hidden-Engineer_JR0000999"
    public = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"
    with Session(repo.engine) as s, s.begin():
        s.add(JobRow(uid="workday:nvidia:JR0000999", fingerprint="x", source="workday", company="Nvidia",
                     external_id="JR0000999", title="Hidden Engineer", url=public + hidden_path,
                     decision="accepted", reasons=[], posted_at=NOW, first_seen=NOW - timedelta(days=1),
                     last_seen=NOW - timedelta(days=1)))

    # Engineer 0 was taken down (detail now 404); the hidden job's detail still answers.
    gone_path = fresh[0]["externalPath"]
    board = workday_board(fresh[1:] + old,
                          details={hidden_path: wd_detail({"title": "Hidden Engineer"}), gone_path: 404})
    report, _ = await crawl(settings, us_profile, [WD], board, repo)

    assert report.stats["closed"] == 1
    with Session(repo.engine) as s:
        assert s.get(JobRow, "workday:nvidia:JR0000000").closed_at is not None
        hidden = s.get(JobRow, "workday:nvidia:JR0000999")
        assert hidden.closed_at is None and hidden.last_seen.date() == NOW.date()   # confirmed open
    assert board.count("GET", "Hidden-Engineer") == 1


async def test_detail_cap_defers_the_rest_without_closing(settings, us_profile):
    settings.max_details_per_board = 2
    postings = [wd_posting(i, f"Software Engineer {i}") for i in range(5)]
    board = workday_board(postings)
    report, repo = await crawl(settings, us_profile, [WD], board)
    assert board.count("GET", "/job/") == 2 and report.stats["fetched"] == 5
    assert report.stats["deferred"] == 3 and len(report.new_accepted) == 2 and report.stats["closed"] == 0

    report, _ = await crawl(settings, us_profile, [WD], workday_board(postings), repo)
    assert len(report.new_accepted) == 2 and report.stats["deferred"] == 1 and report.stats["closed"] == 0


async def test_profile_change_with_detail_cap_does_not_close_waiting_jobs(settings, us_profile):
    """Jobs first rejected by title are stored without details. When the profile changes
    and they wait for a detail request (cap reached), they are still open, not closed."""
    postings = [wd_posting(i, f"Software Engineer {i}") for i in range(4)]
    accountants_only = Profile(title_include=["accountant"])
    report, repo = await crawl(settings, accountants_only, [WD], workday_board(postings))
    assert report.stats["rejected"] == 4

    settings.max_details_per_board = 1
    report, _ = await crawl(settings, us_profile, [WD], workday_board(postings), repo)
    assert report.stats["deferred"] == 3 and report.stats["closed"] == 0
    with Session(repo.engine) as s:
        assert s.query(JobRow).filter(JobRow.closed_at.is_not(None)).count() == 0


async def test_failed_detail_is_retried_next_run(settings, us_profile):
    postings = [wd_posting(1, "Software Engineer")]
    report, repo = await crawl(settings, us_profile, [WD],
                               workday_board(postings, details={postings[0]["externalPath"]: {"oops": 1}}))
    assert report.stats["deferred"] == 1 and report.new_accepted == []
    report, _ = await crawl(settings, us_profile, [WD], workday_board(postings), repo)
    assert [j.external_id for j in report.new_accepted] == ["JR0000001"]


async def test_workday_rejects_unsafe_paths(settings, us_profile):
    bad = dict(wd_posting(1, "Software Engineer"), externalPath="/job/../../wday/cxs/other/Site/jobs")
    board = workday_board([bad, wd_posting(2, "Software Engineer")])
    report, _ = await crawl(settings, us_profile, [WD], board)
    assert report.stats["fetched"] == 1 and all("/../" not in u for _, u, _ in board.calls)


async def test_out_of_order_board_is_read_up_to_the_page_cap():
    async def page(i):
        ages = [0, 9, 1] if i == 0 else [8]         # visibly not newest first
        return [({"i": i}, NOW - timedelta(days=a)) for a in ages], True

    raws, complete = await page_newest_first(page, max_pages=4, max_age=timedelta(days=5), now=NOW)
    assert len(raws) == 6 and complete is False


async def test_newest_first_board_read_to_the_end_is_complete():
    async def page(i):
        return [({"i": i}, NOW - timedelta(days=i))], i < 2

    raws, complete = await page_newest_first(page, max_pages=10, max_age=timedelta(days=30), now=NOW)
    assert len(raws) == 3 and complete is True


# --- SmartRecruiters -------------------------------------------------------------------------

def sr_posting(pid, name, days_ago=0):
    return {"id": str(pid), "name": name, "releasedDate": (NOW - timedelta(days=days_ago)).isoformat(),
            "location": {"city": "New York", "region": "NY", "country": "us", "remote": False,
                         "fullLocation": "New York, , United States"},
            "function": {"label": "Engineering"}}


def sr_board(postings):
    base = "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings"

    def handler(method, url, body):
        u = httpx.URL(url)
        if str(u.copy_with(query=None)) == base:
            off, lim = int(u.params["offset"]), int(u.params["limit"])
            return {"offset": off, "limit": lim, "totalFound": len(postings), "content": postings[off:off + lim]}
        pid = url.removeprefix(base + "/")
        return {"id": pid, "postingUrl": f"https://jobs.smartrecruiters.com/BoschGroup/{pid}-engineer",
                "jobAd": {"sections": {"jobDescription": {"title": "Job", "text": f"<p>{LONG}</p>"},
                                       "qualifications": {"title": "Q", "text": "<ul><li>Python</li></ul>"}}}}
    return Board(handler)


async def test_smartrecruiters_listing_and_detail(settings, us_profile):
    board = sr_board([sr_posting(744000001, "Software Engineer"), sr_posting(744000002, "Senior Engineer")])
    report, _ = await crawl(settings, us_profile, [SR], board)
    [job] = report.new_accepted
    assert job.location == "New York, United States" and job.department == "Engineering"
    assert job.url == "https://jobs.smartrecruiters.com/BoschGroup/744000001-engineer"
    assert "Python" in job.description and board.count("GET", "/postings/") == 1


async def test_smartrecruiters_empty_answer_is_an_error_not_an_empty_board(settings, us_profile):
    report, repo = await crawl(settings, us_profile, [SR], sr_board([sr_posting(1, "Software Engineer")]))
    report, _ = await crawl(settings, us_profile, [SR], sr_board([]), repo)   # unknown id looks like this
    assert report.stats["companies_failed"] == 1 and report.stats["closed"] == 0
    assert "no postings" in report.errors[0]


# --- Workable and Recruitee ------------------------------------------------------------------

async def test_workable(settings, us_profile):
    data = {"name": "Hugging Face", "jobs": [{
        "title": "ML Engineer", "shortcode": "81B46579FE", "url": "https://apply.workable.com/j/81B46579FE",
        "telecommuting": True, "department": "Open Source", "published_on": NOW.date().isoformat(),
        "locations": [{"country": "United States", "city": "New York", "region": "New York", "hidden": False},
                      {"country": "France", "city": "Paris", "hidden": True}],
        "description": f"<p>{LONG}</p>"}]}
    board = Board(lambda m, u, b: data if u.startswith(
        "https://apply.workable.com/api/v1/widget/accounts/huggingface") else 404)
    report, _ = await crawl(settings, us_profile, [WK], board)
    [job] = report.new_accepted
    assert (job.external_id, job.location, job.remote) == ("81B46579FE", "New York, New York, United States", True)
    assert "details=true" in board.calls[0][1]


async def test_recruitee(settings, us_profile):
    data = {"offers": [
        {"id": 2867588, "title": "Backend Engineer", "careers_url": "https://careers.bunq.com/o/backend",
         "location": "New York, NY, United States", "remote": False, "status": "published",
         "published_at": NOW.strftime("%Y-%m-%d %H:%M:%S UTC"), "department": "Tech",
         "description": f"<p>{LONG}</p>", "requirements": "<p>Go</p>",
         "salary": {"min": 120000, "max": 150000, "currency": "USD"}},
        {"id": 2, "title": "Draft Engineer", "careers_url": "https://careers.bunq.com/o/x", "status": "draft"},
    ]}
    board = Board(lambda m, u, b: data if u == "https://bunq.recruitee.com/api/offers/" else 404)
    report, _ = await crawl(settings, us_profile, [RC], board)
    [job] = report.new_accepted
    assert job.external_id == "2867588" and job.salary_max == 150000 and job.description.endswith("Go")
    assert abs((job.posted_at - NOW).total_seconds()) < 2


# --- HTTP ------------------------------------------------------------------------------------

@pytest.mark.parametrize("url, ok", [
    ("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/x", True),
    ("https://bunq.recruitee.com/api/offers/", True),
    ("https://myworkdayjobs.com/x", False),                 # bare suffix
    ("https://evilmyworkdayjobs.com/x", False),             # not a subdomain
    ("https://myworkdayjobs.com.evil.com/x", False),
    ("https://.recruitee.com/x", False),
    ("https://a..recruitee.com/x", False),
])
async def test_suffix_allowlist(settings, url, ok):
    async with SafeHTTP(settings, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))) as http:
        if ok:
            assert await http.get_json(url) == {}
        else:
            with pytest.raises(FetchError, match="allowlist"):
                await http.get_json(url)


@pytest.mark.parametrize("header, expected", [("nan", None), ("inf", None), ("-30", 0.0), ("12", 12.0), ("999", 60.0)])
def test_retry_after_is_sane(header, expected):
    delay = SafeHTTP._backoff(1, header)
    if expected is None:
        assert 2 <= delay <= 3          # ignored: normal backoff
    else:
        assert delay == expected
