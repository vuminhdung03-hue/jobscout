"""Command line entry point: `jobscout run | list | check`."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .export import write_site
from .filters import default_chain
from .http import SafeHTTP
from .pipeline import Pipeline
from .settings import Settings, load_companies, load_profile
from .sources import build_sources
from .storage import Repository, make_engine


def _fmt_job(title, company, location, url, posted_at=None) -> str:
    when = f" · posted {posted_at:%b %d}" if posted_at else ""
    return f"  • {title} — {company} ({location or 'n/a'}){when}\n    {url}"


async def _run(settings: Settings) -> int:
    companies = load_companies(settings.companies_file)
    profile = load_profile(settings.profile_file)
    repo = Repository(make_engine(settings.database_url))
    async with SafeHTTP(settings) as http:
        pipe = Pipeline(build_sources(http), default_chain(settings, profile), repo)
        report = await pipe.run(companies)

    print(f"\nNew matching jobs: {len(report.new_accepted)}")
    for j in report.new_accepted:
        print(_fmt_job(j.title, j.company, j.location, j.url, j.posted_at))
    if report.new_review:
        print(f"\nNeeds a look ({len(report.new_review)}):")
        for j, reasons in report.new_review:
            print(_fmt_job(j.title, j.company, j.location, j.url))
            for r in reasons:
                print(f"      ↳ {r}")
    print("\nStats:", ", ".join(f"{k}={v}" for k, v in report.stats.items()))
    for e in report.errors:
        print("  ! ", e, file=sys.stderr)
    return 0 if report.stats["companies_ok"] else 1


def _list(settings: Settings, args) -> int:
    repo = Repository(make_engine(settings.database_url))
    since = datetime.now(timezone.utc) - timedelta(days=args.days)
    rows = repo.list_jobs(decision=args.status, since=since, include_closed=args.closed)
    print(f"{len(rows)} jobs ({args.status}, last {args.days}d)")
    for r in rows:
        print(_fmt_job(r.title, r.company, r.location, r.url, r.posted_at))
        if args.status != "accepted":
            for reason in r.reasons:
                print(f"      ↳ {reason}")
    return 0


def _check(settings: Settings) -> int:
    companies = load_companies(settings.companies_file)
    profile = load_profile(settings.profile_file)
    print(f"OK: {len(companies)} companies, {len(profile.title_include)} title keywords, "
          f"db={settings.database_url.split('://')[0]}, "
          f"gemini key {'set' if settings.gemini_api_key else 'not set'}")
    return 0


def _export(settings: Settings, args) -> int:
    repo = Repository(make_engine(settings.database_url))
    now = datetime.now(timezone.utc)
    index = write_site(repo.site_snapshot(now), Path(args.out), now)
    print(f"wrote {index}")
    return 0


def _prune(settings: Settings, args) -> int:
    repo = Repository(make_engine(settings.database_url))
    jobs, runs = repo.prune(datetime.now(timezone.utc), closed_days=args.closed_days)
    print(f"pruned {jobs} jobs closed over {args.closed_days} days ago and {runs} old run records")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jobscout")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="crawl all boards and report new matches")
    lp = sub.add_parser("list", help="show stored jobs")
    lp.add_argument("--status", default="accepted", choices=["accepted", "review", "rejected"])
    lp.add_argument("--days", type=int, default=7)
    lp.add_argument("--closed", action="store_true", help="include closed postings")
    sub.add_parser("check", help="validate config files")
    ep = sub.add_parser("export", help="write the website (index.html + jobs.json)")
    ep.add_argument("--out", default="site", help="output folder (default: site)")
    pp = sub.add_parser("prune", help="delete long-closed jobs and old run records")
    pp.add_argument("--closed-days", type=int, default=90)
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        settings = Settings()
        if args.cmd == "run":
            return asyncio.run(_run(settings))
        if args.cmd == "list":
            return _list(settings, args)
        if args.cmd == "export":
            return _export(settings, args)
        if args.cmd == "prune":
            return _prune(settings, args)
        return _check(settings)
    except (OSError, ValueError, yaml.YAMLError) as e:
        # Config problems (missing file, bad YAML, invalid company entry): a clear
        # message instead of a traceback. pydantic's ValidationError is a ValueError.
        print(f"jobscout: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
