"""Workable: apply.workable.com/<slug>. One request returns every job with its description."""
from __future__ import annotations

from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Source, job_list, looks_remote, parse_iso


def _location(j: dict) -> str:
    places = [
        ", ".join(clean_line(p.get(k)) for k in ("city", "region", "country") if p.get(k))
        for p in (j.get("locations") or []) if isinstance(p, dict) and not p.get("hidden")
    ]
    places = [p for p in places if p]
    if places:
        return "; ".join(dict.fromkeys(places))
    return ", ".join(clean_line(j.get(k)) for k in ("city", "state", "country") if j.get(k))


class WorkableSource(Source):
    name = "workable"
    BASE = "https://apply.workable.com/api/v1/widget/accounts/{slug}"

    async def fetch(self, company: Company) -> list[Job]:
        data = await self.http.get_json(self.BASE.format(slug=company.slug), {"details": "true"})
        jobs = []
        for j in job_list(data, "jobs", self.name):
            if not j.get("shortcode") or not j.get("url"):
                continue
            location = _location(j)
            job = self.make_job(
                company,
                external_id=str(j["shortcode"]),
                title=clean_line(j.get("title")),
                url=j["url"],
                location=location,
                remote=bool(j.get("telecommuting")) or looks_remote(location),
                department=clean_line(j.get("department")),
                description=html_to_text(j.get("description")),
                posted_at=parse_iso(j.get("published_on") or j.get("created_at")),
            )
            if job:
                jobs.append(job)
        return jobs
