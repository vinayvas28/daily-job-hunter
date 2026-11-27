"""One job's full application history (Module H), shared by the CLI, the STATUS email
command and the dashboard."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationRequest, Job, JobEvent


@dataclass
class JobHistory:
    job: Job
    discovered_at: datetime | None
    shortlisted_at: datetime | None
    emailed_at: datetime | None
    requested_at: datetime | None
    submitted_at: datetime | None
    applications: list[Application] = field(default_factory=list)
    events: list[JobEvent] = field(default_factory=list)

    @property
    def latest(self) -> Application | None:
        return self.applications[-1] if self.applications else None

    @property
    def confirmation(self) -> str | None:
        return next((a.confirmation for a in reversed(self.applications) if a.confirmation), None)

    @property
    def confirmation_number(self) -> str | None:
        return next((a.confirmation_number for a in reversed(self.applications) if a.confirmation_number), None)

    @property
    def error(self) -> str | None:
        latest = self.latest
        return (latest.error or latest.blocker) if latest else None


def job_history(session: Session, job_id: int) -> JobHistory | None:
    job = session.get(Job, job_id)
    if job is None:
        return None
    apps = list(session.scalars(select(Application).where(Application.job_id == job_id).order_by(Application.id)))
    events = list(session.scalars(select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.at, JobEvent.id)))
    request = session.scalars(select(ApplicationRequest).where(ApplicationRequest.job_id == job_id)
                              .order_by(ApplicationRequest.id)).first()
    return JobHistory(
        job=job, discovered_at=job.first_seen_at, shortlisted_at=job.shortlisted_at, emailed_at=job.emailed_at,
        requested_at=job.application_requested_at or (request.requested_at if request else None),
        submitted_at=next((a.submitted_at for a in reversed(apps) if a.submitted_at), None),
        applications=apps, events=events)
