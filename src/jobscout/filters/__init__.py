"""Filter chain. Order matters: cheap, high-rejection filters go first."""
from __future__ import annotations

from ..models import Decision, Evaluation, Job, Verdict
from ..settings import Profile, Settings
from .base import Filter
from .citizenship import CitizenshipFilter
from .freshness import FreshnessFilter
from .profile import LocationFilter, TitleFilter
from .scam import ScamFilter


def default_chain(settings: Settings, profile: Profile) -> list[Filter]:
    return [
        TitleFilter(profile),
        LocationFilter(profile),
        FreshnessFilter(settings.max_job_age_days),
        CitizenshipFilter(),
        ScamFilter(settings.scam_reject_threshold),
    ]


def evaluate(job: Job, chain: list[Filter], *, stop_on_reject: bool = True) -> Evaluation:
    results = []
    for f in chain:
        r = f.evaluate(job)
        results.append(r)
        if r.verdict == Verdict.REJECT and stop_on_reject:
            return Evaluation(decision=Decision.REJECTED, results=results)
    if any(r.verdict == Verdict.REJECT for r in results):
        decision = Decision.REJECTED
    elif any(r.verdict == Verdict.REVIEW for r in results):
        decision = Decision.REVIEW
    else:
        decision = Decision.ACCEPTED
    return Evaluation(decision=decision, results=results)


__all__ = ["Filter", "default_chain", "evaluate"]
