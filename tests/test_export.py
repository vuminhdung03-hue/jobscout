"""The website: untrusted job data must stay inert, and the page must show the right jobs."""
import json
import re
from datetime import timedelta

from sqlalchemy.orm import Session

from jobscout.export import render_site, write_site
from jobscout.models import Decision, Evaluation, Job
from jobscout.storage import Repository, make_engine
from jobscout.storage.db import JobRow

from conftest import NOW

HOSTILE = '</script><script>alert(1)</script><img src=x onerror=alert(2)>\u2028'


def snapshot(**job):
    base = dict(uid="g:a:1", title="Engineer", company="Acme", location="NY", remote=False,
                url="https://boards.greenhouse.io/acme/jobs/1", source="greenhouse", decision="accepted",
                reasons=[], is_repost=False, posted_at=NOW, first_seen=NOW,
                salary_min=None, salary_max=None, salary_currency=None)
    return {"jobs": [{**base, **job}], "last_run": None, "tracking_since": NOW - timedelta(days=1)}


def embedded_data(html):
    return json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S).group(1))


def test_hostile_job_data_cannot_break_out_of_the_data_block():
    html = render_site(snapshot(title=HOSTILE, company=HOSTILE, reasons=[HOSTILE]), NOW)
    assert html.count("<script") == 2 and html.count("</script>") == 2   # only the page's own
    assert "<img" not in html and "\u2028" not in html
    assert embedded_data(html)["jobs"][0]["title"] == HOSTILE                 # data itself intact


def test_only_http_links_survive():
    for bad in ["javascript:alert(1)", "data:text/html,x", "JaVaScRiPt:alert(1)", "//evil.com", ""]:
        assert embedded_data(render_site(snapshot(url=bad), NOW))["jobs"][0]["url"] == ""
    assert embedded_data(render_site(snapshot(), NOW))["jobs"][0]["url"].startswith("https://")


def test_csp_pins_the_page_script_and_style():
    html = render_site(snapshot(), NOW)
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)
    assert "default-src 'none'" in csp and "unsafe-inline" not in csp
    assert csp.count("'sha256-") == 2


def test_site_shows_open_matches_and_recent_rejections(tmp_path, settings):
    repo = Repository(make_engine(settings.database_url))
    run = repo.start_run(NOW)

    def add(i, decision, first_seen=NOW, closed=False):
        job = Job(source="greenhouse", company="Acme", external_id=str(i), title=f"T{i}", url="https://x")
        with Session(repo.engine) as s, s.begin():
            repo.upsert(s, job, Evaluation(decision=decision), first_seen)
            if closed:
                s.get(JobRow, job.uid).closed_at = NOW
    add(1, Decision.ACCEPTED)
    add(2, Decision.REVIEW)
    add(3, Decision.REJECTED)
    add(4, Decision.REJECTED, first_seen=NOW - timedelta(days=30))   # old rejection: hidden
    add(5, Decision.ACCEPTED, closed=True)                           # closed: hidden
    repo.finish_run(run, {"companies_ok": 1}, ["Beta: boom"], NOW)

    write_site(repo.site_snapshot(NOW), tmp_path, NOW)
    data = json.loads((tmp_path / "jobs.json").read_text())
    assert sorted(j["title"] for j in data["jobs"]) == ["T1", "T2", "T3"]
    assert data["last_run"]["errors"] == ["Beta: boom"]
    assert (tmp_path / "index.html").exists() and (tmp_path / ".nojekyll").exists()


def test_prune_removes_long_closed_jobs(settings):
    repo = Repository(make_engine(settings.database_url))
    for i, closed_days_ago in enumerate([None, 10, 200]):
        job = Job(source="greenhouse", company="Acme", external_id=str(i), title=f"T{i}", url="https://x")
        with Session(repo.engine) as s, s.begin():
            repo.upsert(s, job, Evaluation(decision=Decision.ACCEPTED), NOW - timedelta(days=300))
            if closed_days_ago is not None:
                s.get(JobRow, job.uid).closed_at = NOW - timedelta(days=closed_days_ago)
    for _ in range(5):
        repo.finish_run(repo.start_run(NOW), {}, [], NOW)

    assert repo.prune(NOW, closed_days=90, keep_runs=2) == (1, 3)
    with Session(repo.engine) as s:
        assert sorted(r.external_id for r in s.query(JobRow)) == ["0", "1"]
