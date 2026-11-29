"""Live activity log: short plain-language events for the Logs page, and the email watcher's heartbeat.

``app.log`` stays the complete raw log for debugging. This table holds only the events a person wants to
see: a step started or finished, an email was sent, an application is being prepared, the watcher found a
reply. Each event is tied to the run (``execution_logs`` row) that produced it, so the page can group them.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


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
