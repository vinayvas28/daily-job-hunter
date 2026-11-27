"""Manual execution controls: real child processes (a harmless stand-in), start/stop/conflicts."""
import sys
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import session_scope, utcnow
from app.models import ExecutionLog
from app.services.task_runner import TASKS, TaskRunner, TaskRunnerError

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows process control")

SLEEP = ("-c", "import time; time.sleep(60)")
QUICK = ("-c", "print('hello from the task')")


def runner(tmp_path, factory, prefix=SLEEP):
    return TaskRunner(tmp_path, factory, runs_dir=tmp_path / "runs", prefix=prefix)


def test_start_shows_running_then_stop_kills_it_and_closes_its_log(tmp_path, session_factory):
    r = runner(tmp_path, session_factory)
    info = r.start("monitor")
    assert info.running and info.pid
    with session_scope(session_factory) as s:  # what record_execution writes for a dashboard run
        s.add(ExecutionLog(task_name="monitor_applications", status="RUNNING", details={"run_id": info.run_id}))
    with pytest.raises(TaskRunnerError, match="already running"):
        r.start("monitor")
    recovered = []
    assert r.stop("monitor", recover=lambda: recovered.append(True)) == "Monitor + recover stopped."
    time.sleep(0.5)
    assert not r.info("monitor").running and recovered == [True]
    assert "[stopped by you from the dashboard]" in r.info("monitor").output_tail()
    with session_scope(session_factory) as s:
        log = s.scalars(select(ExecutionLog)).one()
        assert (log.status, log.message) == ("FAILED", "Stopped by you from the dashboard")


def test_only_one_browser_task_at_a_time(tmp_path, session_factory):
    r = runner(tmp_path, session_factory)
    r.start("prepare")
    try:
        with pytest.raises(TaskRunnerError, match="only one browser"):
            r.start("submit")
        assert r.start("discover").running  # non-browser tasks may run alongside
    finally:
        r.stop("prepare")
        r.stop("discover")


def test_scheduled_run_in_progress_blocks_a_conflicting_start(tmp_path, session_factory):
    with session_scope(session_factory) as s:
        s.add(ExecutionLog(task_name="submit_approved", status="RUNNING", started_at=utcnow() - timedelta(minutes=3)))
        s.add(ExecutionLog(task_name="discover_jobs", status="RUNNING", started_at=utcnow() - timedelta(hours=9)))
    r = runner(tmp_path, session_factory, prefix=QUICK)
    with pytest.raises(TaskRunnerError, match="submit approved is running"):
        r.start("prepare")
    assert r.start("discover").pid  # a 9-hour-old RUNNING row is a crash, not a live run


def test_output_is_captured_and_finished_runs_are_not_running(tmp_path, session_factory):
    r = runner(tmp_path, session_factory, prefix=QUICK)
    r.start("digest")
    for _ in range(50):
        if not r.info("digest").running:
            break
        time.sleep(0.1)
    info = r.info("digest")
    assert not info.running and "hello from the task" in info.output_tail()
    assert r.stop("digest") == "It isn't running."


def test_unknown_task_and_pid_reuse_guard(tmp_path, session_factory):
    r = runner(tmp_path, session_factory)
    with pytest.raises(TaskRunnerError, match="Unknown"):
        r.start("format-c")
    (tmp_path / "runs").mkdir()
    import json, os
    (tmp_path / "runs" / "monitor.json").write_text(json.dumps(  # our own PID, but a different start time
        {"pid": os.getpid(), "started": utcnow().isoformat(), "run_id": "x", "created": 1}), encoding="utf-8")
    assert r.info("monitor").running is False
    assert set(TASKS) >= {"daily", "replies", "prepare", "submit", "monitor"}
