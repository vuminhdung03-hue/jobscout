"""Repost detection: when a re-listed role is surfaced again and when it is suppressed."""
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from jobscout.models import Decision, Evaluation, Job
from jobscout.storage import Repository, make_engine
from jobscout.storage.db import JobRow

from conftest import NOW


def posting(external_id):
    # same company + title + location => same fingerprint
    return Job(source="greenhouse", company="Acme", external_id=external_id,
               title="Software Engineer", url=f"https://x/{external_id}", location="New York")


@pytest.fixture
def repo(settings):
    return Repository(make_engine(settings.database_url))


def store(repo, job, decision, when):
    with Session(repo.engine) as s, s.begin():
        return repo.upsert(s, job, Evaluation(decision=decision), when)


def close(repo, uid, when):
    with Session(repo.engine) as s, s.begin():
        s.get(JobRow, uid).closed_at = when


def is_repost(repo, uid):
    with Session(repo.engine) as s:
        return s.get(JobRow, uid).is_repost


@pytest.mark.parametrize("old_decision, closed_days_ago, alerted", [
    (Decision.REJECTED, None, True),    # was never shown (e.g. stale), now passes: alert
    (Decision.ACCEPTED, None, False),   # same role still open and already shown: ghost repost
    (Decision.REVIEW, None, False),
    (Decision.ACCEPTED, 5, False),      # closed and re-listed days later: churn, not news
    (Decision.ACCEPTED, 60, True),      # closed two months ago: a genuinely new opening
])
def test_repost_alerting(repo, old_decision, closed_days_ago, alerted):
    then = NOW - timedelta(days=90)
    assert store(repo, posting("old"), old_decision, then) is True
    if closed_days_ago is not None:
        close(repo, "greenhouse:acme:old", NOW - timedelta(days=closed_days_ago))

    assert store(repo, posting("new"), Decision.ACCEPTED, NOW) is alerted
    assert is_repost(repo, "greenhouse:acme:new")       # always recorded as a ghost-job signal
