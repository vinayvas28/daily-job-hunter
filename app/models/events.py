"""Audit trail: every status change of a job or an application, recorded automatically.

Why a flush hook instead of calling "log_event()" everywhere? Status changes happen in many
modules (digest, reply commands, preparer, submitter, monitor, CLI). A hook on the database
flush sees ALL of them, so a change can never be forgotten in the log. Rows are inserted in
the same transaction as the change: if the change rolls back, so does its log entry.

Who made the change ("actor") comes from the running task (``record_execution`` sets it);
why ("reason") can be attached with ``set_status(obj, status, reason)``.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Iterator

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, event, inspect, insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db import Base, utcnow

_actor: ContextVar[str] = ContextVar("audit_actor", default="manual")


class JobEvent(Base):
    __tablename__ = "job_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), index=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"), index=True)
    entity: Mapped[str] = mapped_column(String(20))              # job | application
    from_status: Mapped[str | None] = mapped_column(String(30))  # None = created
    to_status: Mapped[str] = mapped_column(String(30))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int | None] = mapped_column(Integer)


@contextmanager
def audit_actor(name: str) -> Iterator[None]:
    token = _actor.set(name)
    try:
        yield
    finally:
        _actor.reset(token)


def set_status(obj, status: str, reason: str | None = None) -> None:
    """Change a job's/application's status and say why (the reason goes into the audit trail)."""
    obj.status = status
    if reason:
        obj._audit_reason = reason[:2000]


def _record(session: Session, _flush_context) -> None:
    from app.models.application import Application
    from app.models.job import Job

    rows = []
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, (Job, Application)):
            continue
        history = inspect(obj).attrs.status.history
        if obj in session.new:
            old, new = None, obj.status
        elif history.has_changes() and history.added:
            old, new = (history.deleted[0] if history.deleted else None), history.added[0]
        else:
            continue
        if new is None or old == new:
            continue
        is_job = isinstance(obj, Job)
        rows.append({
            "job_id": obj.id if is_job else obj.job_id,
            "application_id": None if is_job else obj.id,
            "entity": "job" if is_job else "application",
            "from_status": old, "to_status": new, "at": utcnow(), "actor": _actor.get(),
            "reason": obj.__dict__.pop("_audit_reason", None),
            "attempt": None if is_job else obj.attempt,
        })
    if rows:
        # Core insert on the flush's own connection: same transaction, no recursive flush.
        session.connection().execute(insert(JobEvent.__table__), rows)


event.listen(Session, "after_flush", _record)
