"""Email command processing records (Module F): what was read, decided and done.

Together these tables are the audit log: every inbound email gets one
InboundMessage row (even ignored ones), every command found gets a
CommandAction row with its outcome, and accepted APPLY commands create an
ApplicationRequest for Phase 6.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, utcnow


class InboundStatus:
    PROCESSED = "PROCESSED"            # commands handled and reply sent
    REPLY_FAILED = "REPLY_FAILED"      # commands handled, reply email failed (retried next run)
    NO_COMMAND = "NO_COMMAND"          # authorised, but nothing actionable (e.g. "thanks!")
    UNAUTHORISED = "UNAUTHORISED"      # sender failed verification: ignored, no reply
    ERROR = "ERROR"                    # unexpected failure while processing


class CommandOutcome:
    ACCEPTED = "ACCEPTED"                        # action taken / request queued
    DUPLICATE = "DUPLICATE"                      # already requested/in progress/applied
    REJECTED = "REJECTED"                        # invalid (unknown job, closed posting, ...)
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"  # ambiguous: not executed, user asked to confirm
    INFO_SENT = "INFO_SENT"                      # DETAILS / SHOW REQUIREMENTS / HELP / UPDATE PROFILE


class RequestStatus:
    REQUESTED = "REQUESTED"            # waiting for Phase 6 browser automation
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"            # application submitted and confirmed


class InboundMessage(Base):
    __tablename__ = "inbound_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_message_id: Mapped[str] = mapped_column(String(100), unique=True)  # never processed twice
    gmail_thread_id: Mapped[str] = mapped_column(String(100), index=True)
    from_address: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str] = mapped_column(String(500), default="")
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), index=True)
    verification: Mapped[str] = mapped_column(String(200), default="")  # why the sender was (not) trusted
    command_text: Mapped[str] = mapped_column(Text, default="")         # reply text after quotes removed
    reply_email_id: Mapped[int | None] = mapped_column(ForeignKey("email_messages.id"))
    error: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    actions: Mapped[list[CommandAction]] = relationship(
        back_populates="inbound", order_by="CommandAction.id", cascade="all, delete-orphan"
    )


class CommandAction(Base):
    __tablename__ = "command_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    inbound_id: Mapped[int] = mapped_column(ForeignKey("inbound_messages.id", ondelete="CASCADE"), index=True)
    command: Mapped[str] = mapped_column(String(30))       # APPLY | DETAILS | SHOW_REQUIREMENTS | ...
    job_id: Mapped[int | None] = mapped_column(Integer, index=True)
    job_ref: Mapped[str] = mapped_column(String(20), default="")   # as written, e.g. "JOB-001"
    source: Mapped[str] = mapped_column(String(20))        # strict | sentence | llm_suggestion
    raw_text: Mapped[str] = mapped_column(Text)            # the line it came from
    outcome: Mapped[str] = mapped_column(String(30), index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    inbound: Mapped[InboundMessage] = relationship(back_populates="actions")


class ApplicationRequest(Base):
    __tablename__ = "application_requests"
    __table_args__ = (UniqueConstraint("job_id", name="uq_application_request_job"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    command_action_id: Mapped[int | None] = mapped_column(ForeignKey("command_actions.id"))
    status: Mapped[str] = mapped_column(String(20), default=RequestStatus.REQUESTED, index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    notes: Mapped[str] = mapped_column(Text, default="")
