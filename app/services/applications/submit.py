"""Phase 6b: submit APPROVED applications, verify, record, and email the result (Module I).

Result -> records:
  CONFIRMED  -> application APPLIED (+ confirmation text/number, submitted_at), job APPLIED, request COMPLETED
  UNVERIFIED -> application UNVERIFIED, job MANUAL_ACTION_REQUIRED: you check your email; NEVER resubmitted
  REJECTED   -> application FAILED (form errors listed), job FAILED
  BLOCKED    -> application MANUAL_ACTION_REQUIRED, job MANUAL_ACTION_REQUIRED (manual link)
  CHANGED    -> application SUPERSEDED, job re-queued (APPLICATION_REQUESTED): a fresh review follows
  FAILED     -> nothing was clicked: stays APPROVED and is retried, up to max_submit_attempts
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import (
    Application,
    ApplicationRequest,
    ApplicationStatus,
    EmailKind,
    EmailMessage,
    EmailStatus,
    Job,
    JobStatus,
    RequestStatus,
    set_status,
)
from app.services.applications.answers import AnswerBook, load_answers
from app.services.applications.browser import ApprovedForm, SubmitOutcome, SubmitResult
from app.services.email.compose import build_message, render
from app.services.email.gmail import GmailError
from app.services.profile import get_profile
from app.settings import Settings
from app.template_filters import safe_url
from app.models.activity import note

logger = logging.getLogger(__name__)

_RECORD = {
    SubmitOutcome.CONFIRMED: (ApplicationStatus.APPLIED, JobStatus.APPLIED),
    SubmitOutcome.UNVERIFIED: (ApplicationStatus.UNVERIFIED, JobStatus.MANUAL_ACTION_REQUIRED),
    SubmitOutcome.REJECTED: (ApplicationStatus.FAILED, JobStatus.FAILED),
    SubmitOutcome.BLOCKED: (ApplicationStatus.MANUAL_ACTION_REQUIRED, JobStatus.MANUAL_ACTION_REQUIRED),
    SubmitOutcome.CHANGED: (ApplicationStatus.SUPERSEDED, JobStatus.APPLICATION_REQUESTED),
}


_WHY = {
    SubmitOutcome.CONFIRMED: lambda r: (f'submitted; the page confirmed: "{(r.confirmation or "")[:200]}"'
                                        + (" (after entering the security code emailed to you)"
                                           if r.security_code == "entered" else "")),
    SubmitOutcome.UNVERIFIED: lambda r: f"submit clicked once; no confirmation ({r.detail})",
    SubmitOutcome.REJECTED: lambda r: f"submit clicked; the form showed errors ({r.detail})",
    SubmitOutcome.BLOCKED: lambda r: f"blocked: {r.detail}",
    SubmitOutcome.CHANGED: lambda r: "not submitted: form differs from the approved review; new review follows: "
                                     + "; ".join(r.differences[:5] or [r.detail]),
}


@dataclass
class SubmitReport:
    job_ref: str
    outcome: str
    status: str
    detail: str = ""
    confirmation_number: str | None = None
    emailed: bool = False


class ApplicationSubmitter:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, browser,
                 send: Callable | None = None, now: Callable[[], datetime] = utcnow, inbox=None) -> None:
        """``inbox``: Gmail reader used only to fetch a security code the site emails after Submit."""
        self.inbox = inbox
        self.session_factory = session_factory
        self.settings = settings
        self.browser = browser
        self.send = send
        self.now = now
        self.cfg = settings.app_config.applications

    def run(self, dry_run: bool = False) -> list[SubmitReport]:
        if not self.cfg.submission_enabled and not dry_run:
            raise ValueError("Submission is switched off (applications.submission_enabled: false in config.yaml).")
        from app.services.applications.service import form_url

        answers = load_answers(self.settings.project_root / self.cfg.answers_file)
        with session_scope(self.session_factory) as s:
            profile = get_profile(s)
            if profile is None:
                raise ValueError("No profile in the database. Run: python -m app.cli import-profile")
            book = AnswerBook.build(profile, answers, self.settings.project_root)
            work = []
            for app, job in s.execute(select(Application, Job).join(Job, Job.id == Application.job_id)
                                      .where(Application.status == ApplicationStatus.APPROVED)
                                      .order_by(Application.approved_at)).all():
                if job.status == JobStatus.APPLIED:  # belt and braces: never a second submission
                    set_status(app, ApplicationStatus.SUPERSEDED, "job already APPLIED: never submitted twice")
                    continue
                work.append((app.id, job.id, job.public_id, job.title, job.company, form_url(job), app.attempt,
                             ApprovedForm(list(app.fields), list(app.consent_items), app.submit_label or "")))

        reports = []
        for app_id, job_id, public_id, title, company, url, attempt, approved in work[: self.cfg.max_per_run]:
            logger.info("Submitting %s (dry run: %s)", public_id, dry_run)
            note(f"Submitting {public_id}" + (" (dry run)" if dry_run else ""), kind="submitting")
            if not dry_run:
                # Committed BEFORE the browser starts: if the process dies mid-submission, this
                # application is never picked up again (only APPROVED ones are), so no duplicate.
                with session_scope(self.session_factory) as s:
                    set_status(s.get(Application, app_id), ApplicationStatus.SUBMITTING, "submission started")
            result = self.browser.submit(url, book, approved, tag=f"{public_id}-attempt{attempt}-submit",
                                         dry_run=dry_run, code_provider=self._code_reader(company))
            if dry_run:
                reports.append(SubmitReport(public_id, result.outcome, "APPROVED (dry run: nothing clicked)",
                                            result.detail or "; ".join(result.differences)))
                continue
            reports.append(self._record(app_id, job_id, public_id, title, company, url, result))
        return reports

    def _code_reader(self, company: str):
        if self.inbox is None or not self.cfg.fill_email_security_codes:
            return None
        from app.services.tracking.security_codes import SecurityCodeReader

        return SecurityCodeReader(self.inbox, self.settings.authorised_email or "", company,
                                  wait_seconds=self.cfg.security_code_wait_seconds)

    def _record(self, app_id: int, job_id: int, public_id: str, title: str, company: str, url: str,
                result: SubmitResult) -> SubmitReport:
        now = self.now()
        with session_scope(self.session_factory) as s:
            app, job = s.get(Application, app_id), s.get(Job, job_id)
            app.screenshots = [*(app.screenshots or []), *[p for p in result.screenshots if p not in (app.screenshots or [])]]
            if result.outcome == SubmitOutcome.FAILED:
                # Nothing was clicked: safe to retry, within a limit.
                app.submit_attempts = (app.submit_attempts or 0) + 1
                app.error = result.detail[:2000]
                if app.submit_attempts < self.cfg.max_submit_attempts:
                    set_status(app, ApplicationStatus.APPROVED, f"not submitted (nothing clicked), will retry: {result.detail}")
                    return SubmitReport(public_id, result.outcome, ApplicationStatus.APPROVED,
                                        f"not submitted ({result.detail}); will retry")
                why = f"gave up after {app.submit_attempts} attempts that failed before clicking: {result.detail}"
                set_status(app, ApplicationStatus.FAILED, why)
                set_status(job, JobStatus.FAILED, why)
            else:
                why = _WHY[result.outcome](result)
                set_status(app, _RECORD[result.outcome][0], why)
                set_status(job, _RECORD[result.outcome][1], why)
                app.error = None if result.outcome == SubmitOutcome.CONFIRMED else result.detail[:2000]
            if result.clicked:
                app.submitted_at = now
            if result.outcome == SubmitOutcome.CONFIRMED:
                app.confirmation, app.confirmation_number = result.confirmation, result.confirmation_number
                request = s.get(ApplicationRequest, app.request_id) if app.request_id else None
                if request:
                    request.status = RequestStatus.COMPLETED
            status = app.status
        report = SubmitReport(public_id, result.outcome, status, result.detail, result.confirmation_number)
        if self.send:
            report.emailed = self.email_result(app_id, public_id, title, company, url, status, result, now)
        return report

    def email_result(self, app_id: int, public_id: str, title: str, company: str, url: str, status: str,
                     result: SubmitResult, when: datetime, evidence: str | None = None) -> bool:
        """Module I email. ``evidence`` names where the confirmation came from (default: the page)."""
        subject = {
            ApplicationStatus.APPLIED: f"Daily Job Hunter – Application submitted: {title} at {company} ({public_id})",
            ApplicationStatus.UNVERIFIED: f"Daily Job Hunter – Please check: was your application received? {title} ({public_id})",
            ApplicationStatus.SUPERSEDED: f"Daily Job Hunter – Not submitted (form changed): {title} at {company} ({public_id})",
            ApplicationStatus.MANUAL_ACTION_REQUIRED: f"Daily Job Hunter – Please submit manually: {title} at {company} ({public_id})",
        }.get(status, f"Daily Job Hunter – Application failed: {title} at {company} ({public_id})")[:300]
        html, text = render("application_result", self.settings.app_config.app.timezone, status=status,
                            outcome=result.outcome, public_id=public_id, title=title, company=company,
                            link=safe_url(url), when=when, clicked=result.clicked, detail=result.detail,
                            differences=result.differences, confirmation=result.confirmation,
                            confirmation_number=result.confirmation_number,
                            evidence=evidence or "The page confirmed your application")
        shots = [Path(p) for p in result.screenshots[-1:] if Path(p).is_file()]
        to = self.settings.authorised_email
        message = build_message(to, subject, text, html, attachments=shots)
        error = None
        try:
            sent = self.send(message)
        except GmailError as exc:
            logger.error("Result email for %s failed: %s", public_id, exc)
            sent, error = None, str(exc)[:2000]
        with session_scope(self.session_factory) as s:
            row = EmailMessage(kind=EmailKind.APPLICATION_RESULT, to_address=to, subject=subject, created_at=self.now(),
                               status=EmailStatus.SENT if sent else EmailStatus.FAILED,
                               gmail_message_id=sent.message_id if sent else None,
                               gmail_thread_id=sent.thread_id if sent else None,
                               sent_at=self.now() if sent else None, error=error)
            s.add(row)
            s.flush()
            s.get(Application, app_id).result_email_id = row.id
        return sent is not None
