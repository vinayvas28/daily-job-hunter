"""Store postings with three-level de-duplication.

Lookup order for an incoming posting:
  1. same (source, external_id)  -> the same posting seen again: refresh it
  2. same canonical URL          -> same posting under another ID: refresh it
  3. same company + title        -> same role posted again (another city or
                                    a repost): don't create a row, just note
                                    the extra location
  4. otherwise                   -> new job
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, true, update
from sqlalchemy.orm import Session

from app.models import Job
from app.services.job_discovery.dedup import canonical_url, dedup_key
from app.services.job_discovery.evaluation import Evaluation
from app.services.job_discovery.posting import JobPosting
from app.services.job_discovery.text import unique

NEW, UPDATED, DUPLICATE = "new", "updated", "duplicate"


def _apply(job: Job, posting: JobPosting, ev: Evaluation, now: datetime) -> None:
    """Copy current posting data onto the row (descriptions and titles do change)."""
    job.title = posting.title[:300]
    job.company = posting.company
    job.apply_url = posting.apply_url
    job.department = posting.department
    job.employment_type = posting.employment_type
    job.description = posting.description
    job.location = posting.location_display
    job.locations = posting.locations
    job.is_remote = posting.is_remote
    job.location_category = ev.location.category
    job.preferred_location_rank = ev.location.preferred_rank
    job.experience_min_years = ev.experience.min_years
    job.experience_max_years = ev.experience.max_years
    job.experience_text = ev.experience.text
    salary = posting.salary
    job.salary_min = salary.min_amount if salary else None
    job.salary_max = salary.max_amount if salary else None
    job.salary_currency = salary.currency if salary else None
    job.salary_interval = salary.interval if salary else None
    job.salary_text = (salary.text or None)[:300] if salary and salary.text else None
    job.matched_role = ev.role.role
    job.role_priority = ev.role.priority
    if posting.posted_at:
        job.posted_at = posting.posted_at
    job.last_seen_at = now
    job.is_active = True


def upsert_posting(session: Session, posting: JobPosting, ev: Evaluation, now: datetime) -> tuple[str, Job]:
    url = canonical_url(posting.url)
    key = dedup_key(posting.company, posting.title)

    job = session.scalars(
        select(Job).where(Job.source == posting.source, Job.external_id == posting.external_id)
    ).first() or session.scalars(select(Job).where(Job.url == url)).first()
    if job is not None:
        _apply(job, posting, ev, now)
        return UPDATED, job

    job = session.scalars(select(Job).where(Job.dedup_key == key)).first()
    upgrade = (job is not None and job.source == "naukri" and posting.source != "naukri"
               and job.status in ("DISCOVERED", "SHORTLISTED", "EMAILED"))
    if job is not None and (not job.is_active or upgrade):
        # Closed here but open elsewhere, or first seen in a Naukri alert and now found on the company's
        # own board (full details, and the assistant can prepare it): re-point the row at that posting.
        # The posting we tracked closed, but the same role is still open under
        # another posting: re-point the row at the live one.
        job.source, job.board_token, job.external_id, job.url = (
            posting.source, posting.board_token, posting.external_id, url,
        )
        _apply(job, posting, ev, now)
        return UPDATED, job
    if job is not None:
        extra = [loc for loc in posting.locations if loc.lower() not in {l.lower() for l in job.locations}]
        job.alternate_locations = unique([*job.alternate_locations, *extra])
        job.last_seen_at = now
        return DUPLICATE, job

    job = Job(
        source=posting.source,
        board_token=posting.board_token,
        external_id=posting.external_id,
        url=url,
        dedup_key=key,
        first_seen_at=now,
        alternate_locations=[],
    )
    _apply(job, posting, ev, now)
    session.add(job)
    session.flush()  # assign id (used for JOB-xxx) and surface constraint errors here
    return NEW, job


def deactivate_unseen(session: Session, source: str, board_token: str, seen_ids: set[str]) -> set[int]:
    """Mark jobs from a successfully fetched board inactive if they weren't seen.

    Only call this after a *successful* fetch, or a network error would make
    every job on the board look closed. Call it *before* upserting the board's
    postings, so a collapsed duplicate can take over a closed row in the same run.
    Returns the ids that were deactivated.
    """
    ids = set(
        session.scalars(
            select(Job.id)
            .where(Job.source == source, Job.board_token == board_token, Job.is_active.is_(True))
            .where(Job.external_id.not_in(seen_ids) if seen_ids else true())
        )
    )
    if ids:
        session.execute(update(Job).where(Job.id.in_(ids)).values(is_active=False))
    return ids
