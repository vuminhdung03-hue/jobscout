"""Workday career sites: https://<tenant>.<wdN>.myworkdayjobs.com/<site>.

The public search API lists 20 postings per page, newest first, with no description
and sometimes only "3 Locations". So the listing is read until postings get older
than max_job_age_days, and each new posting worth a look gets one detail request.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from ..http import FetchError, NotFound
from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Listing, Source, job_list, looks_remote, page_newest_first, parse_iso

PAGE_SIZE = 20  # Workday answers HTTP 400 to anything larger
_POSTED_RE = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)
# Paths come from the API and are appended to our URL: only plain /job/... segments.
_PATH_RE = re.compile(r"^/job(?:/[A-Za-z0-9._~%-]+)+$")
_MULTI_LOCATION_RE = re.compile(r"^\d+\s+locations?$", re.I)
_REQ_ID_RE = re.compile(r"_([A-Za-z0-9-]{1,64})$")


def parse_posted_on(text: str | None, now: datetime) -> datetime | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago' -> date."""
    m = _POSTED_RE.search(text or "")
    if not m:
        return None
    word = m.group(1).lower()
    days = 0 if word == "today" else 1 if word == "yesterday" else int(m.group(2))
    return (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)


def _job_id(path: str) -> str:
    # ".../Senior-Software-Developer_JR2022425" -> "JR2022425" (the requisition id)
    m = _REQ_ID_RE.search(path)
    return m.group(1) if m else hashlib.sha256(path.encode()).hexdigest()[:24]


class WorkdaySource(Source):
    name = "workday"
    needs_detail = True

    @staticmethod
    def _urls(company: Company) -> tuple[str, str]:
        tenant, dc, site = company.slug.split(".", 2)  # validated in settings.Company
        host = f"https://{tenant}.{dc}.myworkdayjobs.com"
        return f"{host}/wday/cxs/{tenant}/{site}", f"{host}/{site}"

    async def fetch(self, company: Company) -> Listing:
        api, public = self._urls(company)
        now = datetime.now(timezone.utc)
        total: int | None = None

        async def get_page(i: int):
            nonlocal total
            data = await self.http.post_json(f"{api}/jobs", {
                "appliedFacets": {}, "limit": PAGE_SIZE, "offset": i * PAGE_SIZE, "searchText": "",
            })
            items = job_list(data, "jobPostings", self.name)
            if i == 0 and isinstance(data.get("total"), int):
                total = data["total"]  # only the first page carries the real total
            more = len(items) == PAGE_SIZE and (total is None or (i + 1) * PAGE_SIZE < total)
            return [(p, parse_posted_on(p.get("postedOn"), now)) for p in items], more

        s = self.http.s
        raws, complete = await page_newest_first(
            get_page, max_pages=s.max_listing_pages, max_age=timedelta(days=s.max_job_age_days), now=now)

        jobs = []
        for p in raws:
            path = p.get("externalPath") or ""
            if not _PATH_RE.match(path) or "/../" in f"{path}/":
                continue
            location = clean_line(p.get("locationsText"))
            if _MULTI_LOCATION_RE.match(location):
                location = ""  # "3 Locations": the real list comes with the detail
            job = self.make_job(
                company,
                external_id=_job_id(path),
                title=clean_line(p.get("title")),
                url=public + path,
                location=location,
                remote=looks_remote(location, p.get("remoteType") or ""),
                posted_at=parse_posted_on(p.get("postedOn"), now),
            )
            if job:
                jobs.append(job)
        return Listing(jobs, complete=complete)

    async def is_open(self, company: Company, external_id: str, url: str) -> bool | None:
        api, public = self._urls(company)
        if not url.startswith(public + "/job/"):
            return None
        try:
            data = await self.http.get_json(api + url.removeprefix(public))
        except NotFound:
            return False
        info = data.get("jobPostingInfo") if isinstance(data, dict) else None
        if not isinstance(info, dict):
            return None
        return info.get("posted") is not False

    async def fetch_detail(self, company: Company, job: Job) -> Job:
        api, public = self._urls(company)
        data = await self.http.get_json(api + job.url.removeprefix(public))
        info = data.get("jobPostingInfo") if isinstance(data, dict) else None
        if not isinstance(info, dict):
            raise FetchError(f"unexpected workday detail response for {job.url}")
        places = [info.get("location")] + list(info.get("additionalLocations") or [])
        location = "; ".join(clean_line(p) for p in places if isinstance(p, str) and p.strip())
        country = clean_line((info.get("country") or {}).get("descriptor"))
        if country and country.lower() not in location.lower():
            location = f"{location} ({country})" if location else country
        try:
            return Job.model_validate({
                **job.model_dump(),
                "location": location or job.location,
                "remote": job.remote or looks_remote(location, info.get("remoteType") or ""),
                "description": html_to_text(info.get("jobDescription")),
                "posted_at": parse_iso(info.get("startDate")) or job.posted_at,
            })
        except ValidationError as e:
            raise FetchError(f"malformed workday detail for {job.url}") from e
