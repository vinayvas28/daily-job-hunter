"""Daily digest email (Modules D + E): shortlist, render, send, record.

Order of operations (each step leaves the database consistent):
  1. shortlist + render                       (nothing written)
  2. --dry-run: write preview files, stop     (nothing written)
  3. connect to Gmail                         (auth errors stop here, nothing written)
  4. record email PENDING, jobs SHORTLISTED   (a crash during sending stays visible)
  5. send -> email SENT, jobs EMAILED         | failure -> email FAILED, jobs back to DISCOVERED
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import EmailKind, EmailMessage, EmailStatus, Job, JobAnalysis, JobStatus, LlmStatus
from app.services.email.compose import build_message, render
from app.services.email.gmail import GmailError, SentMessage
from app.services.shortlist import select_shortlist
from app.settings import Settings
from app.template_filters import make_localtime, safe_url

logger = logging.getLogger(__name__)
Sender = Callable  # (MimeMessage) -> SentMessage

COMMANDS = [
    ("APPLY JOB-001", "prepare an application (you approve before anything is submitted)"),
    ("APPLY JOB-001, JOB-003", "prepare several applications"),
    ("DETAILS JOB-002", "send the full analysis of a job"),
    ("SHOW REQUIREMENTS JOB-001", "list every requirement and how you match it"),
    ("UPDATE PROFILE", "instructions for updating your profile"),
]


@dataclass
class DigestJob:
    public_id: str
    title: str
    company: str
    location: str
    posted: str
    experience: str
    salary: str
    score: int
    coverage_pct: int
    summary: str
    summary_source: str           # "ai" (grounding-checked model text) or "posting" (quoted)
    required_skills: list[str]
    preferred: list[str]
    matched: list[str]
    partial: list[str]
    missing: list[str]
    concerns: list[str]
    link: str | None
    via_naukri: bool = False      # from your Naukri alert: you apply on Naukri yourself


@dataclass
class DigestReport:
    subject: str = ""
    job_ids: list[int] = field(default_factory=list)
    public_ids: list[str] = field(default_factory=list)
    below_min_score: int = 0
    not_analysed: int = 0
    sent: bool = False
    skipped_reason: str | None = None
    email_id: int | None = None
    thread_id: str | None = None
    preview_paths: list[Path] = field(default_factory=list)
    error: str | None = None


def _posting_summary(description: str, limit: int = 300) -> str:
    """Opening of the posting's role section, quoted verbatim (fallback when no AI summary).

    Many postings open with a company blurb ("X is the trusted platform for ..."),
    so text from the role/responsibilities section is preferred, then untitled
    text; ignored sections (about us, benefits, legal) are never quoted.
    """
    from app.services.ai_analysis.requirements import Section, split_sections

    lines = split_sections(description or "")
    role = [l.text for l in lines if l.section == Section.RESPONSIBILITIES]
    general = [l.text for l in lines if l.section == Section.GENERAL]
    text = re.sub(r"\s+", " ", " ".join(role or general or [description or ""])).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > 80 else cut.rsplit(" ", 1)[0] + " …")


def build_digest_job(job: Job, analysis: JobAnalysis, localtime) -> DigestJob:
    by_status: dict[str, list[str]] = {}
    for e in analysis.evidence:
        if e.category == "skill" and e.importance != "mentioned":
            by_status.setdefault(e.status, []).append(e.requirement)
    use_ai = analysis.llm_status == LlmStatus.OK and bool(analysis.summary)
    return DigestJob(
        public_id=job.public_id, title=job.title, company=job.company,
        location=job.location or "Not stated",
        posted=localtime(job.posted_at, "%d %b %Y") if job.posted_at else "Not stated",
        experience=analysis.required_experience or "Not specified",
        salary=job.salary_text or "Not stated",
        score=analysis.overall_score or 0,
        coverage_pct=round((analysis.coverage or 0) * 100),
        summary=analysis.summary if use_ai else _posting_summary(job.description),
        summary_source="ai" if use_ai else "posting",
        required_skills=list(analysis.required_skills or []),
        preferred=list(analysis.preferred_qualifications or []),
        matched=by_status.get("MATCHED", []), partial=by_status.get("PARTIAL", []),
        missing=by_status.get("MISSING", []),
        concerns=[c for c in (analysis.concerns or []) if not c.startswith("Missing required skill")],
        link=safe_url(job.apply_url) or safe_url(job.url),
        via_naukri=job.source == "naukri",
    )


def digest_subject(count: int, now: datetime, localtime) -> str:
    date = localtime(now, "%d %b %Y")
    if count == 0:
        return f"Daily Job Hunter – No New Opportunities – {date}"
    noun = "Opportunity" if count == 1 else "Opportunities"
    return f"Daily Job Hunter – {count} New {noun} – {date}"


class DailyDigestService:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings,
                 connect_sender: Callable[[], Sender] | None = None,
                 now: Callable[[], datetime] = utcnow) -> None:
        """``connect_sender`` returns a send function; it's only called for real sends,
        so dry runs work without Gmail authorisation."""
        self.session_factory = session_factory
        self.settings = settings
        self.connect_sender = connect_sender
        self.now = now
        self.tz = settings.app_config.app.timezone
        self.localtime = make_localtime(self.tz)

    def run(self, dry_run: bool = False) -> DigestReport:
        cfg = self.settings.app_config
        now = self.now()
        report = DigestReport()

        with session_scope(self.session_factory) as session:
            result = select_shortlist(session, cfg.shortlist.daily_size, cfg.shortlist.min_score)
            items = [build_digest_job(job, analysis, self.localtime) for job, analysis in result.picks]
            report.job_ids = [job.id for job, _ in result.picks]
        report.public_ids = [i.public_id for i in items]
        report.below_min_score, report.not_analysed = result.below_min_score, result.not_analysed
        report.subject = digest_subject(len(items), now, self.localtime)

        if not items and not cfg.email.send_when_empty:
            report.skipped_reason = "no qualifying jobs and email.send_when_empty is false"
            return report

        html, text = render(
            "daily_digest", self.tz, jobs=items, target=cfg.shortlist.daily_size,
            min_score=cfg.shortlist.min_score, below_min_score=result.below_min_score,
            not_analysed=result.not_analysed, commands=COMMANDS,
            commands_enabled=cfg.email.commands_enabled, generated_at=now,
        )

        if dry_run:
            report.preview_paths = self._write_preview(now, html, text)
            return report

        recipient = self.settings.authorised_email
        if not recipient:
            raise GmailError("AUTHORISED_EMAIL is not set in .env; the digest is only ever sent to that address.")
        if self.connect_sender is None:
            raise GmailError("no email sender configured")
        send = self.connect_sender()  # auth problems surface here, before anything is recorded

        message = build_message(recipient, report.subject, text, html)
        email_id = self._record_pending(recipient, report, now)
        report.email_id = email_id
        try:
            sent: SentMessage = send(message)
        except GmailError as exc:
            self._record_failure(email_id, report.job_ids, str(exc))
            report.error = str(exc)
            logger.error("Daily digest not sent: %s", exc)
            return report
        self._record_success(email_id, report.job_ids, sent)
        report.sent, report.thread_id = True, sent.thread_id
        logger.info("Daily digest sent with %d job(s)", len(items))
        return report

    # ------------------------------------------------------------------ persistence
    def _record_pending(self, recipient: str, report: DigestReport, now: datetime) -> int:
        with session_scope(self.session_factory) as s:
            email = EmailMessage(kind=EmailKind.DAILY_DIGEST, status=EmailStatus.PENDING, to_address=recipient,
                                 subject=report.subject, job_ids=report.job_ids, created_at=now)
            s.add(email)
            for job in (s.get(Job, i) for i in report.job_ids):
                job.status, job.shortlisted_at = JobStatus.SHORTLISTED, now
            s.flush()
            return email.id

    def _record_failure(self, email_id: int, job_ids: list[int], error: str) -> None:
        with session_scope(self.session_factory) as s:
            email = s.get(EmailMessage, email_id)
            email.status, email.error = EmailStatus.FAILED, error[:2000]
            for job in (s.get(Job, i) for i in job_ids):
                # Not delivered: make the jobs eligible again for the next run.
                job.status, job.shortlisted_at = JobStatus.DISCOVERED, None

    def _record_success(self, email_id: int, job_ids: list[int], sent: SentMessage) -> None:
        now = self.now()
        with session_scope(self.session_factory) as s:
            email = s.get(EmailMessage, email_id)
            email.status, email.sent_at = EmailStatus.SENT, now
            email.gmail_message_id, email.gmail_thread_id = sent.message_id, sent.thread_id
            for job in (s.get(Job, i) for i in job_ids):
                job.status, job.emailed_at = JobStatus.EMAILED, now

    def _write_preview(self, now: datetime, html: str, text: str) -> list[Path]:
        root = self.settings.project_root / self.settings.app_config.email.preview_dir
        root.mkdir(parents=True, exist_ok=True)
        stamp = self.localtime(now, "%Y%m%d-%H%M%S")
        paths = [root / f"digest-{stamp}.html", root / f"digest-{stamp}.txt"]
        paths[0].write_text(html, encoding="utf-8")
        paths[1].write_text(text, encoding="utf-8")
        return paths
