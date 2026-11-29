"""Near-real-time replies: the watcher only notices new replies and starts the usual run."""
from dataclasses import replace
from datetime import timedelta

from app.db import session_scope, utcnow
from app.models import EmailMessage, ExecutionLog, ExecutionStatus, InboundMessage
from app.services import scheduler
from app.services.commands.watch import ReplyWatcher, reply_run_in_progress

ME = "me@example.com"


class Inbox:
    def __init__(self, *ids):
        self.ids = list(ids)
        self.calls = 0

    def list_candidates(self, authorised, lookback_days, limit):
        self.calls += 1
        assert (authorised, lookback_days, limit) == (ME, 7, 25)   # the same query as the reply processor
        return list(self.ids)


def make(factory, inbox, busy=lambda: False, connect=None, sleeps=None):
    runs = []
    w = ReplyWatcher(factory, ME, 7, 25, connect or (lambda: inbox), lambda: runs.append(1) or "task",
                     busy, interval_seconds=20, max_backoff_seconds=300,
                     sleep=(sleeps.append if sleeps is not None else lambda _s: None))
    return w, runs


def handled(factory, gid):
    with session_scope(factory) as s:
        s.add(InboundMessage(gmail_message_id=gid, gmail_thread_id="t", from_address=ME, status="PROCESSED"))


def test_a_new_reply_starts_one_run_and_only_one(session_factory):
    inbox = Inbox("m1")
    w, runs = make(session_factory, inbox)
    assert w.poll_once() == ["m1"] and runs == [1]
    assert w.poll_once() == [] and runs == [1]          # the run is handling it: not started again
    handled(session_factory, "m1")
    inbox.ids.insert(0, "m2")                            # Gmail lists newest first
    assert w.poll_once() == ["m2"] and runs == [1, 1]


def test_handled_replies_and_the_apps_own_emails_start_nothing(session_factory):
    handled(session_factory, "done")
    with session_scope(session_factory) as s:
        s.add(EmailMessage(kind="DIGEST", status="SENT", to_address=ME, subject="Daily", gmail_message_id="digest"))
    w, runs = make(session_factory, Inbox("done", "digest"))
    assert w.poll_once() == [] and runs == []


def test_waits_while_a_reply_run_is_going_then_starts(session_factory):
    state = {"busy": True}
    w, runs = make(session_factory, Inbox("m1"), busy=lambda: state["busy"])
    assert w.poll_once() == [] and runs == []           # not marked: it must be retried
    state["busy"] = False
    assert w.poll_once() == ["m1"] and runs == [1]


def test_errors_never_stop_the_watcher_and_back_off(session_factory):
    inbox = Inbox("m1")
    attempts = {"n": 0}

    def connect():
        attempts["n"] += 1
        if attempts["n"] <= 3:
            raise OSError("offline")
        return inbox

    sleeps = []
    w, runs = make(session_factory, inbox, connect=connect, sleeps=sleeps)
    w.run(max_polls=5)
    assert sleeps == [40, 80, 160, 20]                  # growing pauses while offline, normal once back
    assert runs == [1] and attempts["n"] == 4           # reconnected once, then reused the connection


def test_a_run_in_progress_is_recognised_from_the_run_log(session_factory):
    assert not reply_run_in_progress(session_factory, stale_hours=6)
    with session_scope(session_factory) as s:
        s.add(ExecutionLog(task_name="discover_jobs", status=ExecutionStatus.RUNNING))      # unrelated task
        s.add(ExecutionLog(task_name="submit_approved", status=ExecutionStatus.RUNNING,
                           started_at=utcnow() - timedelta(hours=7)))                       # crashed long ago
    assert not reply_run_in_progress(session_factory, stale_hours=6)
    with session_scope(session_factory) as s:
        s.add(ExecutionLog(task_name="prepare_applications", status=ExecutionStatus.RUNNING))
    assert reply_run_in_progress(session_factory, stale_hours=6)


def _with_schedule(settings, **changes):
    cfg = settings.app_config
    return replace(settings, app_config=cfg.model_copy(update={"schedule": cfg.schedule.model_copy(update=changes)}))


def test_email_watch_task_starts_at_sign_in_and_is_always_on(settings):
    specs = {s.name: s for s in scheduler.task_specs(settings)}
    assert specs["email-watch"].command == "watch-replies"
    xml = scheduler.task_xml(settings, specs["email-watch"], utcnow().replace(tzinfo=None))
    assert "<LogonTrigger>" in xml and "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>" in xml
    assert "<RestartOnFailure>" in xml and "<MultipleInstancesPolicy>IgnoreNew" in xml
    assert "-m app.cli --origin scheduler watch-replies" in xml
    replies = scheduler.task_xml(settings, specs["email-commands"], utcnow().replace(tzinfo=None))
    assert "PT15M" in replies and "<LogonTrigger>" not in replies     # the safety-net schedule is unchanged


def test_email_watch_can_be_switched_off(settings):
    names = [s.name for s in scheduler.task_specs(_with_schedule(settings, instant_replies=False))]
    assert names == ["daily-search", "email-commands", "monitor"]


# ------------------------------------------------------------------ heartbeat and watcher events (Logs page)
from datetime import datetime, timezone  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.models import ActivityEvent, WatcherStatus  # noqa: E402
from app.models import activity  # noqa: E402


def _status(factory):
    with session_scope(factory) as s:
        row = s.get(WatcherStatus, 1)
        s.expunge_all()
        return row


def _watch_kinds(factory):
    with session_scope(factory) as s:
        return [e.kind for e in s.scalars(select(ActivityEvent).where(ActivityEvent.stream == "email_watch")
                                          .order_by(ActivityEvent.id))]


def test_quiet_polls_write_heartbeat_not_events(session_factory):
    w, _ = make(session_factory, Inbox())
    w.run(max_polls=3)
    st = _status(session_factory)
    assert st.checks_today == 3 and st.last_result == "nothing new" and st.last_check_at is not None
    assert st.started_at is not None and st.pid
    assert _watch_kinds(session_factory) == ["watch_started"]


def test_trigger_records_event_and_last_trigger_at(session_factory):
    w, runs = make(session_factory, Inbox("m1"))
    w.run(max_polls=1)
    assert runs == [1]
    assert _watch_kinds(session_factory) == ["watch_started", "watch_trigger"]
    st = _status(session_factory)
    assert st.last_result == "triggered" and st.last_trigger_at is not None


def test_busy_is_noted_once_per_stretch(session_factory):
    busy = iter([True, True, True, False])
    w, runs = make(session_factory, Inbox("m1"), busy=lambda: next(busy))
    w.run(max_polls=4)
    assert _watch_kinds(session_factory) == ["watch_started", "watch_busy", "watch_trigger"]
    assert runs == [1]


def test_error_then_recovery_events(session_factory):
    calls = []

    def connect():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("offline")
        return Inbox()

    w, _ = make(session_factory, Inbox(), connect=connect)
    w.run(max_polls=2)
    assert _watch_kinds(session_factory) == ["watch_started", "watch_error", "watch_recovered"]
    with session_scope(session_factory) as s:
        err = s.scalars(select(ActivityEvent).where(ActivityEvent.kind == "watch_error")).one()
        assert err.level == "warning" and "offline" in err.message
    assert "offline" in _status(session_factory).last_error


def test_heartbeat_failure_does_not_stop_polling(session_factory, monkeypatch):
    def broken(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(activity, "_write_heartbeat", broken)
    inbox = Inbox()
    w, _ = make(session_factory, inbox)
    w.run(max_polls=2)
    assert inbox.calls == 2


def test_checks_today_resets_at_ist_midnight(session_factory):
    before = datetime(2026, 11, 29, 18, 29, tzinfo=timezone.utc)   # 23:59 IST
    after = datetime(2026, 11, 29, 18, 31, tzinfo=timezone.utc)    # 00:01 IST, next day
    activity.heartbeat(session_factory, "nothing new", tz_name="Asia/Kolkata", now=before)
    activity.heartbeat(session_factory, "nothing new", tz_name="Asia/Kolkata", now=before)
    assert _status(session_factory).checks_today == 2
    activity.heartbeat(session_factory, "nothing new", tz_name="Asia/Kolkata", now=after)
    st = _status(session_factory)
    assert st.checks_today == 1 and st.checks_day == "2026-11-30"
