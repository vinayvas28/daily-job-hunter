"""Dashboard pages (Phase 1: overview + read-only profile)."""
from __future__ import annotations

from pathlib import Path

from flask import Blueprint, current_app, render_template
from sqlalchemy import func, select

from app.db import session_scope
from app.models import ExecutionLog, Job
from app.routes.auth import login_required
from app.services.profile import get_profile

bp = Blueprint("dashboard", __name__)


def _factory():
    return current_app.extensions["db_session_factory"]


def _resume_present(resume_path: str | None) -> bool:
    if not resume_path:
        return False
    path = Path(resume_path)
    if not path.is_absolute():
        path = current_app.extensions["settings"].project_root / path
    return path.is_file()


@bp.route("/")
@login_required
def index():
    with session_scope(_factory()) as db:
        profile = get_profile(db)
        recent_runs = db.scalars(
            select(ExecutionLog).order_by(ExecutionLog.started_at.desc()).limit(10)
        ).all()
        active_jobs = db.scalar(select(func.count()).select_from(Job).where(Job.is_active.is_(True)))
        return render_template(
            "dashboard/index.html",
            active_jobs=active_jobs,
            profile=profile,
            resume_present=_resume_present(profile.resume_path if profile else None),
            recent_runs=recent_runs,
        )


@bp.route("/profile")
@login_required
def profile():
    with session_scope(_factory()) as db:
        prof = get_profile(db)
        skills_by_category: dict[str, list[str]] = {}
        if prof:
            for skill in prof.skills:
                skills_by_category.setdefault(skill.category, []).append(skill.name)
        return render_template(
            "dashboard/profile.html",
            profile=prof,
            skills_by_category=skills_by_category,
            resume_present=_resume_present(prof.resume_path if prof else None),
        )
