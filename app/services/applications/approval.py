"""Approving a prepared application: the rules shared by the email command (APPROVE JOB-xxx)
and the dashboard button. Approval never submits anything by itself: submit-approved fills
the form again and compares it with what you approved before clicking.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationStatus, EmailMessage, EmailStatus, Job, JobStatus, set_status

ACCEPTED, REJECTED, DUPLICATE = "ACCEPTED", "REJECTED", "DUPLICATE"


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class ApprovalResult:
    outcome: str
    detail: str


def latest_application(session: Session, job_id: int) -> Application | None:
    return session.scalars(select(Application).where(Application.job_id == job_id)
                           .order_by(Application.id.desc())).first()


def approve(session: Session, job: Job, now: datetime, *, via: str, received_at: datetime | None = None,
            reviewed_application_id: int | None = None) -> ApprovalResult:
    """Approve the LATEST prepared attempt.

    via="email":     its review email must have been delivered, and your reply must be newer than it.
    via="dashboard": you must be approving the attempt the page showed you (``reviewed_application_id``).
    """
    label = f"{job.public_id} {job.title} at {job.company}"
    app = latest_application(session, job.id)
    if app is None:
        return ApprovalResult(REJECTED, f"{label}: there's no prepared application to approve yet.")
    if job.status == JobStatus.APPLIED or app.status == ApplicationStatus.APPLIED:
        return ApprovalResult(DUPLICATE, f"{label}: already applied.")
    if app.status in (ApplicationStatus.APPROVED, ApplicationStatus.SUBMITTING):
        return ApprovalResult(DUPLICATE, f"{label}: already approved; submission is pending.")
    if app.status != ApplicationStatus.AWAITING_APPROVAL:
        why = {ApplicationStatus.NEEDS_INPUT: "some required questions still need your answers",
               ApplicationStatus.MANUAL_ACTION_REQUIRED: "it has to be submitted by you on the website"}
        return ApprovalResult(REJECTED, f"{label}: can't approve, {why.get(app.status, f'its status is {app.status}')}.")
    if via == "email":
        review = session.get(EmailMessage, app.review_email_id) if app.review_email_id else None
        if review is None or review.status != EmailStatus.SENT or review.sent_at is None:
            return ApprovalResult(REJECTED, f"{label}: the review email for this attempt wasn't delivered, "
                                            "so it can't be approved.")
        if received_at is not None and _utc(received_at) < _utc(review.sent_at):
            return ApprovalResult(REJECTED, f"{label}: your approval was sent before the latest review email. "
                                            "Please check that email, then approve again.")
        reason = "you replied APPROVE by email after the review"
    elif via == "dashboard":
        if reviewed_application_id != app.id:
            return ApprovalResult(REJECTED, f"{label}: a newer version was prepared since you opened the page. "
                                            "Please review it, then approve.")
        reason = "you approved on the dashboard after reviewing attempt " + str(app.attempt)
    else:
        raise ValueError(f"unknown approval channel {via!r}")
    set_status(app, ApplicationStatus.APPROVED, reason)
    app.approved_at = now
    app.notes = [*(app.notes or []), f"Approved via {via} at {now.isoformat(timespec='minutes')}"]
    session.flush()
    return ApprovalResult(ACCEPTED, f"{label}: approved. Before submitting, every value is checked against the "
                                    "version you reviewed; if anything differs you'll get a new review instead.")
