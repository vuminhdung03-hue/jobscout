"""Recruitee: <slug>.recruitee.com. One request returns every offer with its description."""
from __future__ import annotations

from datetime import datetime

from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Source, job_list, looks_remote, parse_iso


def parse_recruitee_time(value: str | None) -> datetime | None:
    # "2026-12-15 10:26:39 UTC"
    return parse_iso(value.replace(" UTC", "+00:00") if isinstance(value, str) else None)


class RecruiteeSource(Source):
    name = "recruitee"
    BASE = "https://{slug}.recruitee.com/api/offers/"

    async def fetch(self, company: Company) -> list[Job]:
        data = await self.http.get_json(self.BASE.format(slug=company.slug))
        jobs = []
        for o in job_list(data, "offers", self.name):
            if not o.get("id") or not o.get("careers_url"):
                continue
            if o.get("status") not in (None, "published"):
                continue
            location = clean_line(o.get("location")) or ", ".join(
                clean_line(o.get(k)) for k in ("city", "state_name", "country") if o.get(k))
            salary = o.get("salary") or {}
            job = self.make_job(
                company,
                external_id=str(o["id"]),
                title=clean_line(o.get("title")),
                url=o["careers_url"],
                location=location,
                remote=bool(o.get("remote")) or looks_remote(location),
                department=clean_line(o.get("department")),
                description=html_to_text(f"{o.get('description') or ''}\n{o.get('requirements') or ''}"),
                posted_at=parse_recruitee_time(o.get("published_at") or o.get("created_at")),
                salary_min=salary.get("min"),
                salary_max=salary.get("max"),
                salary_currency=salary.get("currency"),
            )
            if job:
                jobs.append(job)
        return jobs
