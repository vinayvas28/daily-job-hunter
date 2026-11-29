"""Live activity logs: events, run context, email events, pruning."""
from sqlalchemy import select

from app.db import session_scope
from app.models import ActivityEvent, WatcherStatus


def test_activity_event_and_watcher_status_roundtrip(session_factory):
    with session_scope(session_factory) as s:
        s.add(ActivityEvent(stream="activity", level="info", kind="k", message="m"))
        s.add(WatcherStatus(id=1, checks_today=3))
    with session_scope(session_factory) as s:
        ev = s.scalars(select(ActivityEvent)).one()
        assert (ev.stream, ev.level, ev.kind, ev.message) == ("activity", "info", "k", "m")
        assert ev.details == {} and ev.at is not None
        assert s.get(WatcherStatus, 1).checks_today == 3


# ------------------------------------------------------------------ run context, notes, step events
from datetime import timedelta  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402

from app.db import utcnow  # noqa: E402
from app.models import ExecutionLog, ExecutionStatus, record_execution  # noqa: E402
from app.models import activity  # noqa: E402
from app.models.activity import RunContext, note, prune, set_run_context  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_run_context():
    set_run_context(RunContext("t", "terminal", None))
    yield
    set_run_context(RunContext("t", "terminal", None))


def _events(factory):
    with session_scope(factory) as s:
        rows = s.scalars(select(ActivityEvent).order_by(ActivityEvent.id)).all()
        s.expunge_all()
        return rows


def test_note_outside_a_step_does_nothing(session_factory):
    note("x", kind="k")
    assert _events(session_factory) == []


def test_step_writes_started_and_finished_with_group(session_factory):
    set_run_context(RunContext("g1", "scheduler", "run-daily"))
    with record_execution(session_factory, "demo") as run:
        note("halfway", kind="progress")
        run.message = "3 done"
    evs = _events(session_factory)
    assert [e.kind for e in evs] == ["step_started", "progress", "step_finished"]
    assert all(e.group_id == "g1" and e.execution_log_id == run.id for e in evs)
    assert evs[-1].message == "3 done" and evs[-1].level == "success"
    with session_scope(session_factory) as s:
        row = s.get(ExecutionLog, run.id)
        assert (row.group_id, row.origin, row.command) == ("g1", "scheduler", "run-daily")


def test_failed_step_writes_redacted_error_event(session_factory):
    with pytest.raises(RuntimeError):
        with record_execution(session_factory, "demo"):
            raise RuntimeError("mail a@b.com")
    last = _events(session_factory)[-1]
    assert last.kind == "step_failed" and last.level == "error"
    assert "a@b.com" not in last.message and "RuntimeError" in last.message


def test_note_redacts_and_truncates(session_factory):
    with record_execution(session_factory, "demo"):
        note("write to someone@example.com " + "x" * 600, kind="k")
    ev = next(e for e in _events(session_factory) if e.kind == "k")
    assert "someone@example.com" not in ev.message and len(ev.message) <= 500


def test_note_swallows_db_errors(session_factory, monkeypatch):
    def broken(*_a, **_k):
        raise OperationalError("insert", {}, Exception("database is locked"))

    monkeypatch.setattr(activity, "_insert", broken)
    with record_execution(session_factory, "demo") as run:
        assert note("x", kind="k") is None
    with session_scope(session_factory) as s:
        assert s.get(ExecutionLog, run.id).status == ExecutionStatus.SUCCESS


def test_prune_deletes_only_older_than_30_days(session_factory):
    now = utcnow()
    with session_scope(session_factory) as s:
        s.add(ActivityEvent(at=now - timedelta(days=31), stream="activity", level="info", kind="k", message="old"))
        s.add(ActivityEvent(at=now - timedelta(days=29), stream="activity", level="info", kind="k", message="new"))
    assert prune(session_factory, days=30, now=now) == 1
    assert [e.message for e in _events(session_factory)] == ["new"]


# ------------------------------------------------------------------ emails become events
from app.models import EmailMessage  # noqa: E402


def _email(**kw):
    return EmailMessage(**{"kind": "DAILY_DIGEST", "to_address": "me@example.com", "subject": "Your 3 jobs", **kw})


def test_sent_email_creates_event(session_factory):
    with session_scope(session_factory) as s:
        s.add(_email(status="SENT"))
    [ev] = _events(session_factory)
    assert ev.kind == "email_sent" and ev.level == "success"
    assert "Your 3 jobs" in ev.message and "me@example.com" not in ev.message
    assert ev.details["email_kind"] == "DAILY_DIGEST"


def test_pending_then_failed_creates_one_failed_event(session_factory):
    with session_scope(session_factory) as s:
        row = _email(status="PENDING")
        s.add(row)
        s.flush()
        row_id = row.id
    assert _events(session_factory) == []
    with session_scope(session_factory) as s:
        row = s.get(EmailMessage, row_id)
        row.status, row.error = "FAILED", "quota"
    [ev] = _events(session_factory)
    assert ev.kind == "email_failed" and ev.level == "error" and "quota" in ev.message


def test_email_inside_step_is_grouped(session_factory):
    with record_execution(session_factory, "send_daily_digest") as run:
        with session_scope(session_factory) as s:
            s.add(_email(status="SENT"))
    ev = next(e for e in _events(session_factory) if e.kind == "email_sent")
    assert ev.execution_log_id == run.id and ev.group_id == "t"


# ------------------------------------------------------------------ who started a run
from app.models.activity import resolve_origin  # noqa: E402
from app.services import scheduler  # noqa: E402


def _triggered(factory, seconds_ago):
    with session_scope(factory) as s:
        s.merge(WatcherStatus(id=1, checks_today=0, last_trigger_at=utcnow() - timedelta(seconds=seconds_ago)))


def test_resolve_origin_rules(session_factory):
    f = session_factory
    assert resolve_origin(f, "scheduler", "run-daily", {"DJH_RUN_ID": "abc"}) == "dashboard"
    assert resolve_origin(f, "scheduler", "run-daily", {}) == "scheduler"
    assert resolve_origin(f, None, "run-daily", {}) == "terminal"
    assert resolve_origin(f, "email-watcher", "run-replies", {}) == "email-watcher"
    assert resolve_origin(f, "scheduler", "run-replies", {}) == "scheduler"   # no trigger recorded
    _triggered(f, 30)
    assert resolve_origin(f, "scheduler", "run-replies", {}) == "email-watcher"
    assert resolve_origin(f, "scheduler", "run-daily", {}) == "scheduler"
    _triggered(f, 300)
    assert resolve_origin(f, "scheduler", "run-replies", {}) == "scheduler"


def test_resolve_origin_survives_db_errors(monkeypatch):
    def broken():
        raise OperationalError("select", {}, Exception("locked"))

    assert resolve_origin(broken, "scheduler", "run-replies", {}) == "scheduler"


def test_task_xml_passes_origin(settings):
    spec = next(s for s in scheduler.task_specs(settings) if s.name == "daily-search")
    assert "-m app.cli --origin scheduler run-daily" in scheduler.task_xml(settings, spec, utcnow().replace(tzinfo=None))


def test_status_reads_task_command_line(settings, monkeypatch):
    import subprocess

    csv_text = '"TaskName","Next Run Time","Status","Last Run Time","Last Result","Task To Run"\n' \
               '"\\x","N/A","Ready","N/A","0","C:\\p\\pythonw.exe -m app.cli --origin scheduler run-daily"\n'
    monkeypatch.setattr(scheduler, "_schtasks",
                        lambda *a: subprocess.CompletedProcess(a, 0, stdout=csv_text, stderr=""))
    states = scheduler.status(settings)
    assert "--origin scheduler" in states[0].command_line
