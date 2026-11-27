"""Validate parsed commands against the database and carry them out.

Nothing here talks to Gmail or a model; it only reads/writes the database, so
every rule is unit-tested directly. APPLY never applies: it queues an
ApplicationRequest for Phase 6, which always asks for approval before submitting.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import set_status
from app.models import (
    Application,
    ApplicationRequest,
    ApplicationStatus,
    CommandOutcome,
    EmailMessage,
    EmailStatus,
    Job,
    JobStatus,
    RequestStatus,
)
from app.services.ai_analysis import current_analysis
from app.services.commands.parsing import JOB_ACTIONS, Action, Command, Unclear
from app.services.profile import get_profile
from app.template_filters import safe_url

ALREADY_IN_PIPELINE = {
    JobStatus.APPLICATION_REQUESTED, JobStatus.IN_PROGRESS, JobStatus.AWAITING_APPROVAL, JobStatus.APPLIED,
}

HELP_LINES = [
    ("APPLY JOB-001", "prepare an application (you approve before anything is submitted)"),
    ("APPLY JOB-001, JOB-003", "prepare several applications"),
    ("DETAILS JOB-002", "full analysis of a job"),
    ("STATUS JOB-012", "where an application stands: dates, attempts, evidence"),
    ("SHOW REQUIREMENTS JOB-001", "every requirement and how you match it"),
    ("APPROVE JOB-001", "submit a prepared application you've reviewed (exact command only)"),
    ("UPDATE PROFILE", "how to update your profile"),
    ("HELP", "this list"),
]


def ref(n: int) -> str:
    return f"JOB-{n:03d}"


@dataclass
class ActionResult:
    command: str
    job_number: int | None
    source: str
    raw: str
    outcome: str
    detail: str
    info: dict = field(default_factory=dict)  # data for the reply template (DETAILS / requirements)
    suggestion: str | None = None             # exact command the user can send to confirm


class CommandExecutor:
    def __init__(self, session: Session, project_root: Path, now: datetime,
                 message_received_at: datetime | None = None) -> None:
        self.session = session
        self.project_root = project_root
        self.now = now
        self.message_received_at = message_received_at

    # ------------------------------------------------------------------ dispatch
    def execute(self, command: Command) -> list[ActionResult]:
        if command.action in JOB_ACTIONS:
            return [self._job_action(command, n) for n in command.job_numbers]
        if command.action == Action.UPDATE_PROFILE:
            return [self._result(command, None, CommandOutcome.INFO_SENT, "How to update your profile",
                                 info={"profile_help": True})]
        return [self._result(command, None, CommandOutcome.INFO_SENT, "List of commands", info={"help": HELP_LINES})]

    def clarify(self, unclear: Unclear, suggestion: str | None) -> ActionResult:
        return ActionResult("UNCLEAR", None, "unclear", unclear.raw, CommandOutcome.NEEDS_CLARIFICATION,
                            f"Not acted on: the instruction {unclear.reason}.", suggestion=suggestion)

    def _job_action(self, command: Command, number: int) -> ActionResult:
        job = self.session.get(Job, number)
        if job is None:
            return self._result(command, number, CommandOutcome.REJECTED, f"{ref(number)} doesn't exist.")
        if command.action == Action.APPLY:
            return self._apply(command, job)
        if command.action == Action.APPROVE:
            return self._approve(command, job)
        if command.action == Action.DETAILS:
            return self._details(command, job)
        if command.action == Action.STATUS:
            return self._status(command, job)
        return self._requirements(command, job)

    def _result(self, command: Command, number: int | None, outcome: str, detail: str, info=None) -> ActionResult:
        return ActionResult(command.action, number, command.source, command.raw, outcome, detail, info or {})

    # ------------------------------------------------------------------ APPLY
    def _apply(self, command: Command, job: Job) -> ActionResult:
        label = f"{job.public_id} {job.title} at {job.company}"
        if not job.is_active:
            return self._result(command, job.id, CommandOutcome.REJECTED,
                                f"{label}: the posting is no longer listed on the company's board.")
        existing = self.session.scalars(select(ApplicationRequest).where(ApplicationRequest.job_id == job.id)).first()
        if job.status in ALREADY_IN_PIPELINE or (existing and existing.status == RequestStatus.REQUESTED):
            return self._result(command, job.id, CommandOutcome.DUPLICATE,
                                f"{label}: already {job.status.replace('_', ' ').lower()}; nothing new queued.")
        if existing:  # previously cancelled: reactivate rather than violate the one-request-per-job rule
            existing.status, existing.requested_at = RequestStatus.REQUESTED, self.now
        else:
            self.session.add(ApplicationRequest(job_id=job.id, status=RequestStatus.REQUESTED, requested_at=self.now))
        set_status(job, JobStatus.APPLICATION_REQUESTED, "you replied APPLY by email")
        job.application_requested_at = self.now
        self.session.flush()
        return self._result(command, job.id, CommandOutcome.ACCEPTED,
                            f"{label}: application request queued.",
                            info={"link": safe_url(job.apply_url) or safe_url(job.url)})

    # ------------------------------------------------------------------ APPROVE
    def _approve(self, command: Command, job: Job) -> ActionResult:
        """Approve the LATEST prepared attempt, only if you were sent its review first.
        Nothing is submitted here: submission re-checks every value first (submit-approved)."""
        label = f"{job.public_id} {job.title} at {job.company}"
        app = self.session.scalars(select(Application).where(Application.job_id == job.id)
                                   .order_by(Application.id.desc())).first()
        if app is None:
            return self._result(command, job.id, CommandOutcome.REJECTED,
                                f"{label}: there's no prepared application to approve yet.")
        if job.status == JobStatus.APPLIED or app.status == ApplicationStatus.APPLIED:
            return self._result(command, job.id, CommandOutcome.DUPLICATE, f"{label}: already applied.")
        if app.status == ApplicationStatus.APPROVED:
            return self._result(command, job.id, CommandOutcome.DUPLICATE,
                                f"{label}: already approved; submission is pending.")
        if app.status != ApplicationStatus.AWAITING_APPROVAL:
            why = {ApplicationStatus.NEEDS_INPUT: "some required questions still need your answers",
                   ApplicationStatus.MANUAL_ACTION_REQUIRED: "it has to be submitted by you on the website"}
            return self._result(command, job.id, CommandOutcome.REJECTED,
                                f"{label}: can't approve, {why.get(app.status, f'its status is {app.status}')}.")
        review = self.session.get(EmailMessage, app.review_email_id) if app.review_email_id else None
        if review is None or review.status != EmailStatus.SENT or review.sent_at is None:
            return self._result(command, job.id, CommandOutcome.REJECTED,
                                f"{label}: the review email for this attempt wasn't delivered, so it can't be approved.")
        if self.message_received_at is not None and _utc(self.message_received_at) < _utc(review.sent_at):
            return self._result(command, job.id, CommandOutcome.REJECTED,
                                f"{label}: your approval was sent before the latest review email. "
                                "Please check that email, then approve again.")
        set_status(app, ApplicationStatus.APPROVED, "you replied APPROVE by email after the review")
        app.approved_at = self.now
        app.notes = [*(app.notes or []), f"Approved by email at {self.now.isoformat(timespec='minutes')}"]
        self.session.flush()
        return self._result(command, job.id, CommandOutcome.ACCEPTED,
                            f"{label}: approved. Before submitting, every value is checked against the version "
                            "you reviewed; if anything differs you'll get a new review instead.")

    def missing_profile_info(self) -> list[str]:
        """Information an application will need that the profile doesn't have yet."""
        profile = get_profile(self.session)
        if profile is None:
            return ["Your profile hasn't been imported (python -m app.cli import-profile)."]
        missing = []
        if not profile.email:
            missing.append("email address")
        if not profile.phone:
            missing.append("phone number")
        resume = Path(profile.resume_path)
        if not (resume if resume.is_absolute() else self.project_root / resume).is_file():
            missing.append(f"resume PDF (expected at {profile.resume_path})")
        return missing

    # ------------------------------------------------------------------ information
    def _status(self, command: Command, job: Job) -> ActionResult:
        from app.services.tracking import job_history

        h = job_history(self.session, job.id)
        latest = h.latest
        info = {"job": _job_info(job), "status": {
            "dates": [(label, d) for label, d in [("Discovered", h.discovered_at), ("Emailed to you", h.emailed_at),
                                                  ("Application requested", h.requested_at),
                                                  ("Submitted", h.submitted_at)] if d],
            "attempts": len(h.applications),
            "latest": latest.status if latest else None,
            "confirmation": h.confirmation, "reference": h.confirmation_number,
            "problem": h.error if job.status != JobStatus.APPLIED else None,
            "recent": [(e.at, e.entity, e.to_status, e.reason) for e in h.events[-5:]],
        }}
        return self._result(command, job.id, CommandOutcome.INFO_SENT,
                            f"{job.public_id}: {job.status.replace('_', ' ').lower()}", info=info)

    def _details(self, command: Command, job: Job) -> ActionResult:
        a = current_analysis(self.session, job.id)
        info = {"job": _job_info(job)}
        if a is None:
            return self._result(command, job.id, CommandOutcome.INFO_SENT,
                                f"{job.public_id}: not analysed yet.", info=info)
        by_status: dict[str, list[str]] = {}
        for e in a.evidence:
            if e.category == "skill" and e.importance != "mentioned":
                by_status.setdefault(e.status, []).append(e.requirement)
        info["analysis"] = {
            "score": a.overall_score, "coverage_pct": round((a.coverage or 0) * 100),
            "explanation": a.score_explanation, "summary": a.summary if a.llm_status == "OK" else None,
            "matched": by_status.get("MATCHED", []), "partial": by_status.get("PARTIAL", []),
            "missing": by_status.get("MISSING", []), "concerns": list(a.concerns or []),
            "responsibilities": list(a.responsibilities or []) if a.llm_status == "OK" else [],
        }
        return self._result(command, job.id, CommandOutcome.INFO_SENT, f"{job.public_id}: details", info=info)

    def _requirements(self, command: Command, job: Job) -> ActionResult:
        a = current_analysis(self.session, job.id)
        info = {"job": _job_info(job)}
        if a is None:
            return self._result(command, job.id, CommandOutcome.INFO_SENT,
                                f"{job.public_id}: not analysed yet.", info=info)
        info["requirements"] = [
            {"status": e.status, "requirement": e.requirement, "importance": e.importance,
             "job_evidence": e.job_evidence[:200], "your_evidence": (e.candidate_evidence or "")[:200],
             "notes": e.notes}
            for e in a.evidence
        ]
        return self._result(command, job.id, CommandOutcome.INFO_SENT, f"{job.public_id}: requirements", info=info)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _job_info(job: Job) -> dict:
    return {"public_id": job.public_id, "title": job.title, "company": job.company, "location": job.location,
            "status": job.status, "link": safe_url(job.apply_url) or safe_url(job.url)}
