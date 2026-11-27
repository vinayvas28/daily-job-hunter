"""Discovered-jobs pages (read-only in Phase 2)."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, render_template, request
from sqlalchemy import func, select

from app.db import session_scope
from app.models import Job
from app.routes.auth import login_required

bp = Blueprint("jobs", __name__, url_prefix="/jobs")
PAGE_SIZE = 50


@bp.route("/")
@login_required
def index():
    show_inactive = request.args.get("inactive") == "1"
    priority = request.args.get("priority")
    page = max(request.args.get("page", 1, type=int), 1)

    stmt = select(Job)
    if not show_inactive:
        stmt = stmt.where(Job.is_active.is_(True))
    if priority in {"primary", "secondary"}:
        stmt = stmt.where(Job.role_priority == priority)

    with session_scope(current_app.extensions["db_session_factory"]) as db:
        total = db.scalar(select(func.count()).select_from(stmt.subquery()))
        jobs = db.scalars(
            stmt.order_by(Job.posted_at.desc().nulls_last(), Job.id.desc())
            .offset((page - 1) * PAGE_SIZE)
            .limit(PAGE_SIZE)
        ).all()
        return render_template(
            "jobs/index.html", jobs=jobs, total=total, page=page, page_size=PAGE_SIZE,
            show_inactive=show_inactive, priority=priority,
        )


@bp.route("/<int:job_id>")
@login_required
def detail(job_id: int):
    with session_scope(current_app.extensions["db_session_factory"]) as db:
        job = db.get(Job, job_id)
        if job is None:
            abort(404)
        return render_template("jobs/detail.html", job=job)
