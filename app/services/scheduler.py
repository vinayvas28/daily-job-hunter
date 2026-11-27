"""Windows Task Scheduler integration (Phase 8).

Three independent tasks, each one CLI command (the brief: "separate execution commands ...
independently runnable", and no reliance on Flask or an open terminal):

  daily-search    run-daily             every day at schedule.daily_time (09:00 IST)
  email-commands  run-replies           every schedule.replies_every_minutes
  monitor         monitor-applications  every schedule.monitor_every_minutes

Why Task Scheduler XML via schtasks.exe? One file sets everything at once: catch up after
sleep (StartWhenAvailable), never overlap (IgnoreNew), a run time limit, no console window
(pythonw.exe). Tasks run as you, only while you're signed in (InteractiveToken): no password is
stored, and they can reach your Gmail token in Windows Credential Manager.
"""
from __future__ import annotations

import csv
import io
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from app.settings import Settings

_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


@dataclass(frozen=True)
class TaskSpec:
    name: str
    command: str
    description: str
    daily_at: str | None = None          # "HH:MM"
    every_minutes: int | None = None
    needs_network: bool = True


@dataclass
class TaskState:
    name: str
    installed: bool
    status: str = ""
    next_run: str = ""
    last_run: str = ""
    last_result: str = ""


def task_specs(settings: Settings) -> list[TaskSpec]:
    s = settings.app_config.schedule
    return [
        TaskSpec("daily-search", "run-daily", "Discover jobs, score them and email the daily shortlist.",
                 daily_at=s.daily_time),
        TaskSpec("email-commands", "run-replies", "Act on emailed commands; prepare requested applications; "
                 "submit approved ones (re-checked first).", every_minutes=s.replies_every_minutes),
        TaskSpec("monitor", "monitor-applications", "Application status monitoring and error recovery.",
                 every_minutes=s.monitor_every_minutes, needs_network=False),
    ]


def full_name(settings: Settings, spec: TaskSpec) -> str:
    return f"\\{settings.app_config.schedule.task_folder}\\{spec.name}"


def pythonw(settings: Settings) -> Path:
    """The project's own windowless interpreter (never the broken global one)."""
    return settings.project_root / ".venv" / "Scripts" / "pythonw.exe"


def task_xml(settings: Settings, spec: TaskSpec, today: datetime) -> str:
    s = settings.app_config.schedule
    if spec.daily_at:
        # First start = the NEXT occurrence: a time already passed today must not count as "missed"
        # (StartWhenAvailable would then send an extra email right after installing).
        hour, minute = map(int, spec.daily_at.split(":"))
        first = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if first <= today:
            first += timedelta(days=1)
        start = first.strftime("%Y-%m-%dT%H:%M:00")
        trigger = (f"<CalendarTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>"
                   "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    else:
        start = (today + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:00")
        trigger = (f"<TimeTrigger><Repetition><Interval>PT{spec.every_minutes}M</Interval>"
                   f"<StopAtDurationEnd>false</StopAtDurationEnd></Repetition>"
                   f"<StartBoundary>{start}</StartBoundary><Enabled>true</Enabled></TimeTrigger>")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{_NS}">
  <RegistrationInfo>
    <Author>Daily Job Hunter</Author>
    <Description>{escape(spec.description)} (python -m app.cli {spec.command})</Description>
  </RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals>
    <Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>{str(spec.needs_network).lower()}</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT{s.max_run_minutes}M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(pythonw(settings)))}</Command>
      <Arguments>-m app.cli {spec.command}</Arguments>
      <WorkingDirectory>{escape(str(settings.project_root))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, creationflags=_NO_WINDOW,
                          timeout=60)


class SchedulerError(RuntimeError):
    pass


def install(settings: Settings, work_dir: Path, today: datetime | None = None) -> list[str]:
    if not pythonw(settings).is_file():
        raise SchedulerError(f"{pythonw(settings)} not found: create the virtual environment first.")
    today = today or datetime.now()
    work_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for spec in task_specs(settings):
        xml_file = work_dir / f"{spec.name}.xml"
        xml_file.write_text(task_xml(settings, spec, today), encoding="utf-16")
        r = _schtasks("/Create", "/TN", full_name(settings, spec), "/XML", str(xml_file), "/F")
        xml_file.unlink(missing_ok=True)
        if r.returncode != 0:
            raise SchedulerError(f"Could not create {spec.name}: {(r.stderr or r.stdout).strip()}")
        done.append(full_name(settings, spec))
    return done


def uninstall(settings: Settings) -> list[str]:
    removed = []
    for spec in task_specs(settings):
        r = _schtasks("/Delete", "/TN", full_name(settings, spec), "/F")
        if r.returncode == 0:
            removed.append(full_name(settings, spec))
    return removed


def run_now(settings: Settings, name: str) -> None:
    spec = next(s for s in task_specs(settings) if s.name == name)
    r = _schtasks("/Run", "/TN", full_name(settings, spec))
    if r.returncode != 0:
        raise SchedulerError((r.stderr or r.stdout).strip())


def status(settings: Settings) -> list[TaskState]:
    states = []
    for spec in task_specs(settings):
        r = _schtasks("/Query", "/TN", full_name(settings, spec), "/V", "/FO", "CSV")
        if r.returncode != 0:
            states.append(TaskState(spec.name, installed=False))
            continue
        rows = list(csv.DictReader(io.StringIO(r.stdout)))
        row = rows[0] if rows else {}
        code = (row.get("Last Result") or "").strip()
        states.append(TaskState(spec.name, True, row.get("Status", ""), row.get("Next Run Time", ""),
                                row.get("Last Run Time", ""), _result_text(code)))
    return states


def _result_text(code: str) -> str:
    known = {"0": "succeeded", "1": "finished with errors (see Logs)", "267009": "running",
             "267011": "not run yet", "267014": "stopped by Task Scheduler (time limit)",
             "2147750687": "already running (this run was skipped)"}
    return known.get(code, f"code {code}" if code else "")
