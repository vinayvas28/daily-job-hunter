"""Every email the app sends, with delivery status and Gmail thread (Module E)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


class EmailKind:
    DAILY_DIGEST = "DAILY_DIGEST"
    TEST = "TEST"
    NOTIFICATION = "NOTIFICATION"  # Phase 7: application status emails
    COMMAND_REPLY = "COMMAND_REPLY"  # Phase 5: answer to an emailed command
    APPLICATION_REVIEW = "APPLICATION_REVIEW"  # Phase 6: prepared form for your approval / input
    APPLICATION_RESULT = "APPLICATION_RESULT"  # Phase 6b: submitted / failed / unverified (Module I)


class EmailStatus:
    PENDING = "PENDING"  # recorded, send in progress (a crash leaves this visible)
    SENT = "SENT"
    FAILED = "FAILED"


class EmailMessage(Base):
    __tablename__ = "email_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    to_address: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(300))
    job_ids: Mapped[list[int]] = mapped_column(JSON, default=list)   # jobs included, in email order
    gmail_message_id: Mapped[str | None] = mapped_column(String(100), index=True)
    gmail_thread_id: Mapped[str | None] = mapped_column(String(100), index=True)  # replies are matched by thread
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
