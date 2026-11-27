"""Discovered job postings."""
from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


class JobStatus:
    """Lifecycle statuses (Module H). Only discovery uses DISCOVERED so far."""

    DISCOVERED = "DISCOVERED"
    SHORTLISTED = "SHORTLISTED"
    EMAILED = "EMAILED"
    APPLICATION_REQUESTED = "APPLICATION_REQUESTED"
    IN_PROGRESS = "IN_PROGRESS"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPLIED = "APPLIED"
    FAILED = "FAILED"
    MANUAL_ACTION_REQUIRED = "MANUAL_ACTION_REQUIRED"


PUBLIC_ID_RE = re.compile(r"^JOB-(\d+)$", re.IGNORECASE)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_job_source_external"),)

    id: Mapped[int] = mapped_column(primary_key=True)

    # Where it came from
    source: Mapped[str] = mapped_column(String(30), index=True)          # greenhouse | lever | ashby
    board_token: Mapped[str] = mapped_column(String(100), index=True)
    external_id: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(1000), unique=True)           # canonical
    apply_url: Mapped[str | None] = mapped_column(String(1000))
    dedup_key: Mapped[str] = mapped_column(String(500), unique=True)      # company|title

    # What it is
    company: Mapped[str] = mapped_column(String(200), index=True)
    title: Mapped[str] = mapped_column(String(300))
    department: Mapped[str | None] = mapped_column(String(200))
    employment_type: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")

    # Where
    location: Mapped[str] = mapped_column(String(500), default="")        # display string
    locations: Mapped[list[str]] = mapped_column(JSON, default=list)
    alternate_locations: Mapped[list[str]] = mapped_column(JSON, default=list)  # from collapsed duplicates
    is_remote: Mapped[bool] = mapped_column(Boolean, default=False)
    location_category: Mapped[str] = mapped_column(String(30))             # see location.LocationCategory
    preferred_location_rank: Mapped[int | None] = mapped_column(Integer)

    # Requirements and pay (None = not stated / not detected)
    experience_min_years: Mapped[float | None] = mapped_column(Float)
    experience_max_years: Mapped[float | None] = mapped_column(Float)
    experience_text: Mapped[str | None] = mapped_column(String(300))
    salary_min: Mapped[float | None] = mapped_column(Float)
    salary_max: Mapped[float | None] = mapped_column(Float)
    salary_currency: Mapped[str | None] = mapped_column(String(10))
    salary_interval: Mapped[str | None] = mapped_column(String(30))
    salary_text: Mapped[str | None] = mapped_column(String(300))

    # Why it matched
    matched_role: Mapped[str] = mapped_column(String(200))
    role_priority: Mapped[str] = mapped_column(String(20))                 # primary | secondary

    # Lifecycle
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default=JobStatus.DISCOVERED, index=True)
    shortlisted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    application_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def public_id(self) -> str:
        """Human-friendly ID used in emails and commands, e.g. JOB-007."""
        return f"JOB-{self.id:03d}"

    @staticmethod
    def parse_public_id(value: str) -> int | None:
        match = PUBLIC_ID_RE.match(value.strip())
        return int(match.group(1)) if match else None
