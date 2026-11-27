"""Module D: pick the day's best new opportunities. Deterministic, no model.

Eligible: active, still DISCOVERED, never emailed, and with a verified
(Python-scored) analysis scoring at least ``min_score``. Ranked by score, then
newest posting. Returns up to ``size`` jobs; fewer (or none) is a valid
answer: listings are never padded or invented to reach the target.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Job, JobAnalysis, JobStatus
from app.services.ai_analysis.service import latest_analysis_ids


@dataclass(frozen=True)
class ShortlistResult:
    picks: list[tuple[Job, JobAnalysis]]
    below_min_score: int     # analysed + eligible, but scored under the threshold
    not_analysed: int        # new jobs that have no verified analysis yet


def _new_jobs():
    return select(Job).where(Job.is_active.is_(True), Job.status == JobStatus.DISCOVERED, Job.emailed_at.is_(None))


def select_shortlist(session: Session, size: int, min_score: int) -> ShortlistResult:
    latest = latest_analysis_ids()
    base = (
        select(Job, JobAnalysis)
        .join(latest, latest.c.job_id == Job.id)
        .join(JobAnalysis, JobAnalysis.id == latest.c.analysis_id)
        .where(Job.is_active.is_(True), Job.status == JobStatus.DISCOVERED, Job.emailed_at.is_(None))
    )
    picks = session.execute(
        base.where(JobAnalysis.overall_score >= min_score)
        .order_by(JobAnalysis.overall_score.desc(), Job.posted_at.desc().nulls_last(), Job.id)
        .limit(size)
    ).all()  # rows unpack as (job, analysis)
    below = session.scalar(
        select(func.count()).select_from(base.where(JobAnalysis.overall_score < min_score).subquery())
    )
    analysed_ids = select(latest.c.job_id)
    not_analysed = session.scalar(
        select(func.count()).select_from(_new_jobs().where(Job.id.not_in(analysed_ids)).subquery())
    )
    return ShortlistResult(list(picks), below or 0, not_analysed or 0)
