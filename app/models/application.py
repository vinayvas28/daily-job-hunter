"""Application attempts (Module H): what was filled, what's missing, what's next."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


class ApplicationStatus:
    NEEDS_INPUT = "NEEDS_INPUT"                  # required answers missing; you were asked
    AWAITING_APPROVAL = "AWAITING_APPROVAL"      # fully prepared, stopped before Submit
    MANUAL_ACTION_REQUIRED = "MANUAL_ACTION_REQUIRED"  # CAPTCHA / login / no form: apply yourself
    FAILED = "FAILED"                            # error while preparing (see error)
    APPROVED = "APPROVED"                        # you approved; submission pending (re-checked first)
    SUBMITTING = "SUBMITTING"                    # browser running the submission now (a crash leaves this)
    APPLIED = "APPLIED"                          # submitted AND a confirmation was seen
    UNVERIFIED = "UNVERIFIED"                    # submit clicked, no clear confirmation: never resubmitted
    SUPERSEDED = "SUPERSEDED"                    # form/answers changed after approval: a new review follows


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("application_requests.id"))
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(30), index=True)
    url: Mapped[str] = mapped_column(String(1000))
    final_url: Mapped[str | None] = mapped_column(String(1000))
    pages: Mapped[int] = mapped_column(Integer, default=0)
    submit_label: Mapped[str | None] = mapped_column(String(200))
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)   # every field: label/action/value/shown/source
    needs_input: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    consent_items: Mapped[list[str]] = mapped_column(JSON, default=list)
    screenshots: Mapped[list[str]] = mapped_column(JSON, default=list)
    blocker: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text)
    review_email_id: Mapped[int | None] = mapped_column(ForeignKey("email_messages.id"))
    prepared_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmation: Mapped[str | None] = mapped_column(Text)               # evidence text from the page
    confirmation_number: Mapped[str | None] = mapped_column(String(100))
    submit_attempts: Mapped[int] = mapped_column(Integer, default=0)     # runs that failed BEFORE clicking submit
    result_email_id: Mapped[int | None] = mapped_column(ForeignKey("email_messages.id"))
