"""monitor-applications: application status monitoring + error recovery (scheduled).

Each run, in order:
  1. Crashed task runs: execution logs still RUNNING after ``stale_task_hours`` -> FAILED.
  2. Interrupted submissions: SUBMITTING after ``stale_in_progress_minutes`` -> UNVERIFIED
     (we can't know whether submit was clicked: never resubmitted, you're asked to check).
  3. Interrupted preparations: job IN_PROGRESS with no finished attempt -> re-queued.
  4. Outbox: review/result emails that failed to send are retried.
  5. Employer confirmations: for UNVERIFIED applications only, look for an employer email
     received AFTER the submission that confirms it. All of these must hold:
       - sender is the company's domain or a known applicant-tracking system,
       - Gmail shows it authenticated (DKIM or DMARC pass),
       - it names the company and says the application was received,
       - only one waiting application at that company, or the email names the job title.
     Then the application becomes APPLIED, citing that email as the evidence.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import (
    Application,
    ApplicationRequest,
    ApplicationStatus,
    ExecutionLog,
    ExecutionStatus,
    Job,
    JobEvent,
    JobStatus,
    RequestStatus,
    set_status,
)
from app.services.commands.inbox import IncomingEmail
from app.services.email.gmail import GmailError
from app.settings import Settings
from app.services.tracking.outbox import Outbox, OutboxReport, retry_outbox

logger = logging.getLogger(__name__)

ATS_DOMAINS = ("greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "myworkday.com",
               "smartrecruiters.com", "workablemail.com", "icims.com")
_RECEIVED = re.compile(
    r"thank(s| you) for (applying|your application|submitting your application)|"
    r"(we('ve| have)|has been|was|is) received( your)? application|received your application|"
    r"application (has been |was )?(received|submitted)|your application (for|to) .{0,120}? (has been|was) received|"
    r"successfully (applied|submitted)", re.I)
_AUTH_PASS = re.compile(r"\b(dkim|dmarc)=pass\b", re.I)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class Waiting:
    app_id: int
    job_id: int
    public_id: str
    company: str
    title: str
    board_token: str
    url: str
    submitted_at: datetime


def match_confirmation(email: IncomingEmail, w: Waiting, authorised: str,
                       same_company_waiting: int = 1) -> tuple[bool, str]:
    """Is this email reliable evidence that application ``w`` was received? (reason either way)"""
    if email.is_own_app_email or "SENT" in email.labels or email.from_address == (authorised or "").lower():
        return False, "sent by you or by this app"
    if email.received_at is None or email.received_at <= _utc(w.submitted_at):
        return False, "received before the submission"
    domain = email.from_address.rsplit("@", 1)[-1]
    company_domain = any(k and k in _slug(domain) for k in {_slug(w.company), _slug(w.board_token)})
    if not (company_domain or any(domain == d or domain.endswith("." + d) for d in ATS_DOMAINS)):
        return False, f"sender domain {domain} is neither the company's nor a known job-application system"
    if not _AUTH_PASS.search(email.auth_results):
        return False, "Gmail could not authenticate the sender (no DKIM/DMARC pass)"
    text = f"{email.subject}\n{email.text}"
    if _slug(w.company) not in _slug(text):
        return False, "the email doesn't name the company"
    hit = _RECEIVED.search(text)
    if not hit:
        return False, "the email doesn't say the application was received"
    if same_company_waiting > 1 and _slug(w.title) not in _slug(text):
        return False, "several applications at this company are waiting and the email doesn't name this job"
    return True, f'"{email.subject}" from {email.from_address} ({hit.group(0)})'


@dataclass
class MonitorReport:
    stale_tasks: int = 0
    interrupted_submissions: list[str] = field(default_factory=list)
    requeued: list[str] = field(default_factory=list)
    outbox: OutboxReport | None = None
    confirmed: list[str] = field(default_factory=list)
    still_unverified: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)   # steps that couldn't run, and why


class ApplicationMonitor:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, inbox=None,
                 send: Callable | None = None, now: Callable[[], datetime] = utcnow) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.cfg = settings.app_config.tracking
        self.inbox = inbox
        self.send = send
        self.now = now

    def run(self, current_task_id: int | None = None) -> MonitorReport:
        report = MonitorReport()
        report.stale_tasks = self._close_stale_tasks(current_task_id)
        report.interrupted_submissions = self._interrupted_submissions()
        report.requeued = self._requeue_stuck_preparations()
        outbox = Outbox(self.settings.project_root / self.cfg.outbox_dir, self.cfg.outbox_max_attempts)
        if self.send and outbox.pending():
            report.outbox = retry_outbox(outbox, self.send, self.session_factory, self.now)
        if not self.cfg.read_employer_emails:
            report.skipped.append("employer emails: switched off (tracking.read_employer_emails)")
        elif self.inbox is None:
            report.skipped.append("employer emails: Gmail not connected")
        else:
            self._employer_confirmations(report)
        return report

    # -------------------------------------------------------------- recovery
    def _close_stale_tasks(self, current_task_id: int | None) -> int:
        cutoff = self.now() - timedelta(hours=self.cfg.stale_task_hours)
        with session_scope(self.session_factory) as s:
            rows = [r for r in s.scalars(select(ExecutionLog).where(ExecutionLog.status == ExecutionStatus.RUNNING))
                    if r.id != current_task_id and _utc(r.started_at) < cutoff]
            for r in rows:
                r.status, r.finished_at = ExecutionStatus.FAILED, self.now()
                r.message = (f"Process ended without recording a result (crash, shutdown or sleep); "
                             f"closed by monitor-applications after {self.cfg.stale_task_hours} h")
            return len(rows)

    def _last_change(self, s: Session, job_id: int, application_id: int | None = None) -> datetime | None:
        q = select(JobEvent.at).where(JobEvent.job_id == job_id)
        if application_id:
            q = q.where(JobEvent.application_id == application_id)
        at = s.scalars(q.order_by(JobEvent.id.desc())).first()
        return _utc(at) if at else None

    def recover_now(self) -> tuple[list[str], list[str]]:
        """After a run was stopped on purpose: apply the recovery rules without the waiting period."""
        return self._interrupted_submissions(min_age_minutes=0), self._requeue_stuck_preparations(min_age_minutes=0)

    def _interrupted_submissions(self, min_age_minutes: int | None = None) -> list[str]:
        age = self.cfg.stale_in_progress_minutes if min_age_minutes is None else min_age_minutes
        cutoff = self.now() - timedelta(minutes=age)
        done = []
        with session_scope(self.session_factory) as s:
            for app, job in s.execute(select(Application, Job).join(Job, Job.id == Application.job_id)
                                      .where(Application.status == ApplicationStatus.SUBMITTING)).all():
                changed = self._last_change(s, job.id, app.id)
                if changed and changed > cutoff:
                    continue  # probably still running
                why = ("the submission was interrupted (crash, shutdown or sleep): it is unknown whether "
                       "submit was clicked, so it is NOT retried. Check your inbox for a confirmation.")
                set_status(app, ApplicationStatus.UNVERIFIED, why)
                set_status(job, JobStatus.MANUAL_ACTION_REQUIRED, why)
                app.error = why
                done.append(job.public_id)
        return done

    def _requeue_stuck_preparations(self, min_age_minutes: int | None = None) -> list[str]:
        age = self.cfg.stale_in_progress_minutes if min_age_minutes is None else min_age_minutes
        cutoff = self.now() - timedelta(minutes=age)
        done = []
        with session_scope(self.session_factory) as s:
            for job in s.scalars(select(Job).where(Job.status == JobStatus.IN_PROGRESS)):
                last = s.scalars(select(Application).where(Application.job_id == job.id)
                                 .order_by(Application.id.desc())).first()
                if last is not None and last.status == ApplicationStatus.NEEDS_INPUT:
                    continue  # normal: waiting for your answers
                changed = self._last_change(s, job.id)
                if changed and changed > cutoff:
                    continue  # probably still being prepared
                set_status(job, JobStatus.APPLICATION_REQUESTED,
                           "preparation was interrupted (crash, shutdown or sleep): queued again")
                done.append(job.public_id)
        return done

    # -------------------------------------------------------------- employer confirmations
    def _waiting(self) -> list[Waiting]:
        with session_scope(self.session_factory) as s:
            return [Waiting(a.id, j.id, j.public_id, j.company, j.title, j.board_token, j.url, a.submitted_at)
                    for a, j in s.execute(select(Application, Job).join(Job, Job.id == Application.job_id)
                                          .where(Application.status == ApplicationStatus.UNVERIFIED,
                                                 Application.submitted_at.is_not(None))).all()]

    def _employer_confirmations(self, report: MonitorReport) -> None:
        waiting = self._waiting()
        lookback = self.now() - timedelta(days=self.cfg.employer_email_lookback_days)
        authorised = self.settings.authorised_email or ""
        for w in waiting:
            if _utc(w.submitted_at) < lookback:
                report.still_unverified.append(f"{w.public_id} (older than the lookback window)")
                continue
            same = sum(1 for x in waiting if _slug(x.company) == _slug(w.company))
            # Narrow query: this company's name, after the submission second, not from you.
            query = f'"{w.company}" after:{int(_utc(w.submitted_at).timestamp())} -from:me'
            try:
                ids = self.inbox.search(query, limit=20)
                found = None
                for gid in ids:
                    ok, why = match_confirmation(self.inbox.get(gid), w, authorised, same)
                    if ok:
                        found = why
                        break
            except GmailError as exc:
                report.skipped.append(f"employer emails: {exc}")
                return
            if found:
                self._mark_applied(w, found)
                report.confirmed.append(w.public_id)
            else:
                report.still_unverified.append(w.public_id)

    def _mark_applied(self, w: Waiting, evidence: str) -> None:
        from app.services.applications.browser import PrepareResult, SubmitOutcome, SubmitResult
        from app.services.applications.submit import ApplicationSubmitter

        confirmation = f"Employer email {evidence}"[:500]
        with session_scope(self.session_factory) as s:
            app, job = s.get(Application, w.app_id), s.get(Job, w.job_id)
            if app.status != ApplicationStatus.UNVERIFIED:
                return
            why = f"confirmed by the employer's email: {evidence}"
            set_status(app, ApplicationStatus.APPLIED, why)
            set_status(job, JobStatus.APPLIED, why)
            app.confirmation, app.error = confirmation, None
            request = s.get(ApplicationRequest, app.request_id) if app.request_id else None
            if request:
                request.status = RequestStatus.COMPLETED
        if self.send:
            result = SubmitResult(outcome=SubmitOutcome.CONFIRMED, prepared=PrepareResult(outcome="READY", url=w.url),
                                  clicked=True, confirmation=confirmation)
            ApplicationSubmitter(self.session_factory, self.settings, None, self.send, now=self.now).email_result(
                w.app_id, w.public_id, w.title, w.company, w.url, ApplicationStatus.APPLIED, result,
                _utc(w.submitted_at), evidence="The employer's email confirmed your application")
