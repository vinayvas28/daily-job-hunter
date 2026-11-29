"""Execution history for scheduled and manual tasks."""
from __future__ import annotations

import logging
import traceback
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from app.db import Base, session_scope, utcnow
from app.logging_setup import redact

logger = logging.getLogger(__name__)


class ExecutionStatus:
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class ExecutionLog(Base):
    __tablename__ = "execution_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_name: Mapped[str] = mapped_column(String(100), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    group_id: Mapped[str | None] = mapped_column(String(40), index=True)  # the steps of one top-level command
    origin: Mapped[str | None] = mapped_column(String(20))   # scheduler | dashboard | email-watcher | terminal
    command: Mapped[str | None] = mapped_column(String(60))  # the top-level CLI command, e.g. run-daily


class TaskRun:
    """Handle passed to the body of ``record_execution`` to attach results."""

    def __init__(self) -> None:
        self.id: int | None = None
        self.message: str | None = None
        self.details: dict[str, Any] = {}


@contextmanager
def record_execution(factory: sessionmaker[Session], task_name: str) -> Iterator[TaskRun]:
    """Record a task's start, outcome and error in ``execution_logs``.

    The RUNNING row is committed first, so a crashed process leaves visible
    evidence. Exceptions are recorded (redacted) and then re-raised, never
    swallowed.
    """
    with session_scope(factory) as session:
        import os

        from app.models.activity import current_run_context

        ctx = current_run_context()
        run_id = os.environ.get("DJH_RUN_ID")  # set when started from the dashboard
        entry = ExecutionLog(task_name=task_name, status=ExecutionStatus.RUNNING,
                             details={"run_id": run_id} if run_id else {},
                             group_id=ctx.group_id, origin=ctx.origin, command=ctx.command)
        session.add(entry)
        session.flush()
        entry_id = entry.id

    from app.models.activity import Level, step_event, step_scope
    from app.models.events import audit_actor

    run = TaskRun()
    run.id = entry_id
    group_id = ctx.group_id
    step_event(factory, entry_id, group_id, kind="step_started", level=Level.INFO, message="Started")
    try:
        with audit_actor(task_name), step_scope(factory, entry_id, group_id):  # changes made here are this task's
            yield run
    except BaseException as exc:
        with session_scope(factory) as session:
            entry = session.get(ExecutionLog, entry_id)
            entry.status = ExecutionStatus.FAILED
            entry.finished_at = utcnow()
            entry.message = redact(f"{type(exc).__name__}: {exc}")[:2000]
            entry.details = {**run.details, "traceback": redact(traceback.format_exc())[-8000:]}
            failure = entry.message
        step_event(factory, entry_id, group_id, kind="step_failed", level=Level.ERROR, message=failure)
        logger.exception("Task %s failed", task_name)
        raise
    else:
        with session_scope(factory) as session:
            entry = session.get(ExecutionLog, entry_id)
            entry.status = ExecutionStatus.SUCCESS
            entry.finished_at = utcnow()
            entry.message = run.message
            entry.details = run.details
        step_event(factory, entry_id, group_id, kind="step_finished", level=Level.SUCCESS,
                   message=run.message or "Finished")
        logger.info("Task %s succeeded", task_name)
