from __future__ import annotations

from ..models import Job
from ..settings import Company
from ..text import clean_line, html_to_text
from .base import Source, job_list, looks_remote, parse_epoch_ms


class LeverSource(Source):
    name = "lever"
    BASE = "https://api.lever.co/v0/postings/{slug}"

    async def fetch(self, company: Company) -> list[Job]:
        data = await self.http.get_json(self.BASE.format(slug=company.slug), {"mode": "json"})
        jobs = []
        for j in job_list(data, None, self.name):
            if not j.get("id") or not j.get("hostedUrl"):
                continue
            cats = j.get("categories") or {}
            location = clean_line(cats.get("location"))
            sections = [j.get("descriptionPlain") or ""]
            for lst in j.get("lists") or []:
                sections.append(clean_line(lst.get("text")))
                sections.append(html_to_text(lst.get("content")))
            sections.append(j.get("additionalPlain") or "")
            salary = j.get("salaryRange") or {}
            job = self.make_job(
                company,
                external_id=str(j["id"]),
                title=clean_line(j.get("text")),
                url=j["hostedUrl"],
                location=location,
                remote=(j.get("workplaceType") == "remote") or looks_remote(location),
                department=clean_line(cats.get("team")),
                description=html_to_text("\n".join(s for s in sections if s)),
                posted_at=parse_epoch_ms(j.get("createdAt")),
                salary_min=salary.get("min"),
                salary_max=salary.get("max"),
                salary_currency=salary.get("currency"),
            )
            if job:
                jobs.append(job)
        return jobs
