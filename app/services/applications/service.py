"""Module G (Phase 6a): prepare queued applications and ask you to review them.

For each queued APPLY request:
  job -> IN_PROGRESS, browser fills what it may and stops before Submit
  result -> Application row (every field, value, source, screenshot paths)
  job status: AWAITING_APPROVAL | IN_PROGRESS (needs input) | MANUAL_ACTION_REQUIRED | FAILED
  review email: what was filled and from where, what's missing, consent items, screenshots
Nothing is submitted in 6a. Approval + verified submission are Phase 6b.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import set_status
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
)
from app.services.applications.answers import AnswerBook, load_answers
from app.services.applications.browser import Outcome, PrepareResult
from app.services.applications.planner import Act
from app.services.email.compose import build_message, render
from app.services.email.gmail import GmailError
from app.services.profile import get_profile
from app.settings import Settings
from app.template_filters import safe_url
from app.models.activity import note

logger = logging.getLogger(__name__)

_STATUS = {
    Outcome.READY: (ApplicationStatus.AWAITING_APPROVAL, JobStatus.AWAITING_APPROVAL),
    Outcome.NEEDS_INPUT: (ApplicationStatus.NEEDS_INPUT, JobStatus.IN_PROGRESS),
    Outcome.BLOCKED: (ApplicationStatus.MANUAL_ACTION_REQUIRED, JobStatus.MANUAL_ACTION_REQUIRED),
    Outcome.NO_FORM: (ApplicationStatus.MANUAL_ACTION_REQUIRED, JobStatus.MANUAL_ACTION_REQUIRED),
    Outcome.FAILED: (ApplicationStatus.FAILED, JobStatus.FAILED),
}


def form_url(job: Job) -> str:
    """The page with the application form.

    Greenhouse postings often link to a company careers page that embeds the form
    in an iframe; Greenhouse's own hosted page for the same job is the standard form.
    """
    if job.source == "greenhouse":
        return f"https://job-boards.greenhouse.io/{job.board_token}/jobs/{job.external_id}"
    return safe_url(job.apply_url) or job.url


@dataclass
class PreparedReport:
    job_ref: str
    status: str
    filled: int = 0
    needs_input: list[str] = field(default_factory=list)
    detail: str = ""
    emailed: bool = False


class ApplicationPreparer:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, browser,
                 send: Callable | None = None, now: Callable[[], datetime] = utcnow) -> None:
        """``browser`` has ``prepare(url, book, tag) -> PrepareResult`` (real or fake);
        ``send`` delivers a MIME message (None: don't email)."""
        self.session_factory = session_factory
        self.settings = settings
        self.browser = browser
        self.send = send
        self.now = now
        self.cfg = settings.app_config.applications

    # ------------------------------------------------------------------ selection
    def _answers_path(self) -> Path:
        return self.settings.project_root / self.cfg.answers_file

    def select(self, session: Session, job_ids: list[int] | None) -> list[tuple[ApplicationRequest, Job]]:
        stmt = (select(ApplicationRequest, Job).join(Job, Job.id == ApplicationRequest.job_id)
                .where(ApplicationRequest.status == RequestStatus.REQUESTED)
                .order_by(ApplicationRequest.requested_at))
        if job_ids:
            return [(r, j) for r, j in session.execute(stmt.where(Job.id.in_(job_ids))).all()
                    if j.status not in (JobStatus.APPLIED,)]
        rows = []
        path = self._answers_path()
        # (Naukri jobs never get here: APPLY answers them with the link. Belt and braces below.)
        answers_changed_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) if path.exists() else None
        for request, job in session.execute(stmt).all():
            if job.source == "naukri":
                continue
            if job.status == JobStatus.APPLICATION_REQUESTED:
                rows.append((request, job))
            elif job.status == JobStatus.IN_PROGRESS and answers_changed_at:
                # Needed your input last time: retry automatically once you've updated answers.yaml.
                last = session.scalars(select(Application).where(Application.job_id == job.id)
                                       .order_by(Application.id.desc())).first()
                if last and last.status == ApplicationStatus.NEEDS_INPUT:
                    prepared = last.prepared_at
                    if prepared.tzinfo is None:  # SQLite returns naive datetimes; we always store UTC
                        prepared = prepared.replace(tzinfo=timezone.utc)
                    if answers_changed_at > prepared:
                        rows.append((request, job))
        return rows[: self.cfg.max_per_run]

    # ------------------------------------------------------------------ run
    def run(self, job_ids: list[int] | None = None) -> list[PreparedReport]:
        answers = load_answers(self._answers_path())
        with session_scope(self.session_factory) as s:
            profile = get_profile(s)
            if profile is None:
                raise ValueError("No profile in the database. Run: python -m app.cli import-profile")
            book = AnswerBook.build(profile, answers, self.settings.project_root)
            work = [(r.id, j.id, j.public_id, j.title, j.company, form_url(j))
                    for r, j in self.select(s, job_ids)]
            for _, job_id, *_ in work:
                set_status(s.get(Job, job_id), JobStatus.IN_PROGRESS, "preparing the application form")

        reports = []
        for request_id, job_id, public_id, title, company, url in work:
            with session_scope(self.session_factory) as s:
                attempt = 1 + len(s.scalars(select(Application.id).where(Application.job_id == job_id)).all())
            tag = f"{public_id}-attempt{attempt}"
            logger.info("Preparing %s (%s)", public_id, url)
            note(f"Preparing application for {public_id} ({title} at {company})", kind="preparing")
            result: PrepareResult = self.browser.prepare(url, book, tag=tag)
            reports.append(self._record(request_id, job_id, public_id, title, company, url, attempt, result))
        return reports

    def _record(self, request_id: int, job_id: int, public_id: str, title: str, company: str, url: str,
                attempt: int, result: PrepareResult) -> PreparedReport:
        app_status, job_status = _STATUS[result.outcome]
        notes = []
        if result.invisible_captcha:
            notes.append("The site uses an invisible CAPTCHA. At submission it may ask for a human check; "
                         "if it does, you'll be asked to submit yourself.")
        fields = [{"page": f.page, "label": f.label, "action": f.action, "value": f.value, "shown": f.shown,
                   "source": f.source, "required": f.required, "reason": f.reason} for f in result.fields]
        needs = [{"label": f.label, "reason": f.reason, "page": f.page} for f in result.needs_input]
        with session_scope(self.session_factory) as s:
            app = Application(job_id=job_id, request_id=request_id, attempt=attempt, status=app_status, url=url,
                              final_url=result.final_url, pages=result.pages, submit_label=result.submit_label,
                              fields=fields, needs_input=needs, consent_items=[c.label for c in result.consent],
                              screenshots=result.screenshots, notes=notes, error=result.error,
                              blocker=f"{result.blocker.kind}: {result.blocker.detail}"[:300] if result.blocker else None,
                              prepared_at=self.now())
            why = f"prepared (attempt {attempt}): {app_status}" + (f" - {result.error or (result.blocker.detail if result.blocker else '')}" if result.error or result.blocker else "")
            if needs:
                why += f" - {len(needs)} question(s) need your answers"
            # The reason must be attached BEFORE anything can flush the new row (s.get may autoflush).
            app._audit_reason = why
            s.add(app)
            set_status(s.get(Job, job_id), job_status, why)
            s.flush()
            app_id = app.id

        report = PreparedReport(public_id, app_status,
                                filled=sum(1 for f in fields if f["action"] in (Act.FILL, Act.SELECT, Act.UPLOAD, Act.CHECK)),
                                needs_input=[n["label"] for n in needs],
                                detail=result.error or (result.blocker.detail if result.blocker else ""))
        if self.send:
            report.emailed = self._email(app_id, public_id, title, company, url, app_status, result, fields, needs, notes)
        return report

    def _email(self, app_id: int, public_id: str, title: str, company: str, url: str, status: str,
               result: PrepareResult, fields: list[dict], needs: list[dict], notes: list[str]) -> bool:
        subject = {
            ApplicationStatus.AWAITING_APPROVAL: f"Daily Job Hunter – Review application: {title} at {company} ({public_id})",
            ApplicationStatus.NEEDS_INPUT: f"Daily Job Hunter – Information needed: {title} at {company} ({public_id})",
            ApplicationStatus.MANUAL_ACTION_REQUIRED: f"Daily Job Hunter – Please apply manually: {title} at {company} ({public_id})",
            ApplicationStatus.FAILED: f"Daily Job Hunter – Could not prepare: {title} at {company} ({public_id})",
        }[status][:300]
        filled = [f for f in fields if f["action"] in (Act.FILL, Act.SELECT, Act.UPLOAD, Act.CHECK)]
        blank = [f for f in fields if f["action"] == Act.LEAVE_BLANK]
        html, text = render(
            "application_review", self.settings.app_config.app.timezone, status=status, public_id=public_id,
            title=title, company=company, link=safe_url(url), filled=filled, needs=needs, blank=blank,
            consent=[c.label for c in result.consent], notes=notes, error=result.error,
            blocker=result.blocker.detail if result.blocker else None, submit_label=result.submit_label,
            answers_file=self.cfg.answers_file,
        )
        shots = [Path(p) for p in result.screenshots if Path(p).is_file()]
        shots = shots[:1] + shots[-1:] if len(shots) > self.cfg.attach_screenshots and self.cfg.attach_screenshots >= 2 \
            else shots[: self.cfg.attach_screenshots]
        to = self.settings.authorised_email
        message = build_message(to, subject, text, html, attachments=list(dict.fromkeys(shots)))
        try:
            sent = self.send(message)
        except GmailError as exc:
            logger.error("Review email for %s failed: %s", public_id, exc)
            with session_scope(self.session_factory) as s:
                row = EmailMessage(kind=EmailKind.APPLICATION_REVIEW, status=EmailStatus.FAILED, to_address=to,
                                   subject=subject, error=str(exc)[:2000], created_at=self.now())
                s.add(row)
                s.flush()
                s.get(Application, app_id).review_email_id = row.id
            return False
        with session_scope(self.session_factory) as s:
            row = EmailMessage(kind=EmailKind.APPLICATION_REVIEW, status=EmailStatus.SENT, to_address=to,
                               subject=subject, gmail_message_id=sent.message_id, gmail_thread_id=sent.thread_id,
                               created_at=self.now(), sent_at=self.now())
            s.add(row)
            s.flush()
            s.get(Application, app_id).review_email_id = row.id
        return True
