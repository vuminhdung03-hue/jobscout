"""Match job title and location against the user's profile.

Excluded words and locations match whole words: "lead" doesn't exclude "Leadership",
"usa" doesn't match "Jerusalem". Wanted title words match from the start of a word,
so "software engineer" also finds "Software Engineering Intern". A keyword can be
several words ("new york", "head of") or end in punctuation ("sr.").
"""
from __future__ import annotations

import re

from ..models import FilterResult, Job
from ..settings import Profile
from .base import Filter

# Words that only say "remote", not where. Whatever is left names a place.
_REMOTE_ONLY = re.compile(r"\b(?:remote|anywhere|worldwide|global|work from home|wfh|fully|first)\b")


# Boards often write US locations without a country ("San Francisco, California",
# "Austin, TX"). When the profile targets the US, state names and codes count too.
_US_TERMS = {"us", "usa", "united states", "united states of america"}
_US_STATES = [
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware",
    "florida", "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky",
    "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey", "new mexico",
    "new york", "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
    "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming", "district of columbia",
]
_US_STATE_RE = re.compile(r"(?<!\w)(?:" + "|".join(_US_STATES) + r")(?!\w)")
_US_CODE_RE = re.compile(  # ", TX" / ", CA 94107": case-sensitive, after a comma
    r",\s*(?:A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[DLNA]|K[SY]|LA|M[EDAINSOT]|N[EVHJMYCD]|O[HKR]|PA|RI|"
    r"S[CD]|T[NX]|UT|V[TA]|W[AVIY])(?![A-Za-z])")


def _in_us(location: str) -> bool:
    low = location.lower()
    return "canada" not in low and bool(_US_STATE_RE.search(low) or _US_CODE_RE.search(location))


def _words(terms: list[str], *, whole: bool = True) -> list[tuple[str, re.Pattern]]:
    end = r"(?!\w)" if whole else ""
    return [(t, re.compile(rf"(?<!\w){re.escape(t)}{end}")) for t in terms]


def _first_match(terms: list[tuple[str, re.Pattern]], text: str) -> str | None:
    return next((t for t, rx in terms if rx.search(text)), None)


class TitleFilter(Filter):
    name = "title"
    listing_safe = True

    def __init__(self, profile: Profile) -> None:
        self.inc = _words(profile.title_include, whole=False)
        self.exc = _words(profile.title_exclude)

    def evaluate(self, job: Job) -> FilterResult:
        t = job.title.lower()
        if bad := _first_match(self.exc, t):
            return self.reject(f"title has excluded word '{bad}'")
        if self.inc and not _first_match(self.inc, t):
            return self.reject("title doesn't match target roles")
        return self.ok()


class LocationFilter(Filter):
    name = "location"

    def __init__(self, profile: Profile) -> None:
        self.p = profile
        self.places = _words(profile.locations)
        self.wants_us = bool(_US_TERMS & set(profile.locations))

    def _targeted(self, location: str) -> bool:
        if not self.places or _first_match(self.places, location.lower()) is not None:
            return True
        return self.wants_us and _in_us(location)

    def evaluate(self, job: Job) -> FilterResult:
        loc = job.location.lower()
        if job.remote and self.p.allow_remote:
            # "Remote" / "Anywhere" is fine; "Remote, Tokyo" still has to be a targeted place.
            if not re.sub(r"\W+", "", _REMOTE_ONLY.sub(" ", loc)) or self._targeted(job.location):
                return self.ok("remote")
            return self.reject(f"remote, but in '{job.location}' (not targeted)")
        if not loc:
            return self.ok("unknown location") if self.p.keep_unknown_location \
                else self.reject("unknown location")
        if self._targeted(job.location):
            return self.ok()
        return self.reject(f"location '{job.location}' not targeted")
