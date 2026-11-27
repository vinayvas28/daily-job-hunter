"""The normalised, source-independent shape of a job posting.

Every source client converts its own JSON into this dataclass, so everything
downstream (matching, dedup, storage) only knows one format.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class Salary:
    min_amount: float | None = None
    max_amount: float | None = None
    currency: str | None = None
    interval: str | None = None
    text: str | None = None


@dataclass
class JobPosting:
    source: str
    board_token: str
    external_id: str
    company: str
    title: str
    url: str
    apply_url: str | None = None
    locations: list[str] = field(default_factory=list)
    is_remote: bool = False
    description: str = ""
    posted_at: datetime | None = None
    department: str | None = None
    employment_type: str | None = None
    salary: Salary | None = None

    @property
    def location_display(self) -> str:
        return " / ".join(self.locations)[:500]
