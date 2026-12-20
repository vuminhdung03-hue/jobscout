"""All database access goes through here. Parameterized via the ORM (no SQL injection)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ..models import Decision, Evaluation, Job
from .db import JobRow, RunRow


def _utc(dt: datetime | None) -> datetime | None:
    """SQLite drops tzinfo; treat stored naive datetimes as UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class Repository:
    def __init__(self, engine: Engine, repost_window: timedelta = timedelta(days=30)) -> None:
        self.engine = engine
        self.repost_window = repost_window  # a repost of a role closed longer ago than this is new

    def upsert(self, s: Session, job: Job, ev: Evaluation, now: datetime) -> bool:
        """Insert or refresh a job. Returns True only if it's genuinely new."""
        cit = ev.result_for("citizenship")
        scam = ev.result_for("scam")
        fields = dict(
            fingerprint=job.fingerprint, source=job.source, company=job.company,
            external_id=job.external_id, title=job.title, url=job.url,
            location=job.location, remote=job.remote, department=job.department,
            description=job.description, posted_at=job.posted_at,
            salary_min=job.salary_min, salary_max=job.salary_max,
            salary_currency=job.salary_currency,
            decision=ev.decision.value, reasons=ev.reasons,
            citizenship=cit.verdict.value if cit else "",
            scam_score=scam.score if scam else None,
            last_seen=now, closed_at=None,
        )
        row = s.get(JobRow, job.uid)
        if row is not None:
            for k, v in fields.items():
                setattr(row, k, v)
            return False

        # Earlier postings of the same role (same company + title + location).
        # Rows first seen in this run are distinct openings listed side by side,
        # not reposts of each other.
        prior = s.execute(
            select(JobRow.decision, JobRow.closed_at)
            .where(JobRow.fingerprint == job.fingerprint, JobRow.first_seen < now)
        ).all()
        s.add(JobRow(uid=job.uid, first_seen=now, is_repost=bool(prior), **fields))
        return not any(self._already_surfaced(d, c, now) for d, c in prior)

    def _already_surfaced(self, decision: str, closed_at: datetime | None, now: datetime) -> bool:
        """Was this role already shown to the user, recently enough that a repost is noise?

        A role that was rejected before (e.g. stale, or the profile changed) was never
        shown, and one that closed long ago is a genuinely new opening.
        """
        if decision not in (Decision.ACCEPTED.value, Decision.REVIEW.value):
            return False
        return closed_at is None or _utc(closed_at) >= now - self.repost_window

    def close_missing(self, s: Session, source: str, company: str, seen_uids: set[str],
                      now: datetime) -> int:
        """Mark this board's open jobs that weren't seen in this crawl as closed.

        Only for complete listings; see Pipeline._verify_missing for partial ones.
        """
        stmt = (
            update(JobRow)
            .where(JobRow.source == source, JobRow.company == company,
                   JobRow.closed_at.is_(None), JobRow.uid.not_in(seen_uids or {""}))
            .values(closed_at=now)
        )
        return s.execute(stmt).rowcount or 0

    def unlisted_open_jobs(self, source: str, company: str, listed: set[str],
                           limit: int) -> list[tuple[str, str, str]]:
        """Open jobs of this board missing from a partial listing: (uid, external_id, url).

        Least recently confirmed first, so repeated runs rotate through all of them.
        """
        stmt = (select(JobRow.uid, JobRow.external_id, JobRow.url)
                .where(JobRow.source == source, JobRow.company == company,
                       JobRow.closed_at.is_(None), JobRow.uid.not_in(listed or {""}))
                .order_by(JobRow.last_seen.asc()).limit(limit))
        with Session(self.engine) as s:
            return [tuple(r) for r in s.execute(stmt)]

    def mark_checked(self, s: Session, gone: set[str], still_open: set[str], now: datetime) -> int:
        """Record per-job checks: close the gone ones, refresh last_seen on the rest."""
        if still_open:
            s.execute(update(JobRow).where(JobRow.uid.in_(still_open)).values(last_seen=now))
        if not gone:
            return 0
        return s.execute(update(JobRow).where(JobRow.uid.in_(gone), JobRow.closed_at.is_(None))
                         .values(closed_at=now)).rowcount or 0

    def stored_details(self, uids: list[str]) -> dict[str, dict]:
        """Detail fields already stored for these jobs (only rows that have a description)."""
        if not uids:
            return {}
        stmt = select(JobRow.uid, JobRow.description, JobRow.location, JobRow.remote,
                      JobRow.posted_at, JobRow.url).where(JobRow.uid.in_(uids), JobRow.description != "")
        with Session(self.engine) as s:
            return {r.uid: dict(description=r.description, location=r.location, remote=r.remote,
                                posted_at=_utc(r.posted_at), url=r.url)
                    for r in s.execute(stmt)}

    def list_jobs(self, decision: str | None = None, since: datetime | None = None,
                  include_closed: bool = False, limit: int = 200) -> list[JobRow]:
        stmt = select(JobRow).order_by(JobRow.first_seen.desc()).limit(limit)
        if decision:
            stmt = stmt.where(JobRow.decision == decision)
        if since:
            stmt = stmt.where(JobRow.first_seen >= since)
        if not include_closed:
            stmt = stmt.where(JobRow.closed_at.is_(None))
        with Session(self.engine) as s:
            rows = list(s.scalars(stmt))
            for r in rows:
                r.first_seen, r.posted_at = _utc(r.first_seen), _utc(r.posted_at)
                s.expunge(r)
            return rows

    def start_run(self, now: datetime) -> int:
        with Session(self.engine) as s, s.begin():
            run = RunRow(started_at=now)
            s.add(run)
            s.flush()
            return run.id

    def finish_run(self, run_id: int, stats: dict, errors: list[str], now: datetime) -> None:
        with Session(self.engine) as s, s.begin():
            run = s.get(RunRow, run_id)
            run.finished_at, run.stats, run.errors = now, stats, errors

    # --- website snapshot and housekeeping --------------------------------------------

    def site_snapshot(self, now: datetime, rejected_days: int = 7, limit: int = 2000) -> dict:
        """Everything the website shows, as plain data."""
        def job(r: JobRow) -> dict:
            return dict(uid=r.uid, title=r.title, company=r.company, location=r.location,
                        remote=r.remote, url=r.url, source=r.source, decision=r.decision,
                        reasons=r.reasons or [], is_repost=r.is_repost,
                        posted_at=_utc(r.posted_at), first_seen=_utc(r.first_seen),
                        salary_min=r.salary_min, salary_max=r.salary_max,
                        salary_currency=r.salary_currency)

        open_ = JobRow.closed_at.is_(None)
        with Session(self.engine) as s:
            shown = s.scalars(select(JobRow).where(open_, JobRow.decision.in_(
                [Decision.ACCEPTED.value, Decision.REVIEW.value]))
                .order_by(JobRow.first_seen.desc()).limit(limit)).all()
            rejected = s.scalars(select(JobRow).where(
                open_, JobRow.decision == Decision.REJECTED.value,
                JobRow.first_seen >= now - timedelta(days=rejected_days))
                .order_by(JobRow.first_seen.desc()).limit(limit)).all()
            last = s.scalars(select(RunRow).where(RunRow.finished_at.is_not(None))
                             .order_by(RunRow.id.desc()).limit(1)).first()
            baseline = s.scalar(select(func.min(RunRow.started_at)))
            return dict(
                jobs=[job(r) for r in [*shown, *rejected]],
                last_run=None if last is None else dict(
                    started_at=_utc(last.started_at), finished_at=_utc(last.finished_at),
                    stats=last.stats or {}, errors=last.errors or []),
                tracking_since=_utc(baseline),
            )

    def prune(self, now: datetime, closed_days: int = 90, keep_runs: int = 1000) -> tuple[int, int]:
        """Delete jobs closed more than `closed_days` ago and all but the newest runs.

        Keeps the database small enough to carry between GitHub Actions runs.
        """
        with Session(self.engine) as s, s.begin():
            jobs = s.execute(delete(JobRow).where(
                JobRow.closed_at < now - timedelta(days=closed_days))).rowcount or 0
            keep_from = s.scalar(select(RunRow.id).order_by(RunRow.id.desc())
                                 .offset(keep_runs - 1).limit(1))
            runs = 0
            if keep_from is not None:
                runs = s.execute(delete(RunRow).where(RunRow.id < keep_from)).rowcount or 0
        if self.engine.dialect.name == "sqlite":
            with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
                c.execute(text("VACUUM"))  # actually give the space back
        return jobs, runs
