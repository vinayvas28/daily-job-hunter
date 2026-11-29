"""What the Logs page shows: what's happening now, runs grouped with their events, and the event streams.

Nothing here is pushed by a process. Scheduled runs are short processes started by Task Scheduler, so the
page works out "idle, waiting for Task Scheduler" from Windows' next run times plus "no step is RUNNING".
No Flask in here: it takes a database session and the settings, so it can be tested directly. Event
objects are returned as loaded (their times may be naive UTC; the ``localtime`` filter handles that).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ActivityEvent, EmailKind, EmailMessage, ExecutionLog, ExecutionStatus, WatcherStatus
from app.models.activity import Level, Stream
from app.services.scheduler import TaskState
from app.settings import Settings

# Top-level command -> the scheduled task's name (what people see in Task Scheduler and on the page)
COMMAND_LABELS = {"run-daily": "daily-search", "run-replies": "email-commands", "monitor-applications": "monitor",
                  "watch-replies": "email-watch"}
_SCHTASKS_FORMATS = ("%d-%m-%Y %H:%M:%S", "%m/%d/%Y %I:%M:%S %p", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S",
                     "%m/%d/%Y %H:%M:%S")


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite gives naive datetimes back; they were stored as UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def parse_schtasks_time(text: str, tz_name: str) -> datetime | None:
    """schtasks prints local times in the machine's locale format; None for N/A or anything unknown."""
    text = (text or "").strip()
    for fmt in _SCHTASKS_FORMATS:
        try:
            local = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return local.replace(tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)
    return None


@dataclass
class ScheduledRun:
    name: str
    installed: bool
    next_run: datetime | None
    next_run_text: str
    always_on: bool
    needs_reinstall: bool


@dataclass
class WatcherView:
    running: bool
    last_check_at: datetime | None
    seconds_since: int | None
    stale: bool
    checks_today: int
    last_result: str | None
    last_error: str | None
    last_error_at: datetime | None
    stale_after: int = 60


@dataclass
class DigestView:
    sent_at: datetime | None
    status: str | None
    job_count: int
    next_due: datetime | None


@dataclass
class NowView:
    state: Literal["running", "idle", "not_installed"]
    running_label: str | None
    running_step: str | None
    running_since: datetime | None
    latest_message: str | None
    stuck: bool
    scheduled: list[ScheduledRun]
    watcher: WatcherView
    digest: DigestView

    @property
    def needs_reinstall(self) -> bool:
        return any(r.needs_reinstall for r in self.scheduled)


@dataclass
class RunGroup:
    key: str
    label: str
    origin: str | None
    started_at: datetime
    finished_at: datetime | None
    status: str
    steps: list[str] = field(default_factory=list)
    events: list[ActivityEvent] = field(default_factory=list)
    summary: str | None = None   # the latest step's own result message

    @property
    def took(self) -> timedelta | None:
        return self.finished_at - self.started_at if self.finished_at else None


def _label(row: ExecutionLog) -> str:
    return COMMAND_LABELS.get(row.command or "", row.command or row.task_name)


# ------------------------------------------------------------------ now
def _scheduled(states: list[TaskState], tz_name: str) -> list[ScheduledRun]:
    return [ScheduledRun(st.name, st.installed, parse_schtasks_time(st.next_run, tz_name), st.next_run,
                         always_on=st.name == "email-watch",
                         needs_reinstall=st.installed and bool(st.command_line) and "--origin" not in st.command_line)
            for st in states]


def _watcher(session: Session, settings: Settings, now: datetime) -> WatcherView:
    stale_after = 3 * settings.app_config.commands.watch_every_seconds
    row = session.get(WatcherStatus, 1)
    if row is None:
        return WatcherView(False, None, None, False, 0, None, None, None, stale_after)
    last = _aware(row.last_check_at)
    since = int((now - last).total_seconds()) if last else None
    stale = since is not None and since > stale_after
    today = now.astimezone(ZoneInfo(settings.app_config.app.timezone)).strftime("%Y-%m-%d")
    return WatcherView(running=last is not None and not stale, last_check_at=last, seconds_since=since, stale=stale,
                       checks_today=row.checks_today if row.checks_day == today else 0, last_result=row.last_result,
                       last_error=row.last_error, last_error_at=_aware(row.last_error_at), stale_after=stale_after)


def _digest(session: Session, tz_name: str, now: datetime, scheduled: list[ScheduledRun]) -> DigestView:
    tz = ZoneInfo(tz_name)
    midnight = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    row = session.scalars(select(EmailMessage).where(EmailMessage.kind == EmailKind.DAILY_DIGEST,
                                                     EmailMessage.created_at >= midnight)
                          .order_by(EmailMessage.created_at.desc())).first()
    due = next((r.next_run for r in scheduled if r.name == "daily-search"), None)
    if row is None:
        return DigestView(None, None, 0, due)
    return DigestView(_aware(row.sent_at or row.created_at), row.status, len(row.job_ids or []), due)


def build_now(session: Session, settings: Settings, states: list[TaskState], now: datetime) -> NowView:
    cfg = settings.app_config
    tz_name = cfg.app.timezone
    scheduled = _scheduled(states, tz_name)
    watcher = _watcher(session, settings, now)
    digest = _digest(session, tz_name, now, scheduled)

    cutoff = now - timedelta(hours=cfg.tracking.stale_task_hours)
    running = [r for r in session.scalars(select(ExecutionLog).where(ExecutionLog.status == ExecutionStatus.RUNNING)
                                          .order_by(ExecutionLog.started_at.desc()))
               if _aware(r.started_at) > cutoff]
    if running:
        step = running[0]
        if step.group_id:
            group_rows = session.scalars(select(ExecutionLog).where(ExecutionLog.group_id == step.group_id)).all()
            events = select(ActivityEvent).where(ActivityEvent.group_id == step.group_id)
        else:
            group_rows = [step]
            events = select(ActivityEvent).where(ActivityEvent.execution_log_id == step.id)
        since = min(_aware(r.started_at) for r in group_rows)
        latest = session.scalars(events.order_by(ActivityEvent.at.desc(), ActivityEvent.id.desc())).first()
        stuck = now - _aware(step.started_at) > timedelta(minutes=cfg.schedule.max_run_minutes)
        return NowView("running", _label(step), step.task_name, since, latest.message if latest else None, stuck,
                       scheduled, watcher, digest)
    state = "not_installed" if states and not any(s.installed for s in states) else "idle"
    return NowView(state, None, None, None, None, False, scheduled, watcher, digest)


# ------------------------------------------------------------------ runs and streams
def _status(rows: list[ExecutionLog]) -> str:
    statuses = {r.status for r in rows}
    for s in (ExecutionStatus.RUNNING, ExecutionStatus.FAILED):
        if s in statuses:
            return s
    return ExecutionStatus.SUCCESS


def build_groups(session: Session, *, limit_groups: int = 30, task: str | None = None,
                 status: str | None = None) -> list[RunGroup]:
    rows = session.scalars(select(ExecutionLog).order_by(ExecutionLog.started_at.desc(), ExecutionLog.id.desc())
                           .limit(300)).all()
    by_key: dict[str, list[ExecutionLog]] = {}
    for r in rows:                                   # newest first, so groups come out newest first
        by_key.setdefault(r.group_id or f"log-{r.id}", []).append(r)
    groups = []
    for key, members in by_key.items():
        members = sorted(members, key=lambda r: (_aware(r.started_at), r.id))
        if task and task not in {m.task_name for m in members}:
            continue
        group_status = _status(members)
        if status and status != group_status:
            continue
        finished = [_aware(m.finished_at) for m in members]
        groups.append(RunGroup(key=key, label=_label(members[0]), origin=members[0].origin,
                               started_at=_aware(members[0].started_at),
                               finished_at=None if group_status == ExecutionStatus.RUNNING or None in finished
                               else max(finished),
                               status=group_status, steps=[m.task_name for m in members],
                               summary=next((m.message for m in reversed(members) if m.message), None)))
        if len(groups) >= limit_groups:
            break
    ids = {m.id: g for g in groups for m in by_key[g.key]}
    if ids:
        for e in session.scalars(select(ActivityEvent).where(ActivityEvent.execution_log_id.in_(ids))
                                 .order_by(ActivityEvent.at, ActivityEvent.id)):
            ids[e.execution_log_id].events.append(e)
    return groups


def stream_events(session: Session, stream: str, limit: int = 100) -> list[ActivityEvent]:
    return list(session.scalars(select(ActivityEvent).where(ActivityEvent.stream == stream)
                                .order_by(ActivityEvent.at.desc(), ActivityEvent.id.desc()).limit(limit)))


def error_events(session: Session, limit: int = 100) -> list[ActivityEvent]:
    return list(session.scalars(select(ActivityEvent).where(ActivityEvent.level.in_((Level.WARNING, Level.ERROR)))
                                .order_by(ActivityEvent.at.desc(), ActivityEvent.id.desc()).limit(limit)))


__all__ = ["COMMAND_LABELS", "DigestView", "NowView", "RunGroup", "ScheduledRun", "Stream", "WatcherView",
           "build_groups", "build_now", "error_events", "parse_schtasks_time", "stream_events"]
