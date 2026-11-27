"""Application history and status (Module H). Read-only in Phase 7; the action buttons
(approve, start/stop preparation) come with the manual execution controls in Phase 8."""
from __future__ import annotations

from pathlib import Path

from flask import Blueprint, abort, current_app, render_template, request, send_file
from sqlalchemy import func, or_, select

from app.db import session_scope
from app.models import Application, ApplicationRequest, Job, JobStatus
from app.routes.auth import login_required
from app.services.tracking import job_history

bp = Blueprint("applications", __name__, url_prefix="/applications")

GROUPS = {
    "attention": ("Needs you", [JobStatus.MANUAL_ACTION_REQUIRED, JobStatus.AWAITING_APPROVAL, JobStatus.FAILED]),
    "active": ("In progress", [JobStatus.APPLICATION_REQUESTED, JobStatus.IN_PROGRESS]),
    "applied": ("Applied", [JobStatus.APPLIED]),
}


@bp.route("/")
@login_required
def index():
    group = request.args.get("group")
    has_application = or_(Job.id.in_(select(Application.job_id)), Job.id.in_(select(ApplicationRequest.job_id)))
    attempts = (select(Application.job_id, func.count(Application.id).label("n"),
                       func.max(Application.submitted_at).label("submitted_at"),
                       func.max(Application.id).label("latest_id"))
                .group_by(Application.job_id).subquery())
    stmt = (select(Job, attempts.c.n, attempts.c.submitted_at, Application)
            .outerjoin(attempts, attempts.c.job_id == Job.id)
            .outerjoin(Application, Application.id == attempts.c.latest_id)
            .where(has_application)
            .order_by(Job.application_requested_at.desc().nulls_last(), Job.id.desc()))
    if group in GROUPS:
        stmt = stmt.where(Job.status.in_(GROUPS[group][1]))
    with session_scope(current_app.extensions["db_session_factory"]) as db:
        rows = db.execute(stmt).all()
        counts = dict(db.execute(select(Job.status, func.count()).where(has_application).group_by(Job.status)).all())
        return render_template("applications/index.html", rows=rows, groups=GROUPS, group=group, counts=counts,
                               total=sum(counts.values()))


@bp.route("/<int:job_id>")
@login_required
def detail(job_id: int):
    with session_scope(current_app.extensions["db_session_factory"]) as db:
        h = job_history(db, job_id)
        if h is None:
            abort(404)
        return render_template("applications/detail.html", h=h, job=h.job)


@bp.route("/<int:job_id>/screenshot/<int:application_id>/<int:index>")
@login_required
def screenshot(job_id: int, application_id: int, index: int):
    """Serves ONLY a screenshot recorded on that application, and only from the private screenshot folder."""
    settings = current_app.extensions["settings"]
    root = (settings.project_root / settings.app_config.applications.screenshot_dir).resolve()
    with session_scope(current_app.extensions["db_session_factory"]) as db:
        app = db.get(Application, application_id)
        if app is None or app.job_id != job_id or not 0 <= index < len(app.screenshots or []):
            abort(404)
        path = Path(app.screenshots[index]).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".png" or not path.is_file():
        abort(404)
    response = send_file(path, mimetype="image/png", max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response
