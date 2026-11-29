"""Dashboard pages: overview, profile + job preferences, configuration, logs and history."""
from __future__ import annotations

import time
from collections import deque
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from app.db import session_scope, utcnow
from app.models import Application, ExecutionLog, InboundMessage, Job, JobStatus
from app.routes.auth import login_required
from app.services.profile import ProfileError, get_profile

bp = Blueprint("dashboard", __name__)
SENIORITY = ["intern", "entry", "associate", "junior", "mid"]


def _factory():
    return current_app.extensions["db_session_factory"]


def _settings():
    return current_app.extensions["settings"]


def _resume_present(resume_path: str | None) -> bool:
    if not resume_path:
        return False
    path = Path(resume_path)
    if not path.is_absolute():
        path = _settings().project_root / path
    return path.is_file()


def schedule_states():
    """Task Scheduler status, cached for a minute (each query starts schtasks.exe)."""
    provider = current_app.extensions.get("schedule_status")  # tests inject a stub
    if provider is not None:
        return provider()
    cache = current_app.extensions.setdefault("_schedule_cache", {})
    if cache.get("at", 0) > time.monotonic() - 60:
        return cache["states"]
    from app.services import scheduler

    try:
        states = scheduler.status(_settings())
    except Exception:  # noqa: BLE001 - the overview must render even if schtasks fails
        states = []
    cache.update(at=time.monotonic(), states=states)
    return states


def task_runner():
    runner = current_app.extensions.get("task_runner")
    if runner is None:
        from app.services.task_runner import TaskRunner

        runner = TaskRunner(_settings().project_root, _factory())
        current_app.extensions["task_runner"] = runner
    return runner


@bp.route("/")
@login_required
def index():
    from app.services.task_runner import TASKS

    attention = [JobStatus.AWAITING_APPROVAL, JobStatus.MANUAL_ACTION_REQUIRED, JobStatus.FAILED]
    with session_scope(_factory()) as db:
        profile = get_profile(db)
        counts = dict(db.execute(select(Job.status, func.count()).where(Job.is_active.is_(True))
                                 .group_by(Job.status)).all())
        needs_you = db.execute(
            select(Job, Application).outerjoin(Application, Application.id == select(func.max(Application.id))
                                               .where(Application.job_id == Job.id).correlate(Job).scalar_subquery())
            .where(Job.status.in_(attention) | (Application.status == "NEEDS_INPUT"))
            .order_by(Job.application_requested_at.desc().nulls_last())).all()
        recent_runs = db.scalars(select(ExecutionLog).order_by(ExecutionLog.started_at.desc()).limit(8)).all()
        return render_template(
            "dashboard/index.html", profile=profile, counts=counts, needs_you=needs_you, recent_runs=recent_runs,
            resume_present=_resume_present(profile.resume_path if profile else None),
            active_jobs=sum(counts.values()), tasks=TASKS, runs=task_runner().all_info(),
            schedule=schedule_states(), submission_enabled=_settings().app_config.applications.submission_enabled,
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


def _lines(name: str) -> list[str]:
    return [line.strip() for line in request.form.get(name, "").splitlines() if line.strip()]


def _number(name: str):
    raw = request.form.get(name, "").strip()
    try:
        return float(raw)
    except ValueError:
        return raw  # let validation report it


@bp.route("/profile/preferences", methods=["GET", "POST"])
@login_required
def preferences():
    from app.services.profile import load_profile_file
    from app.services.profile.preferences import save_preferences

    path = _settings().profile_path
    if request.method == "POST":
        form = {
            "primary_roles": _lines("primary_roles"), "secondary_roles": _lines("secondary_roles"),
            "locations": _lines("locations"), "excluded_title_keywords": _lines("excluded_title_keywords"),
            "remote_allowed": request.form.get("remote_allowed") == "on",
            "remote_eligibility_country": request.form.get("remote_eligibility_country", "").strip(),
            "min_experience_years": _number("min_experience_years"),
            "max_experience_years": _number("max_experience_years"),
            "hard_max_experience_years": _number("hard_max_experience_years"),
            "seniority_levels": [s for s in SENIORITY if request.form.get(f"seniority_{s}") == "on"],
        }
        try:
            with session_scope(_factory()) as db:
                save_preferences(db, path, form, utcnow())
        except (ProfileError, OSError) as exc:
            flash(f"Not saved: {exc}", "danger")
            return render_template("dashboard/preferences.html", form=form, seniority=SENIORITY, path=path), 400
        flash("Preferences saved to profile.yaml (backup: profile.yaml.bak) and imported. "
              "They apply from the next job search.", "success")
        return redirect(url_for("dashboard.profile"))
    try:
        current = load_profile_file(path).preferences.model_dump()
    except ProfileError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("dashboard.profile"))
    return render_template("dashboard/preferences.html", form=current, seniority=SENIORITY, path=path)


@bp.route("/settings")
@login_required
def settings_page():
    from app.services.health import config_checks

    s = _settings()
    sections = {name: section.model_dump(mode="json") for name, section in s.app_config}
    return render_template("dashboard/settings.html", checks=config_checks(s), sections=sections,
                           env=s.env, schedule=schedule_states())


ORIGIN_LABELS = {"scheduler": "Task Scheduler", "dashboard": "the dashboard", "email-watcher": "the email watcher",
                 "terminal": "a terminal"}


def _live_context(db, task: str | None, status: str | None) -> dict:
    """Everything the live part of the Logs page needs (the first render and every 5-second refresh)."""
    from app.models.activity import Stream
    from app.services import activity_view as av

    now = utcnow()
    s = _settings()
    log_file = s.log_dir / "app.log"
    tail = []
    if log_file.is_file():
        with open(log_file, encoding="utf-8", errors="replace") as f:
            tail = list(deque(f, maxlen=150))  # already redacted when written
    return {"now": now, "live": av.build_now(db, s, schedule_states(), now),
            "groups": av.build_groups(db, task=task, status=status),
            "watch_events": av.stream_events(db, Stream.EMAIL_WATCH), "errors": av.error_events(db), "tail": tail,
            "origin_labels": ORIGIN_LABELS, "max_run_minutes": s.app_config.schedule.max_run_minutes,
            "task": task, "status": status}


@bp.route("/logs")
@login_required
def logs():
    task = request.args.get("task") or None
    status = request.args.get("status") or None
    with session_scope(_factory()) as db:
        task_names = db.scalars(select(ExecutionLog.task_name).distinct().order_by(ExecutionLog.task_name)).all()
        commands = db.scalars(select(InboundMessage).order_by(InboundMessage.id.desc()).limit(30)).all()
        return render_template("dashboard/logs.html", task_names=task_names, commands=commands,
                               **_live_context(db, task, status))


@bp.route("/logs/live")
@login_required
def logs_live():
    """The live part of the Logs page only; the page swaps it in every 5 seconds."""
    with session_scope(_factory()) as db:
        return render_template("dashboard/_logs_live.html",
                               **_live_context(db, request.args.get("task") or None, request.args.get("status") or None))


@bp.route("/logs/<int:run_id>")
@login_required
def log_detail(run_id: int):
    with session_scope(_factory()) as db:
        run = db.get(ExecutionLog, run_id)
        if run is None:
            abort(404)
        return render_template("dashboard/log_detail.html", run=run)
