"""The live Logs page: Now panel, grouped activity, email checks, errors, raw log."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db import session_scope, utcnow
from app.models import EmailMessage, ExecutionLog, WatcherStatus, record_execution
from app.models.activity import RunContext, note, set_run_context
from app.services.scheduler import TaskState
from app.template_filters import duration, relative

CMD = "C:\\p\\pythonw.exe -m app.cli --origin scheduler run-daily"
STATES = [TaskState("daily-search", True, "Ready", "30-11-2026 09:00:00", "", "", CMD),
          TaskState("email-commands", True, "Ready", "N/A", "", "", CMD)]


@pytest.fixture
def page(app, logged_in_client):
    app.extensions["schedule_status"] = lambda: STATES
    set_run_context(RunContext("g-page", "scheduler", "run-daily"))
    yield logged_in_client
    set_run_context(RunContext("t", "terminal", None))


def text(resp):
    return " ".join(resp.get_data(as_text=True).split())


def test_relative_and_duration_filters():
    now = datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc)
    assert relative(now - timedelta(seconds=8), now) == "8 s ago"
    assert relative(now + timedelta(minutes=4, seconds=10), now) == "in 4 m"
    assert relative(now + timedelta(hours=21, minutes=12), now) == "in 21 h 12 m"
    assert relative(now - timedelta(days=2, hours=3), now) == "2 d 3 h ago"
    assert relative(None, now) == ""
    assert duration(timedelta(seconds=30)) == "30 s"
    assert duration(timedelta(minutes=4, seconds=12)) == "4 m 12 s"
    assert duration(timedelta(hours=1, minutes=3)) == "1 h 3 m"


def test_logs_page_shows_idle_and_next_runs(page):
    body = text(page.get("/logs"))
    assert "Idle" in body and "waiting for Task Scheduler" in body
    assert "daily-search" in body and "30 Nov" in body


def test_logs_live_returns_partial(page):
    resp = page.get("/logs/live")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'id="tab-activity"' in body and 'id="tab-watch"' in body and "<html" not in body


def test_logs_live_requires_login(client):
    resp = client.get("/logs/live")
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]


def test_logs_page_shows_not_installed(app, page):
    app.extensions["schedule_status"] = lambda: [TaskState("daily-search", False), TaskState("monitor", False)]
    assert "Task Scheduler tasks aren't installed. Nothing will run on its own." in text(page.get("/logs"))


def test_logs_page_shows_reinstall_banner(app, page):
    app.extensions["schedule_status"] = lambda: [
        TaskState("daily-search", True, "Ready", "N/A", "", "", "C:\\p\\pythonw.exe -m app.cli run-daily")]
    assert "schedule-tasks --install" in text(page.get("/logs"))
    app.extensions["schedule_status"] = lambda: STATES
    assert "schedule-tasks --install" not in text(page.get("/logs"))


def test_logs_page_groups_runs_and_shows_email_event(page, session_factory):
    with record_execution(session_factory, "send_daily_digest") as run:
        with session_scope(session_factory) as s:
            s.add(EmailMessage(kind="DAILY_DIGEST", status="SENT", to_address="me@example.com", subject="Your 3 jobs",
                               job_ids=[1, 2, 3], sent_at=utcnow()))
        run.message = "digest sent with 3 job(s)"
    body = text(page.get("/logs"))
    assert 'data-group="g-page"' in body and "started by Task Scheduler" in body
    assert "✉ Sent: Your 3 jobs" in body and "digest sent with 3 job(s)" in body
    assert "Daily digest: sent today" in body and "3 jobs" in body


def test_logs_page_shows_running_step_and_latest_note(page, session_factory):
    with record_execution(session_factory, "analyse_jobs"):
        note("Analysing job 1 of 2: JOB-001", kind="analysing")
        body = text(page.get("/logs/live"))
    assert "Running" in body and "daily-search" in body and "Analysing job 1 of 2: JOB-001" in body


def test_logs_page_shows_watcher_stale_warning(page, session_factory):
    with session_scope(session_factory) as s:
        s.add(WatcherStatus(id=1, checks_today=4, checks_day="2026-11-29", last_result="nothing new",
                            last_check_at=utcnow() - timedelta(minutes=10)))
    assert "Email watcher hasn't checked in 10 min" in text(page.get("/logs"))


def test_logs_page_shows_healthy_watcher(page, session_factory):
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    with session_scope(session_factory) as s:
        s.add(WatcherStatus(id=1, checks_today=412, checks_day=today, last_result="nothing new",
                            last_check_at=utcnow() - timedelta(seconds=8)))
    body = text(page.get("/logs"))
    assert "Email watcher: running" in body and "412 checks today" in body


def test_logs_live_never_shows_raw_emails(page, session_factory):
    with record_execution(session_factory, "process_replies"):
        note("Reply from someone@example.com handled", kind="command")
    assert "@example.com" not in page.get("/logs/live").get_data(as_text=True)


def test_legacy_run_shows_its_message(page, session_factory):
    with session_scope(session_factory) as s:
        s.add(ExecutionLog(task_name="discover_jobs", status="SUCCESS", message="12 new jobs"))
    assert "12 new jobs" in text(page.get("/logs"))


def test_page_loads_its_script(page):
    assert "js/logs.js" in page.get("/logs").get_data(as_text=True)
