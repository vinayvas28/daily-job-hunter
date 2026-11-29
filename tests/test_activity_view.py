"""Logs page view model: the Now panel, run groups and event streams."""
from datetime import datetime, timedelta, timezone

import pytest

from app.db import session_scope, utcnow
from app.models import ActivityEvent, EmailMessage, ExecutionLog, WatcherStatus
from app.services import activity_view as av
from app.services.scheduler import TaskState

TZ = "Asia/Kolkata"
NOW = datetime(2026, 11, 29, 6, 0, tzinfo=timezone.utc)   # 11:30 IST
CMD = "C:\\p\\pythonw.exe -m app.cli --origin scheduler run-daily"
STATES = [TaskState("daily-search", True, "Ready", "30-11-2026 09:00:00", "", "", CMD),
          TaskState("email-commands", True, "Ready", "29-11-2026 11:45:00", "", "", CMD),
          TaskState("monitor", True, "Ready", "29-11-2026 12:00:00", "", "", CMD),
          TaskState("email-watch", True, "Running", "N/A", "", "", CMD)]


def log(s, task, status="SUCCESS", group=None, command=None, origin=None, started=NOW, minutes=1):
    row = ExecutionLog(task_name=task, status=status, started_at=started, group_id=group, command=command,
                       origin=origin, finished_at=None if status == "RUNNING" else started + timedelta(minutes=minutes),
                       details={})
    s.add(row)
    s.flush()
    return row


def ev(s, row, message, kind="progress", level="info", at=NOW, stream="activity"):
    s.add(ActivityEvent(execution_log_id=row.id if row else None, group_id=row.group_id if row else None,
                        stream=stream, level=level, kind=kind, message=message, at=at, details={}))


def now_view(factory, settings, states=STATES, now=NOW):
    with session_scope(factory) as s:
        return av.build_now(s, settings, states, now)


def test_parse_schtasks_time_formats():
    expected = datetime(2026, 11, 28, 3, 30, tzinfo=timezone.utc)
    assert av.parse_schtasks_time("28-11-2026 09:00:00", TZ) == expected
    assert av.parse_schtasks_time("11/28/2026 9:00:00 AM", TZ) == expected
    for text in ("N/A", "", "tomorrow-ish"):
        assert av.parse_schtasks_time(text, TZ) is None


def test_idle_when_nothing_running(session_factory, settings):
    v = now_view(session_factory, settings)
    assert v.state == "idle"
    by_name = {r.name: r for r in v.scheduled}
    assert by_name["daily-search"].next_run == datetime(2026, 11, 30, 3, 30, tzinfo=timezone.utc)
    assert by_name["email-watch"].always_on and by_name["email-watch"].next_run is None


def test_not_installed_when_no_task_installed(session_factory, settings):
    v = now_view(session_factory, settings, states=[TaskState("daily-search", False), TaskState("monitor", False)])
    assert v.state == "not_installed"


def test_running_shows_step_label_and_latest_message(session_factory, settings):
    with session_scope(session_factory) as s:
        log(s, "discover_jobs", group="g", command="run-daily", started=NOW - timedelta(minutes=3))
        row = log(s, "analyse_jobs", status="RUNNING", group="g", command="run-daily",
                  started=NOW - timedelta(minutes=1))
        ev(s, row, "Analysing job 1 of 2: JOB-001")
    v = now_view(session_factory, settings)
    assert v.state == "running" and v.running_label == "daily-search" and v.running_step == "analyse_jobs"
    assert v.latest_message == "Analysing job 1 of 2: JOB-001" and not v.stuck
    assert v.running_since == NOW - timedelta(minutes=3)       # the run, not the step, started then


def test_stuck_after_max_run_minutes(session_factory, settings):
    with session_scope(session_factory) as s:
        log(s, "analyse_jobs", status="RUNNING", group="g", command="run-daily",
            started=NOW - timedelta(minutes=settings.app_config.schedule.max_run_minutes + 1))
    assert now_view(session_factory, settings).stuck


def test_running_row_older_than_stale_hours_is_ignored(session_factory, settings):
    with session_scope(session_factory) as s:
        log(s, "analyse_jobs", status="RUNNING", group="g",
            started=NOW - timedelta(hours=settings.app_config.tracking.stale_task_hours + 1))
    assert now_view(session_factory, settings).state == "idle"


def test_watcher_stale_after_three_intervals(session_factory, settings):
    interval = settings.app_config.commands.watch_every_seconds
    with session_scope(session_factory) as s:
        s.add(WatcherStatus(id=1, checks_today=5, checks_day="2026-11-29", last_result="nothing new",
                            last_check_at=NOW - timedelta(seconds=3 * interval + 1)))
    w = now_view(session_factory, settings).watcher
    assert w.stale and not w.running and w.checks_today == 5 and w.seconds_since == 3 * interval + 1
    with session_scope(session_factory) as s:
        s.get(WatcherStatus, 1).last_check_at = NOW - timedelta(seconds=5)
    w = now_view(session_factory, settings).watcher
    assert w.running and not w.stale


def test_watcher_count_from_another_day_shows_zero(session_factory, settings):
    with session_scope(session_factory) as s:
        s.add(WatcherStatus(id=1, checks_today=400, checks_day="2026-11-28", last_check_at=NOW))
    assert now_view(session_factory, settings).watcher.checks_today == 0


def test_digest_sent_today_and_next_due(session_factory, settings):
    with session_scope(session_factory) as s:
        s.add(EmailMessage(kind="DAILY_DIGEST", status="SENT", to_address="me@example.com", subject="Jobs",
                           job_ids=[1, 2, 3], created_at=NOW - timedelta(hours=2), sent_at=NOW - timedelta(hours=2)))
        s.add(EmailMessage(kind="DAILY_DIGEST", status="SENT", to_address="me@example.com", subject="Old",
                           job_ids=[1], created_at=NOW - timedelta(days=1), sent_at=NOW - timedelta(days=1)))
    d = now_view(session_factory, settings).digest
    assert d.sent_at == NOW - timedelta(hours=2) and d.status == "SENT" and d.job_count == 3
    assert d.next_due == datetime(2026, 11, 30, 3, 30, tzinfo=timezone.utc)


def test_digest_not_sent_today(session_factory, settings):
    assert now_view(session_factory, settings).digest.sent_at is None


def test_needs_reinstall_when_command_line_lacks_origin(session_factory, settings):
    old = [TaskState("daily-search", True, "Ready", "N/A", "", "", "C:\\p\\pythonw.exe -m app.cli run-daily")]
    assert now_view(session_factory, settings, states=old).scheduled[0].needs_reinstall
    assert not now_view(session_factory, settings).scheduled[0].needs_reinstall


def groups(factory, **kw):
    with session_scope(factory) as s:
        out = av.build_groups(s, **kw)
        s.expunge_all()
        return out


def test_groups_merge_steps_and_order_events(session_factory):
    with session_scope(session_factory) as s:
        a = log(s, "discover_jobs", group="g", command="run-daily", origin="scheduler", started=NOW)
        b = log(s, "analyse_jobs", group="g", command="run-daily", origin="scheduler",
                started=NOW + timedelta(minutes=1))
        ev(s, b, "second", at=NOW + timedelta(minutes=1))
        ev(s, a, "first", at=NOW)
        log(s, "process_replies", group="h", command="run-replies", origin="email-watcher",
            started=NOW + timedelta(minutes=5))
    gs = groups(session_factory)
    assert [g.key for g in gs] == ["h", "g"]            # newest run first
    g = gs[1]
    assert g.label == "daily-search" and g.origin == "scheduler" and g.status == "SUCCESS"
    assert g.steps == ["discover_jobs", "analyse_jobs"] and [e.message for e in g.events] == ["first", "second"]
    assert g.started_at == NOW and g.finished_at == NOW + timedelta(minutes=2)
    assert gs[0].label == "email-commands"


def test_legacy_rows_become_single_step_groups(session_factory):
    with session_scope(session_factory) as s:
        a = log(s, "discover_jobs")
        log(s, "analyse_jobs", started=NOW + timedelta(minutes=1))
    gs = groups(session_factory)
    assert len(gs) == 2 and gs[1].key == f"log-{a.id}"
    assert gs[1].origin is None and gs[1].label == "discover_jobs"


def test_group_status_running_beats_failed(session_factory):
    with session_scope(session_factory) as s:
        log(s, "discover_jobs", status="FAILED", group="g")
        log(s, "analyse_jobs", status="RUNNING", group="g", started=NOW + timedelta(minutes=1))
    assert groups(session_factory)[0].status == "RUNNING"


def test_group_filters_by_task_and_status(session_factory):
    with session_scope(session_factory) as s:
        log(s, "discover_jobs", group="g", status="FAILED")
        log(s, "process_replies", group="h", started=NOW + timedelta(minutes=1))
    assert [g.key for g in groups(session_factory, task="discover_jobs")] == ["g"]
    assert [g.key for g in groups(session_factory, status="SUCCESS")] == ["h"]


def test_error_events_merge_streams(session_factory):
    with session_scope(session_factory) as s:
        row = log(s, "discover_jobs", group="g")
        ev(s, row, "boom", kind="step_failed", level="error", at=NOW)
        ev(s, None, "offline", kind="watch_error", level="warning", stream="email_watch", at=NOW + timedelta(seconds=5))
        ev(s, None, "quiet", kind="watch_started", stream="email_watch")
    with session_scope(session_factory) as s:
        assert [e.message for e in av.error_events(s)] == ["offline", "boom"]
        assert [e.message for e in av.stream_events(s, "email_watch")] == ["offline", "quiet"]
