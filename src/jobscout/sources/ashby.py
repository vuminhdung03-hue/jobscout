from __future__ import annotations

from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Source, job_list, looks_remote, parse_iso


class AshbySource(Source):
    name = "ashby"
    BASE = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

    async def fetch(self, company: Company) -> list[Job]:
        data = await self.http.get_json(self.BASE.format(slug=company.slug),
                                        {"includeCompensation": "true"})
        jobs = []
        for j in job_list(data, "jobs", self.name):
            if not j.get("id") or not j.get("jobUrl"):
                continue
            if j.get("isListed") is False:
                continue
            location = clean_line(j.get("location"))
            desc = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))
            smin = smax = cur = None
            for comp in ((j.get("compensation") or {}).get("summaryComponents") or []):
                if comp.get("compensationType") == "Salary":
                    smin, smax, cur = comp.get("minValue"), comp.get("maxValue"), comp.get("currencyCode")
                    break
            job = self.make_job(
                company,
                external_id=str(j["id"]),
                title=clean_line(j.get("title")),
                url=j["jobUrl"],
                location=location,
                remote=bool(j.get("isRemote")) or looks_remote(location),
                department=clean_line(j.get("department")),
                description=html_to_text(desc) if "<" in (desc or "") else (desc or "")[:50_000],
                posted_at=parse_iso(j.get("publishedAt")),
                salary_min=smin, salary_max=smax, salary_currency=cur,
            )
            if job:
                jobs.append(job)
        return jobs
