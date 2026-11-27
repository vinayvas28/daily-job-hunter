"""Record an application YOU made (or confirmed) yourself, with your evidence.

The assistant never marks a job APPLIED on its own without verified evidence. When you
applied by hand, or you've seen the employer's confirmation yourself, you can record it:
the audit trail and the application keep your evidence and show it came from you.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationRequest, ApplicationStatus, Job, JobStatus, RequestStatus, set_status


def record_manual_application(session: Session, job_id: int, evidence: str, now: datetime,
                              confirmation_number: str | None = None) -> str:
    evidence = (evidence or "").strip()
    if len(evidence) < 10:
        raise ValueError("Describe your evidence (at least 10 characters), e.g. "
                         '"Greenhouse confirmation email, 28 Nov, subject: Thank you for applying".')
    job = session.get(Job, job_id)
    if job is None:
        raise ValueError(f"JOB-{job_id:03d} doesn't exist.")
    if job.status == JobStatus.APPLIED:
        raise ValueError(f"{job.public_id} is already recorded as APPLIED.")
    latest = session.scalars(select(Application).where(Application.job_id == job_id)
                             .order_by(Application.id.desc())).first()
    if latest is not None and latest.status in (ApplicationStatus.APPROVED, ApplicationStatus.SUBMITTING):
        raise ValueError(f"{job.public_id} has an approved submission pending; wait for submit-approved first.")
    why = f"recorded by you: {evidence}"[:2000]
    if latest is not None and latest.status in (ApplicationStatus.UNVERIFIED, ApplicationStatus.MANUAL_ACTION_REQUIRED,
                                                ApplicationStatus.NEEDS_INPUT, ApplicationStatus.AWAITING_APPROVAL,
                                                ApplicationStatus.FAILED):
        set_status(latest, ApplicationStatus.APPLIED, why)
        latest.confirmation = f"Recorded by you: {evidence}"[:500]
        latest.confirmation_number = confirmation_number or latest.confirmation_number
        latest.submitted_at = latest.submitted_at or now
        latest.error = None
    set_status(job, JobStatus.APPLIED, why)
    for request in session.scalars(select(ApplicationRequest).where(ApplicationRequest.job_id == job_id,
                                                                    ApplicationRequest.status == RequestStatus.REQUESTED)):
        request.status = RequestStatus.COMPLETED
    return job.public_id
