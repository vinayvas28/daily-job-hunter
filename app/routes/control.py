"""Manual execution controls: start/stop the scheduled commands from the dashboard.
POST only (CSRF-protected); the task list is a fixed allow-list in task_runner.TASKS."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for

from app.routes.auth import login_required
from app.routes.dashboard import task_runner
from app.services.task_runner import TASKS, TaskRunnerError

bp = Blueprint("control", __name__, url_prefix="/tasks")


def _back():
    target = request.form.get("next", "")
    # Only same-site paths: never an open redirect.
    return redirect(target if target.startswith("/") and not target.startswith("//") else url_for("dashboard.index"))


@bp.route("/<key>/start", methods=["POST"])
@login_required
def start(key: str):
    if key not in TASKS:
        abort(404)
    try:
        task_runner().start(key)
        flash(f"{TASKS[key].label} started. It runs in the background; progress is shown below.", "info")
    except TaskRunnerError as exc:
        flash(str(exc), "warning")
    return _back()


@bp.route("/<key>/stop", methods=["POST"])
@login_required
def stop(key: str):
    if key not in TASKS:
        abort(404)
    from app.services.tracking import ApplicationMonitor

    monitor = ApplicationMonitor(current_app.extensions["db_session_factory"], current_app.extensions["settings"])
    message = task_runner().stop(key, recover=monitor.recover_now)
    flash(message + (" Anything it was preparing is queued again; a submission it was making is marked "
                     "unverified (never resubmitted)." if TASKS[key].exclusive else ""), "info")
    return _back()


@bp.route("/<key>")
@login_required
def output(key: str):
    if key not in TASKS:
        abort(404)
    info = task_runner().info(key)
    return render_template("dashboard/task_output.html", task=TASKS[key], info=info,
                           tail=info.output_tail(200) if info else "")
