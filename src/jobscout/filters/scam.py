"""Rule-based scam score. Each signal adds weight; reject above a threshold."""
from __future__ import annotations

import re

from ..models import FilterResult, Job
from .base import Filter

# (name, weight, pattern)
SIGNALS: list[tuple[str, float, re.Pattern]] = [(n, w, re.compile(p, re.I)) for n, w, p in [
    ("personal email",   0.35, r"[\w.+-]+@(?:gmail|yahoo|hotmail|outlook|aol|proton(?:mail)?)\.(?:com|me)"),
    ("chat app contact", 0.4,  r"\b(?:telegram|whatsapp|signal app|wickr|google hangouts)\b"),
    ("upfront payment",  0.6,  r"\b(?:pay|purchase|buy)\b.{0,40}\b(?:training|equipment|starter kit|software license)\b"),
    # The next two signals only fire when the text asks the applicant to do or give
    # something. Fintech and KYC postings (Stripe, Ramp, ...) routinely mention wire
    # transfers, bitcoin, gift cards or SSNs as the product, and one bare mention used
    # to be enough to reject them.
    ("check/money flow", 0.6,  r"\b(?:deposit (?:a |the |this )?check|cashier'?s check"
                               r"|(?:buy|purchase|send)\b.{0,30}\bgift cards?"
                               r"|(?:paid|pay you|pay your|salary)\b.{0,20}\b(?:in|via|with) (?:bitcoin|crypto(?:currency)?)"
                               r"|(?:send|wire|transfer)\b.{0,30}\b(?:remaining|excess|leftover) (?:funds|balance|amount))\b"),
    ("personal info ask",0.5,  r"\b(?:(?:send|provide|submit|share|email|text|give)(?: us| me| the recruiter)?(?: with)?"
                               r"|(?:we|i) (?:need|require))"
                               r" (?:a copy of )?your (?:\w+ ){0,2}?"
                               r"(?:social security|ssn\b|bank account|routing number)"),
    ("too good",         0.25, r"\b(?:no experience (?:needed|required)|earn \$?\d{3,}[, ]?\d*\s*(?:per|a|/)\s*(?:day|week))\b"),
    ("urgency",          0.15, r"\b(?:act now|immediate start|limited spots|apply today only)\b"),
]]
MIN_DESCRIPTION_CHARS = 200


class ScamFilter(Filter):
    name = "scam"

    def __init__(self, threshold: float = 0.5) -> None:
        self.threshold = threshold

    def evaluate(self, job: Job) -> FilterResult:
        text = f"{job.title}\n{job.description}"
        hits, score = [], 0.0
        for name, weight, rx in SIGNALS:
            if rx.search(text):
                hits.append(name)
                score += weight
        if len(job.description) < MIN_DESCRIPTION_CHARS:
            hits.append("very short description")
            score += 0.2
        score = round(min(score, 1.0), 2)
        if score >= self.threshold:
            return self.reject(f"scam signals: {', '.join(hits)}", score)
        if hits:
            return self.review(f"weak signals: {', '.join(hits)}", score) if score >= self.threshold / 2 \
                else self.ok(f"minor: {', '.join(hits)}", score)
        return self.ok("clean", score)
