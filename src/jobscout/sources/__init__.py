"""Registry: ATS name -> adapter class."""
from __future__ import annotations

from ..http import SafeHTTP
from .ashby import AshbySource
from .base import Listing, Source
from .greenhouse import GreenhouseSource
from .lever import LeverSource
from .recruitee import RecruiteeSource
from .smartrecruiters import SmartRecruitersSource
from .workable import WorkableSource
from .workday import WorkdaySource

REGISTRY: dict[str, type[Source]] = {
    cls.name: cls for cls in (GreenhouseSource, LeverSource, AshbySource, WorkdaySource,
                              SmartRecruitersSource, WorkableSource, RecruiteeSource)
}


def build_sources(http: SafeHTTP) -> dict[str, Source]:
    return {name: cls(http) for name, cls in REGISTRY.items()}


__all__ = ["REGISTRY", "Listing", "Source", "build_sources"]
