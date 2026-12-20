from __future__ import annotations

from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Source, job_list, looks_remote, parse_iso


class GreenhouseSource(Source):
    name = "greenhouse"
    BASE = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"

    async def fetch(self, company: Company) -> list[Job]:
        data = await self.http.get_json(self.BASE.format(slug=company.slug), {"content": "true"})
        jobs = []
        for j in job_list(data, "jobs", self.name):
            if not j.get("id") or not j.get("absolute_url"):
                continue
            location = clean_line((j.get("location") or {}).get("name"))
            depts = j.get("departments") or []
            job = self.make_job(
                company,
                external_id=str(j["id"]),
                title=clean_line(j.get("title")),
                url=j["absolute_url"],
                location=location,
                remote=looks_remote(location),
                department=clean_line(depts[0].get("name")) if depts else "",
                description=html_to_text(j.get("content"), unescape_first=True),
                posted_at=parse_iso(j.get("first_published") or j.get("updated_at")),
            )
            if job:
                jobs.append(job)
        return jobs
