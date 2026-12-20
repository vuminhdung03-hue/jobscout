"""Reject jobs that require U.S. citizenship. Not mentioned = eligible."""
from __future__ import annotations

import re

from ..models import FilterResult, Job
from .base import Filter

# Leading \b: without it "thus persons" / "campus persons" match "us persons".
_US = r"\b(?:u\.?\s?s\.?(?:\s?a\.?)?|united\s+states)"

HARD_REJECT = [
    rf"(?:{_US})\s+citizenship\s+(?:is\s+)?(?:required|mandatory|needed)",
    rf"requires?\s+(?:{_US})\s+citizenship",
    rf"must\s+(?:be|hold)\s+(?:a\s+)?(?:{_US})\s+citizen",
    rf"(?:{_US})\s+citizens?\s+only",
    rf"only\s+(?:{_US})\s+citizens",
    r"\b(?:active|current|existing)\s+(?:secret|top\s+secret|ts(?:/sci)?)\b",
    r"\bts/sci\b",
    r"\bsecurity\s+clearance\s+(?:is\s+)?required\b",
    r"\b(?:requires?|must\s+(?:have|hold|possess))\s+(?:an?\s+)?(?:active\s+)?(?:security\s+)?clearance\b",
    r"\bpublic\s+trust\s+clearance\b",
    rf"\bitar\b",
    rf"(?:{_US})\s+persons?\b",
]
UNCLEAR = [
    r"\b(?:ability|able|eligible)\s+to\s+obtain\s+(?:and\s+maintain\s+)?(?:a\s+)?(?:security\s+)?clearance\b",
    r"\bexport\s+control",
    r"\bclearance\b",
]

_HARD = [re.compile(p, re.I) for p in HARD_REJECT]
_UNCLEAR = [re.compile(p, re.I) for p in UNCLEAR]


def _snippet(text: str, m: re.Match, pad: int = 60) -> str:
    s = text[max(0, m.start() - pad): m.end() + pad]
    return " ".join(s.split())


class CitizenshipFilter(Filter):
    name = "citizenship"

    def evaluate(self, job: Job) -> FilterResult:
        text = f"{job.title}\n{job.description}"
        for rx in _HARD:
            if m := rx.search(text):
                return self.reject(f"requires citizenship/clearance: “…{_snippet(text, m)}…”")
        for rx in _UNCLEAR:
            if m := rx.search(text):
                return self.review(f"possible citizenship requirement: “…{_snippet(text, m)}…”")
        return self.ok("not mentioned")
