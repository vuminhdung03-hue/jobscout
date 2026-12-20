import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from jobscout.settings import Company, Profile, Settings

NOW = datetime.now(timezone.utc)
LONG = "We build infrastructure. " * 20  # passes the short-description check


def ms(dt):
    return int(dt.timestamp() * 1000)


GREENHOUSE = {"jobs": [
    {"id": 1, "title": "Software Engineer, New Grad", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
     "location": {"name": "New York, NY"}, "first_published": (NOW - timedelta(days=2)).isoformat(),
     "content": "&lt;p&gt;" + LONG + "&lt;/p&gt;&lt;script&gt;alert(1)&lt;/script&gt;", "departments": [{"name": "Eng"}]},
    {"id": 2, "title": "Security Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
     "location": {"name": "Remote - US"}, "first_published": (NOW - timedelta(days=1)).isoformat(),
     "content": "&lt;p&gt;" + LONG + " Must be a U.S. citizen with an active Secret clearance.&lt;/p&gt;"},
    {"id": 3, "title": "Senior Software Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/3",
     "location": {"name": "New York, NY"}, "first_published": NOW.isoformat(), "content": LONG},
]}
LEVER = [
    {"id": "abc", "text": "IT Support Specialist", "hostedUrl": "https://jobs.lever.co/beta/abc",
     "categories": {"location": "Indianapolis, IN", "team": "IT"}, "createdAt": ms(NOW - timedelta(days=90)),
     "descriptionPlain": LONG},
    {"id": "def", "text": "Software Developer", "hostedUrl": "https://jobs.lever.co/beta/def",
     "categories": {"location": "Remote"}, "workplaceType": "remote", "createdAt": ms(NOW),
     "descriptionPlain": LONG + " Contact hr.recruit@gmail.com on Telegram. You must purchase equipment up front."},
]
ASHBY = {"jobs": [
    {"id": "x1", "title": "Backend Engineer", "jobUrl": "https://jobs.ashbyhq.com/gamma/x1",
     "location": "New York", "isRemote": False, "publishedAt": NOW.isoformat(),
     "descriptionPlain": LONG + " Candidates must be able to obtain a security clearance."},
    {"id": "x2", "title": "Backend Engineer", "jobUrl": "https://jobs.ashbyhq.com/gamma/x2",
     "location": "London", "isListed": False, "descriptionPlain": LONG},
]}


def make_transport(routes: dict[str, object]):
    """routes: substring of URL -> JSON body, or int status code."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(str(request.url))
        for key, body in routes.items():
            if key in str(request.url):
                if isinstance(body, int):
                    return httpx.Response(body)
                return httpx.Response(200, content=json.dumps(body).encode())
        return httpx.Response(404)

    t = httpx.MockTransport(handler)
    t.calls = calls
    return t


@pytest.fixture
def settings(tmp_path):
    return Settings(database_url=f"sqlite:///{tmp_path}/t.db", max_retries=1, _env_file=None)


@pytest.fixture
def profile():
    return Profile(
        title_include=["software engineer", "software developer", "it support", "security", "backend"],
        title_exclude=["senior", "staff"],
        locations=["new york", "indianapolis", "us"],
    )


@pytest.fixture
def companies():
    return [
        Company(name="Acme", ats="greenhouse", slug="acme"),
        Company(name="Beta", ats="lever", slug="beta"),
        Company(name="Gamma", ats="ashby", slug="gamma"),
    ]
