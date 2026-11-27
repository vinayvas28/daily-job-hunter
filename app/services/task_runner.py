"""Manual execution controls (Phase 8): start/stop the same CLI commands the scheduler runs.

Why a separate process and not a thread in the web server? Discovery and the browser take
minutes; a child process keeps the dashboard responsive, runs exactly the code path the
scheduler uses, and can be stopped cleanly (with its Chromium) without touching the server.

State lives in data/private/runs/<key>.json (+ <key>.log with the command's output), so the
dashboard still knows about a run after it restarts. A PID is only trusted together with its
process start time (Windows reuses PIDs).
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import ExecutionLog, ExecutionStatus


@dataclass(frozen=True)
class TaskDef:
    key: str
    label: str
    args: tuple[str, ...]
    task_names: tuple[str, ...]   # execution_logs task names this run writes
    exclusive: bool = False       # uses the browser or lots of RAM: one at a time
    help: str = ""


TASKS: dict[str, TaskDef] = {t.key: t for t in [
    TaskDef("daily", "Daily search + email", ("run-daily",), ("discover_jobs", "analyse_jobs", "send_daily_digest"),
            help="Discover, score and email the shortlist (what runs at 09:00)."),
    TaskDef("discover", "Discover jobs", ("discover-jobs",), ("discover_jobs",), help="Search all job boards now."),
    TaskDef("analyse", "Score new jobs", ("analyse-jobs", "--no-llm"), ("analyse_jobs",),
            help="Verified scores only (seconds)."),
    TaskDef("analyse_llm", "Score + AI summaries", ("analyse-jobs",), ("analyse_jobs",), exclusive=True,
            help="Adds local-AI text: slow (minutes per job), uses most of the RAM."),
    TaskDef("digest", "Send daily email", ("send-daily-digest",), ("send_daily_digest",)),
    TaskDef("replies", "Process email replies", ("run-replies",),
            ("process_replies", "prepare_applications", "submit_approved"), exclusive=True,
            help="Act on your emailed commands, then prepare and submit as requested."),
    TaskDef("prepare", "Prepare applications", ("prepare-applications",), ("prepare_applications",), exclusive=True,
            help="Fill forms for APPLY requests; stops before Submit and emails you a review."),
    TaskDef("submit", "Submit approved", ("submit-approved",), ("submit_approved",), exclusive=True,
            help="Re-check and submit the applications you approved."),
    TaskDef("monitor", "Monitor + recover", ("monitor-applications",), ("monitor_applications",),
            help="Employer confirmations, interrupted runs, failed emails."),
]}

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_NEW_GROUP = 0x00000200 if sys.platform == "win32" else 0


def _process_start(pid: int) -> int | None:
    """Creation time of a LIVE process (FILETIME ticks), or None if it isn't running."""
    if sys.platform != "win32":  # pragma: no cover - this app targets Windows
        try:
            os.kill(pid, 0)
            return 0
        except OSError:
            return None
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return None
        return times[0].value
    finally:
        k32.CloseHandle(handle)


@dataclass
class RunInfo:
    key: str
    pid: int
    started: datetime
    run_id: str
    created: int | None
    running: bool
    log: Path

    def output_tail(self, lines: int = 40) -> str:
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])


class TaskRunnerError(RuntimeError):
    pass


class TaskRunner:
    def __init__(self, project_root: Path, session_factory: sessionmaker[Session], runs_dir: Path | None = None,
                 python: Path | None = None, stale_hours: int = 6,
                 prefix: tuple[str, ...] = ("-m", "app.cli")) -> None:
        self.root = project_root
        self.factory = session_factory
        self.dir = runs_dir or project_root / "data" / "private" / "runs"
        self.python = python or Path(sys.executable)
        self.stale_hours = stale_hours
        self.prefix = prefix  # tests swap the app for a harmless stand-in

    # ------------------------------------------------------------------ state
    def _state_file(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def info(self, key: str) -> RunInfo | None:
        try:
            d = json.loads(self._state_file(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        created = _process_start(d["pid"])
        running = created is not None and (d.get("created") is None or created == d["created"])
        return RunInfo(key, d["pid"], datetime.fromisoformat(d["started"]), d["run_id"], d.get("created"), running,
                       self.dir / f"{key}.log")

    def all_info(self) -> dict[str, RunInfo]:
        return {k: i for k in TASKS if (i := self.info(k))}

    def _running_elsewhere(self, task: TaskDef) -> str | None:
        """A conflicting run started by Task Scheduler or a terminal (we only know it from the run log)."""
        names = set(task.task_names)
        if task.exclusive:
            names |= {n for t in TASKS.values() if t.exclusive for n in t.task_names}
        cutoff = utcnow() - timedelta(hours=self.stale_hours)
        with session_scope(self.factory) as s:
            for log in s.scalars(select(ExecutionLog).where(ExecutionLog.status == ExecutionStatus.RUNNING,
                                                            ExecutionLog.task_name.in_(names))):
                started = log.started_at if log.started_at.tzinfo else log.started_at.replace(tzinfo=timezone.utc)
                if started > cutoff:
                    return log.task_name
        return None

    # ------------------------------------------------------------------ control
    def start(self, key: str) -> RunInfo:
        task = TASKS.get(key)
        if task is None:
            raise TaskRunnerError("Unknown task.")
        current = self.all_info()
        if key in current and current[key].running:
            raise TaskRunnerError(f"{task.label} is already running.")
        if task.exclusive:
            busy = [TASKS[k].label for k, i in current.items() if i.running and TASKS[k].exclusive]
            if busy:
                raise TaskRunnerError(f"Wait for {busy[0]} to finish: only one browser/AI task at a time "
                                      "(this laptop has little free memory).")
        other = self._running_elsewhere(task)
        if other:
            raise TaskRunnerError(f"{other.replace('_', ' ')} is running right now (scheduled or from a terminal). "
                                  "Try again when it has finished.")
        self.dir.mkdir(parents=True, exist_ok=True)
        run_id = uuid.uuid4().hex[:12]
        log_path = self.dir / f"{key}.log"
        env = {**os.environ, "DJH_RUN_ID": run_id, "PYTHONIOENCODING": "utf-8"}
        with open(log_path, "w", encoding="utf-8") as log:
            log.write(f"$ python -m app.cli {' '.join(task.args)}\n")
            log.flush()
            proc = subprocess.Popen([str(self.python), *self.prefix, *task.args], cwd=self.root, env=env,
                                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    creationflags=_NO_WINDOW | _NEW_GROUP)
        state = {"pid": proc.pid, "started": utcnow().isoformat(), "run_id": run_id,
                 "created": _process_start(proc.pid), "args": list(task.args)}
        self._state_file(key).write_text(json.dumps(state), encoding="utf-8")
        return self.info(key)

    def stop(self, key: str, recover=None) -> str:
        """Stop a dashboard-started run (and its browser). ``recover`` runs right after, so an
        interrupted preparation is re-queued and an interrupted submission becomes UNVERIFIED."""
        info = self.info(key)
        if info is None or not info.running:
            return "It isn't running."
        subprocess.run(["taskkill", "/PID", str(info.pid), "/T", "/F"], capture_output=True,
                       creationflags=_NO_WINDOW, timeout=30)
        with session_scope(self.factory) as s:
            for log in s.scalars(select(ExecutionLog).where(ExecutionLog.status == ExecutionStatus.RUNNING)):
                if (log.details or {}).get("run_id") == info.run_id:
                    log.status, log.finished_at = ExecutionStatus.FAILED, utcnow()
                    log.message = "Stopped by you from the dashboard"
        with open(info.log, "a", encoding="utf-8") as f:
            f.write("\n[stopped by you from the dashboard]\n")
        if recover:
            recover()
        return f"{TASKS[key].label} stopped."
