"""Live activity log: short plain-language events for the Logs page, and the email watcher's heartbeat.

``app.log`` stays the complete raw log for debugging. This table holds only the events a person wants to
see: a step started or finished, an email was sent, an application is being prepared, the watcher found a
reply. Each event is tied to the run (``execution_logs`` row) that produced it, so the page can group them.
"""
from __future__ import annotations

import logging
import os
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Iterator

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, delete, event
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.db import Base, session_scope, utcnow
from app.logging_setup import redact

logger = logging.getLogger(__name__)
MAX_MESSAGE = 500


class Stream:
    ACTIVITY = "activity"        # what runs did
    EMAIL_WATCH = "email_watch"  # the always-on email watcher


class Level:
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class ActivityEvent(Base):
    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    execution_log_id: Mapped[int | None] = mapped_column(ForeignKey("execution_logs.id"), index=True)
    group_id: Mapped[str | None] = mapped_column(String(40), index=True)
    stream: Mapped[str] = mapped_column(String(20), index=True)
    level: Mapped[str] = mapped_column(String(10))
    kind: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(String(500))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class WatcherStatus(Base):
    """One row (id=1): the email watcher's latest heartbeat."""
    __tablename__ = "watcher_status"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[str | None] = mapped_column(String(20))
    checks_today: Mapped[int] = mapped_column(Integer, default=0)
    checks_day: Mapped[str | None] = mapped_column(String(10))   # local date the counter belongs to
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_trigger_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pid: Mapped[int | None] = mapped_column(Integer)


# ------------------------------------------------------------------ run context
@dataclass
class RunContext:
    """Who started this process's run and which top-level command it is. One per process."""
    group_id: str
    origin: str          # scheduler | dashboard | email-watcher | terminal
    command: str | None  # e.g. run-daily


_run_context: RunContext | None = None


def set_run_context(ctx: RunContext) -> None:
    global _run_context
    _run_context = ctx


def current_run_context() -> RunContext:
    """The process's run context; made on first use if the CLI didn't set one (tests, scripts)."""
    global _run_context
    if _run_context is None:
        run_id = os.environ.get("DJH_RUN_ID")
        _run_context = RunContext(run_id or uuid.uuid4().hex, "dashboard" if run_id else "terminal", None)
    return _run_context


@dataclass(frozen=True)
class _Step:
    factory: sessionmaker[Session]
    log_id: int
    group_id: str | None


_current_step: ContextVar[_Step | None] = ContextVar("activity_step", default=None)


@contextmanager
def step_scope(factory: sessionmaker[Session], log_id: int, group_id: str | None) -> Iterator[None]:
    """Set by ``record_execution``: events noted inside belong to this step."""
    token = _current_step.set(_Step(factory, log_id, group_id))
    try:
        yield
    finally:
        _current_step.reset(token)


def current_step() -> tuple[int, str | None] | None:
    step = _current_step.get()
    return (step.log_id, step.group_id) if step else None


# ------------------------------------------------------------------ writing events
def clean(message: str) -> str:
    return redact(message)[:MAX_MESSAGE]


def _insert(factory: sessionmaker[Session], **row: Any) -> None:
    with session_scope(factory) as s:
        s.add(ActivityEvent(**row))


def _safe_insert(factory: sessionmaker[Session], **row: Any) -> None:
    """Recording must never break the work it describes."""
    try:
        _insert(factory, **{**row, "message": clean(row["message"]), "details": row.get("details") or {}})
    except Exception as exc:  # noqa: BLE001 - a locked database must not fail the task
        logger.warning("Could not record activity event %s (%s: %s)", row.get("kind"), type(exc).__name__, exc)


def note(message: str, *, kind: str, level: str = Level.INFO, details: dict | None = None) -> None:
    """Record a plain-language event for the running step. Does nothing outside a step; never raises."""
    step = _current_step.get()
    if step is None:
        return
    _safe_insert(step.factory, execution_log_id=step.log_id, group_id=step.group_id, stream=Stream.ACTIVITY,
                 level=level, kind=kind, message=message, details=details)


def step_event(factory: sessionmaker[Session], log_id: int, group_id: str | None, *, kind: str, level: str,
               message: str) -> None:
    _safe_insert(factory, execution_log_id=log_id, group_id=group_id, stream=Stream.ACTIVITY, level=level,
                 kind=kind, message=message)


def watch_event(factory: sessionmaker[Session], message: str, *, kind: str, level: str = Level.INFO) -> None:
    """An event of the always-on email watcher (not part of any run). Never raises."""
    _safe_insert(factory, execution_log_id=None, group_id=None, stream=Stream.EMAIL_WATCH, level=level,
                 kind=kind, message=message)


def prune(factory: sessionmaker[Session], days: int = 30, now: datetime | None = None) -> int:
    """Delete events older than ``days``; returns how many."""
    cutoff = (now or utcnow()) - timedelta(days=days)
    with session_scope(factory) as s:
        return s.execute(delete(ActivityEvent).where(ActivityEvent.at < cutoff)).rowcount or 0


# ------------------------------------------------------------------ every email sent or failed
def _email_events(session: Session, _flush_context) -> None:
    """Why a flush hook? Emails are sent from six places (digest, command replies, reviews, results,
    notifications, test). The hook sees all of them, the same way ``events.py`` sees every status change."""
    from sqlalchemy import inspect, insert

    from app.models.email import EmailMessage, EmailStatus

    rows = []
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, EmailMessage) or obj.status not in (EmailStatus.SENT, EmailStatus.FAILED):
            continue
        if obj not in session.new:
            history = inspect(obj).attrs.status.history
            if not history.added or (history.deleted and history.deleted[0] == obj.status):
                continue
        step = _current_step.get()
        sent = obj.status == EmailStatus.SENT
        message = f"✉ Sent: {obj.subject}" if sent else f"✉ Failed to send: {obj.subject} ({obj.error or 'no reason'})"
        rows.append({"at": utcnow(), "execution_log_id": step.log_id if step else None,
                     "group_id": step.group_id if step else None, "stream": Stream.ACTIVITY,
                     "level": Level.SUCCESS if sent else Level.ERROR, "kind": "email_sent" if sent else "email_failed",
                     "message": clean(message), "details": {"email_kind": obj.kind, "email_id": obj.id}})
    if rows:
        try:
            with session.connection().begin_nested():  # a failure here must not undo the email's own row
                session.connection().execute(insert(ActivityEvent.__table__), rows)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not record email activity (%s: %s)", type(exc).__name__, exc)


event.listen(Session, "after_flush", _email_events)


# ------------------------------------------------------------------ who started this run
WATCHER_TRIGGER_WINDOW = timedelta(seconds=120)


def resolve_origin(factory, flag: str | None, command: str | None, env, now: datetime | None = None) -> str:
    """dashboard (DJH_RUN_ID) > the --origin flag > terminal. A scheduled run-replies that starts within two
    minutes of the email watcher asking for it counts as started by the watcher."""
    if env.get("DJH_RUN_ID"):
        return "dashboard"
    origin = flag if flag in ("scheduler", "email-watcher") else "terminal"
    if origin == "scheduler" and command == "run-replies":
        try:
            with session_scope(factory) as s:
                row = s.get(WatcherStatus, 1)
                trigger = row.last_trigger_at if row else None
            if trigger is not None:
                if trigger.tzinfo is None:
                    trigger = trigger.replace(tzinfo=utcnow().tzinfo)
                if (now or utcnow()) - trigger <= WATCHER_TRIGGER_WINDOW:
                    origin = "email-watcher"
        except Exception as exc:  # noqa: BLE001 - a label is not worth failing the run for
            logger.warning("Could not read the watcher status (%s: %s)", type(exc).__name__, exc)
    return origin


# ------------------------------------------------------------------ the email watcher's heartbeat
def _write_heartbeat(factory, result: str, tz_name: str, error: str | None, triggered: bool, started: bool,
                     now: datetime) -> None:
    from zoneinfo import ZoneInfo

    day = now.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
    with session_scope(factory) as s:
        row = s.get(WatcherStatus, 1)
        if row is None:
            row = WatcherStatus(id=1, checks_today=0)
            s.add(row)
        row.last_result = result
        if started:
            row.started_at, row.pid = now, os.getpid()
        else:
            row.last_check_at = now
            row.checks_today = (row.checks_today or 0) + 1 if row.checks_day == day else 1
            row.checks_day = day
        if error:
            row.last_error, row.last_error_at = clean(error), now
        if triggered:
            row.last_trigger_at = now


def heartbeat(factory, result: str, *, tz_name: str, error: str | None = None, triggered: bool = False,
              started: bool = False, now: datetime | None = None) -> None:
    """Record one watcher check (or its start). Never raises: a locked database must not stop the watcher."""
    try:
        _write_heartbeat(factory, result, tz_name, error, triggered, started, now or utcnow())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not record the watcher heartbeat (%s: %s)", type(exc).__name__, exc)
