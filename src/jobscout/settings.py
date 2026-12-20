"""Runtime settings (env / .env) and YAML config loading, all validated."""
from __future__ import annotations

import re
from enum import Enum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
SUBDOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
# https://<tenant>.<wdN>.myworkdayjobs.com/[<locale>/]<site>[/...]
WORKDAY_URL_RE = re.compile(
    r"^https://(?P<tenant>[a-z0-9][a-z0-9-]{0,62})\.(?P<dc>wd\d{1,3})\.myworkdayjobs\.com"
    r"/(?:[a-z]{2}-[A-Z]{2}/)?(?P<site>[A-Za-z0-9_-]{1,100})(?:/.*)?$"
)


class Settings(BaseSettings):
    """Secrets and tunables. Read from env vars prefixed JOBSCOUT_ or a .env file."""

    model_config = SettingsConfigDict(env_prefix="JOBSCOUT_", env_file=".env", extra="ignore")

    database_url: str = "sqlite:///data/jobscout.db"
    companies_file: Path = Path("config/companies.yaml")
    profile_file: Path = Path("config/profile.yaml")

    http_timeout: float = Field(20.0, gt=0, le=120)
    max_concurrency: int = Field(8, ge=1, le=64)
    max_retries: int = Field(3, ge=0, le=10)
    max_response_bytes: int = Field(25_000_000, ge=10_000)
    user_agent: str = "jobscout/0.1 (personal job search tool)"

    # Boards that list newest first (Workday, SmartRecruiters) are paged only until
    # postings get older than max_job_age_days, and at most this many pages per run.
    max_listing_pages: int = Field(25, ge=1, le=200)
    # Boards whose listing has no descriptions need one request per job. Only new jobs
    # that pass the title/freshness filters get one; the rest wait for the next run.
    max_details_per_board: int = Field(30, ge=1, le=500)

    max_job_age_days: int = Field(30, ge=1)
    scam_reject_threshold: float = Field(0.5, gt=0, le=1)

    gemini_api_key: SecretStr | None = None  # SecretStr never prints its value


class ATS(str, Enum):
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    WORKDAY = "workday"
    SMARTRECRUITERS = "smartrecruiters"
    WORKABLE = "workable"
    RECRUITEE = "recruitee"


class Company(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    ats: ATS
    slug: str = ""
    url: str | None = None  # Workday only: the careers page URL; slug is derived from it

    @model_validator(mode="before")
    @classmethod
    def _workday_slug_from_url(cls, data):
        # Workday boards are addressed by tenant + data center + site, e.g.
        # https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite -> "nvidia.wd5.NVIDIAExternalCareerSite"
        if isinstance(data, dict) and data.get("ats") == ATS.WORKDAY.value and data.get("url"):
            m = WORKDAY_URL_RE.match(str(data["url"]).strip())
            if not m:
                raise ValueError(f"workday url {data['url']!r} should look like "
                                 "https://<company>.wd5.myworkdayjobs.com/<SiteName>")
            data = {**data, "slug": f"{m['tenant']}.{m['dc']}.{m['site']}"}
        return data

    @model_validator(mode="after")
    def _slug_fits_ats(self) -> "Company":
        if self.ats == ATS.WORKDAY:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.wd\d{1,3}\.[A-Za-z0-9_-]+", self.slug):
                raise ValueError("workday companies need url: https://<company>.wd5.myworkdayjobs.com/<SiteName>")
        elif self.url is not None:
            raise ValueError(f"'url' is only used for workday; set 'slug' for {self.ats.value}")
        elif not self.slug:
            raise ValueError(f"{self.ats.value} companies need a 'slug'")
        if self.ats == ATS.RECRUITEE and not SUBDOMAIN_RE.match(self.slug):
            # The slug becomes a hostname: <slug>.recruitee.com
            raise ValueError(f"invalid recruitee slug {self.slug!r}: lowercase letters, digits and - only")
        return self

    @field_validator("slug")
    @classmethod
    def _safe_slug(cls, v: str) -> str:
        # Slugs go into URLs, so only allow a strict character set.
        if not SLUG_RE.match(v):
            raise ValueError(f"invalid slug {v!r}: letters, digits, _ . - only")
        return v


class Profile(BaseModel):
    title_include: list[str] = []
    title_exclude: list[str] = []
    locations: list[str] = []
    allow_remote: bool = True
    keep_unknown_location: bool = True

    @field_validator("title_include", "title_exclude", "locations")
    @classmethod
    def _lower(cls, v: list[str]) -> list[str]:
        return [s.strip().lower() for s in v if s.strip()]


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)  # safe_load: never executes YAML tags
    return data or {}


def load_companies(path: Path) -> list[Company]:
    raw = _load_yaml(path).get("companies", [])
    companies = [Company.model_validate(c) for c in raw]
    seen: set[tuple[str, str]] = set()
    names: dict[tuple[str, str], str] = {}
    unique = []
    for c in companies:
        key = (c.ats.value, c.slug.lower())
        if key in seen:
            continue  # exact same board listed twice: harmless, keep one
        # Stored jobs are tracked per (ats, company name), so two boards sharing a
        # name would each mark the other's jobs as closed on every run.
        name_key = (c.ats.value, c.name.strip().lower())
        if name_key in names:
            raise ValueError(
                f"{path}: boards '{names[name_key]}' and '{c.slug}' are both named {c.name!r} "
                f"on {c.ats.value}; give each board a distinct name (e.g. '{c.name} ({c.slug})')"
            )
        seen.add(key)
        names[name_key] = c.slug
        unique.append(c)
    return unique


def load_profile(path: Path) -> Profile:
    return Profile.model_validate(_load_yaml(path))
