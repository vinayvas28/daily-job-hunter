"""Discovered-jobs pages with Claude analysis (read-only)."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, render_template, request
from sqlalchemy import func, select

from app.db import session_scope
from app.models import AnalysisStatus, Job, JobAnalysis
from app.routes.auth import login_required
from app.services.ai_analysis import current_analysis
from app.services.ai_analysis.scoring import LABELS

bp = Blueprint("jobs", __name__, url_prefix="/jobs")
PAGE_SIZE = 50


def _latest_ok_analysis_ids():
    """Subquery: newest OK analysis id per job (ids grow over time)."""
    return (
        select(JobAnalysis.job_id, func.max(JobAnalysis.id).label("analysis_id"))
        .where(JobAnalysis.status == AnalysisStatus.OK, JobAnalysis.scoring_version.is_not(None))
        .group_by(JobAnalysis.job_id)
        .subquery()
    )


@bp.route("/")
@login_required
def index():
    show_inactive = request.args.get("inactive") == "1"
    priority = request.args.get("priority")
    sort = request.args.get("sort", "score")
    page = max(request.args.get("page", 1, type=int), 1)

    latest = _latest_ok_analysis_ids()
    stmt = (
        select(Job, JobAnalysis.overall_score)
        .outerjoin(latest, latest.c.job_id == Job.id)
        .outerjoin(JobAnalysis, JobAnalysis.id == latest.c.analysis_id)
    )
    if not show_inactive:
        stmt = stmt.where(Job.is_active.is_(True))
    if priority in {"primary", "secondary"}:
        stmt = stmt.where(Job.role_priority == priority)
    if sort == "score":
        stmt = stmt.order_by(JobAnalysis.overall_score.desc().nulls_last(), Job.posted_at.desc().nulls_last())
    else:
        sort = "posted"
        stmt = stmt.order_by(Job.posted_at.desc().nulls_last(), Job.id.desc())

    with session_scope(current_app.extensions["db_session_factory"]) as db:
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = db.execute(stmt.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
        return render_template(
            "jobs/index.html", rows=rows, total=total, page=page, page_size=PAGE_SIZE,
            show_inactive=show_inactive, priority=priority, sort=sort,
        )


@bp.route("/<int:job_id>")
@login_required
def detail(job_id: int):
    with session_scope(current_app.extensions["db_session_factory"]) as db:
        job = db.get(Job, job_id)
        if job is None:
            abort(404)
        analysis = current_analysis(db, job_id)
        evidence = list(analysis.evidence) if analysis else []
        return render_template("jobs/detail.html", job=job, analysis=analysis, evidence=evidence, labels=LABELS)
