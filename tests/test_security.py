import pytest
from pydantic import ValidationError

from jobscout.http import FetchError, SafeHTTP
from jobscout.settings import Company
from jobscout.text import html_to_text

from conftest import make_transport


@pytest.mark.parametrize("slug", ["../etc", "a/b", "x?y=1", "evil.com#", "", "a b"])
def test_bad_slugs_rejected(slug):
    with pytest.raises(ValidationError):
        Company(name="X", ats="greenhouse", slug=slug)


async def test_host_allowlist(settings):
    async with SafeHTTP(settings, transport=make_transport({})) as http:
        with pytest.raises(FetchError, match="allowlist"):
            await http.get_json("https://169.254.169.254/latest/meta-data")
        with pytest.raises(FetchError, match="non-https"):
            await http.get_json("http://api.lever.co/v0/postings/x")


async def test_response_size_cap(settings):
    settings.max_response_bytes = 10_000
    big = {"jobs": ["x" * 20_000]}
    async with SafeHTTP(settings, transport=make_transport({"acme": big})) as http:
        with pytest.raises(FetchError, match="exceeds"):
            await http.get_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs")


async def test_retries_then_gives_up(settings, monkeypatch):
    monkeypatch.setattr(SafeHTTP, "_backoff", staticmethod(lambda a, r: 0))
    t = make_transport({"acme": 503})
    async with SafeHTTP(settings, transport=t) as http:
        with pytest.raises(FetchError, match="gave up"):
            await http.get_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    assert len(t.calls) == settings.max_retries + 1


def test_html_stripped_and_scripts_removed():
    out = html_to_text("&lt;p&gt;Hi&lt;/p&gt;&lt;script&gt;steal()&lt;/script&gt;", unescape_first=True)
    assert out == "Hi"


def test_job_fields_fit_db_columns():
    from jobscout.models import Job

    j = Job(source="t", company="C", external_id="1", url="https://x",
            title="T" * 900, location="L" * 900, department="D" * 900, salary_currency="USDOLLARS!!")
    assert (len(j.title), len(j.location), len(j.department), j.salary_currency) == (500, 500, 300, "USDOLLARS!")
    for bad in (dict(url="https://x/" + "a" * 2000), dict(external_id="9" * 65), dict(company="C" * 201)):
        with pytest.raises(ValidationError):
            Job(**{**dict(source="t", company="C", external_id="1", title="T", url="https://x"), **bad})
