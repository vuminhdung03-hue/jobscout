"""SmartRecruiters public postings API: api.smartrecruiters.com/v1/companies/<id>/postings.

The listing is newest first and has no descriptions, so it's read until postings get
older than max_job_age_days, and each new posting worth a look gets one detail request.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from ..http import FetchError, NotFound
from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Listing, Source, job_list, page_newest_first, parse_iso

PAGE_SIZE = 100  # the API's maximum
_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")  # ids go into the detail URL path
_SECTIONS = ("jobDescription", "qualifications", "additionalInformation", "companyDescription")


class SmartRecruitersSource(Source):
    name = "smartrecruiters"
    needs_detail = True
    BASE = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"

    async def fetch(self, company: Company) -> Listing:
        base = self.BASE.format(slug=company.slug)
        now = datetime.now(timezone.utc)

        async def get_page(i: int):
            data = await self.http.get_json(base, {"limit": PAGE_SIZE, "offset": i * PAGE_SIZE})
            items = job_list(data, "content", self.name)
            if i == 0 and not items:
                # SmartRecruiters answers an unknown company id with an empty 200, not a
                # 404. Treat "no postings" as an error so a typo never closes stored jobs.
                raise FetchError(f"SmartRecruiters returned no postings for '{company.slug}' "
                                 "(unknown company id, or none open)")
            total = data.get("totalFound")
            more = (i + 1) * PAGE_SIZE < total if isinstance(total, int) else len(items) == PAGE_SIZE
            return [(p, parse_iso(p.get("releasedDate"))) for p in items], more

        s = self.http.s
        raws, complete = await page_newest_first(
            get_page, max_pages=s.max_listing_pages, max_age=timedelta(days=s.max_job_age_days), now=now)

        jobs = []
        for p in raws:
            pid = str(p.get("id") or "")
            if not _ID_RE.match(pid):
                continue
            loc = p.get("location") or {}
            # fullLocation can have empty parts ("Aveiro, , Portugal")
            parts = clean_line(loc.get("fullLocation")).split(",")
            location = ", ".join(p.strip() for p in parts if p.strip()) or ", ".join(
                clean_line(loc.get(k)) for k in ("city", "region", "country") if loc.get(k))
            job = self.make_job(
                company,
                external_id=pid,
                title=clean_line(p.get("name")),
                url=f"https://jobs.smartrecruiters.com/{company.slug}/{pid}",
                location=location,
                remote=bool(loc.get("remote")),
                department=clean_line((p.get("function") or {}).get("label")
                                      or (p.get("department") or {}).get("label")),
                posted_at=parse_iso(p.get("releasedDate")),
            )
            if job:
                jobs.append(job)
        return Listing(jobs, complete=complete)

    async def is_open(self, company: Company, external_id: str, url: str) -> bool | None:
        if not _ID_RE.match(external_id):
            return None
        try:
            data = await self.http.get_json(f"{self.BASE.format(slug=company.slug)}/{external_id}")
        except NotFound:
            return False
        return data.get("active") is not False if isinstance(data, dict) else None

    async def fetch_detail(self, company: Company, job: Job) -> Job:
        data = await self.http.get_json(f"{self.BASE.format(slug=company.slug)}/{job.external_id}")
        sections = ((data.get("jobAd") or {}).get("sections") or {}) if isinstance(data, dict) else None
        if not isinstance(sections, dict):
            raise FetchError(f"unexpected smartrecruiters detail response for {job.url}")
        parts = [(sections.get(k) or {}) for k in _SECTIONS]
        html = "\n".join(f"<h3>{p.get('title') or ''}</h3>{p.get('text') or ''}"
                         for p in parts if isinstance(p, dict) and p.get("text"))
        url = data.get("postingUrl")
        try:
            return Job.model_validate({
                **job.model_dump(),
                "description": html_to_text(html),
                "url": url if isinstance(url, str) and url.startswith("https://jobs.smartrecruiters.com/")
                else job.url,
            })
        except ValidationError as e:
            raise FetchError(f"malformed smartrecruiters detail for {job.url}") from e
