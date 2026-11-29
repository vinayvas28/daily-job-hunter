"""Module F: poll Gmail for emailed commands, act on them, reply, and audit.

Per message:
  skip if already processed / sent by this app
  verify sender                    -> UNAUTHORISED: logged, ignored, NO reply (no backscatter)
  strip quoted text, parse         -> nothing actionable: NO_COMMAND (no reply)
  suggestions for unclear lines    (computed before any DB transaction; model calls can be slow)
  execute + audit rows, COMMIT     (decisions are durable before any email is sent)
  reply in the same Gmail thread   -> PROCESSED | REPLY_FAILED (actions are not redone; reply retried)
A message's Gmail id is unique in inbound_messages, so it is never acted on twice.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import (
    CommandAction,
    CommandOutcome,
    EmailKind,
    EmailMessage,
    EmailStatus,
    InboundMessage,
    InboundStatus,
)
from app.services.commands.executor import HELP_LINES, ActionResult, CommandExecutor
from app.services.commands.inbox import IncomingEmail, verify_sender
from app.services.commands.parsing import Action, parse, strip_quoted
from app.services.commands.suggest import suggest
from app.services.email.compose import build_message, render
from app.services.email.gmail import GmailError, SentMessage
from app.settings import Settings
from app.models.activity import note

logger = logging.getLogger(__name__)
ReplySender = Callable  # (MimeMessage, thread_id) -> SentMessage


def known_message_ids(session_factory: sessionmaker[Session]) -> set[str]:
    """Gmail ids that need no processing: replies already handled, and emails this app sent.
    Shared with the reply watcher, so both agree on what counts as a new reply."""
    with session_scope(session_factory) as s:
        known = set(s.scalars(select(InboundMessage.gmail_message_id)))
        known |= {m for m in s.scalars(select(EmailMessage.gmail_message_id)) if m}
    return known


@dataclass
class ProcessReport:
    listed: int = 0
    skipped_known: int = 0
    processed: int = 0
    no_command: int = 0
    unauthorised: int = 0
    reply_failed: int = 0
    errors: int = 0
    replies_retried: int = 0
    applications_queued: int = 0
    messages: list[dict] = field(default_factory=list)  # per-message summary for the CLI


class ReplyProcessor:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, inbox, send: ReplySender | None,
                 suggestion_analyzer: Callable[[], object] | None = None,
                 now: Callable[[], datetime] = utcnow) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.inbox = inbox
        self.send = send
        self._analyzer_factory = suggestion_analyzer
        self._analyzer = None
        self.now = now

    # ------------------------------------------------------------------ main loop
    def run(self, dry_run: bool = False) -> ProcessReport:
        authorised = self.settings.authorised_email
        if not authorised:
            raise GmailError("AUTHORISED_EMAIL is not set in .env; commands are only accepted from that address.")
        cfg = self.settings.app_config.commands
        report = ProcessReport()
        if not dry_run:
            self._retry_failed_replies(report)

        ids = self.inbox.list_candidates(authorised, cfg.lookback_days, cfg.max_messages_per_run)
        report.listed = len(ids)
        known = known_message_ids(self.session_factory)
        # Oldest first, so instructions are applied in the order you sent them.
        for gmail_id in reversed(ids):
            if gmail_id in known:
                report.skipped_known += 1
                continue
            try:
                self._handle(self.inbox.get(gmail_id), authorised, dry_run, report)
            except GmailError:
                raise  # auth/network problems: stop the run, nothing half-done for this message
            except Exception as exc:  # noqa: BLE001 - one bad message must not stop the others
                logger.exception("Failed to process message %s", gmail_id)
                report.errors += 1
                report.messages.append({"id": gmail_id, "status": InboundStatus.ERROR, "error": str(exc)})
                if not dry_run:
                    with session_scope(self.session_factory) as s:
                        s.add(InboundMessage(gmail_message_id=gmail_id, gmail_thread_id="", from_address="",
                                             status=InboundStatus.ERROR, error=f"{type(exc).__name__}: {exc}"[:2000],
                                             processed_at=self.now()))
        return report

    def _handle(self, email: IncomingEmail, authorised: str, dry_run: bool, report: ProcessReport) -> None:
        if email.is_own_app_email:
            report.skipped_known += 1  # e.g. a digest whose id we didn't store: never treat our text as commands
            return
        summary = {"id": email.gmail_id, "subject": email.subject}
        ok, why = verify_sender(email, authorised)
        if not ok:
            report.unauthorised += 1
            summary.update(status=InboundStatus.UNAUTHORISED, why=why)
            report.messages.append(summary)
            logger.warning("Ignored unauthorised message %s: %s", email.gmail_id, why)
            if not dry_run:
                self._record(email, InboundStatus.UNAUTHORISED, why, "", [])
            return

        text = strip_quoted(email.text)
        parsed = parse(text)
        if parsed.empty:
            report.no_command += 1
            summary.update(status=InboundStatus.NO_COMMAND)
            report.messages.append(summary)
            if not dry_run:
                self._record(email, InboundStatus.NO_COMMAND, why, text, [])
            return

        suggestions = {u.raw: suggest(u, self._suggestion_analyzer(u), self.settings.app_config.commands.llm_timeout_seconds)
                       for u in parsed.unclear}

        session = self.session_factory()
        try:
            executor = CommandExecutor(session, self.settings.project_root, self.now(), email.received_at)
            results: list[ActionResult] = [r for cmd in parsed.commands for r in executor.execute(cmd)]
            results += [executor.clarify(u, suggestions[u.raw]) for u in parsed.unclear]
            accepted_apply = any(r.command == Action.APPLY and r.outcome == CommandOutcome.ACCEPTED for r in results)
            missing_profile = executor.missing_profile_info() if accepted_apply else []
            summary.update(results=[(r.command, r.job_number, r.outcome) for r in results])
            if dry_run:
                session.rollback()
                summary.update(status="DRY_RUN")
                report.messages.append(summary)
                return
            inbound = self._inbound(email, InboundStatus.PROCESSED, why, text)
            inbound.actions = [CommandAction(command=r.command, job_id=r.job_number,
                                             job_ref=f"JOB-{r.job_number:03d}" if r.job_number else "",
                                             source=r.source, raw_text=r.raw[:2000], outcome=r.outcome,
                                             detail=r.detail[:2000], created_at=self.now()) for r in results]
            session.add(inbound)
            session.commit()  # decisions are durable before we try to email
            inbound_id = inbound.id
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        for r in results:  # only after the commit: a second connection can't write while this one holds the lock
            note(f"Emailed command: {r.raw} → {r.outcome.replace('_', ' ').lower()}", kind="command")

        report.applications_queued += sum(1 for r in results if r.command == Action.APPLY
                                          and r.outcome == CommandOutcome.ACCEPTED)
        html, plain = render("command_reply", self.settings.app_config.app.timezone, results=results,
                             any_apply_accepted=accepted_apply, missing_profile=missing_profile, help_lines=HELP_LINES)
        delivered = self._reply(inbound_id, email, html, plain)
        report.processed += 1
        report.reply_failed += 0 if delivered else 1
        summary.update(status=InboundStatus.PROCESSED if delivered else InboundStatus.REPLY_FAILED)
        report.messages.append(summary)

    # ------------------------------------------------------------------ helpers
    def _suggestion_analyzer(self, unclear):
        if not self.settings.app_config.commands.llm_suggestions or self._analyzer_factory is None:
            return None
        if unclear.likely_action:  # a deterministic suggestion exists; no model needed
            return None
        if self._analyzer is None:
            try:
                self._analyzer = self._analyzer_factory()
            except Exception as exc:  # noqa: BLE001 - suggestions are optional
                logger.warning("No language model for suggestions: %s", exc)
                self._analyzer_factory = None
                return None
        return self._analyzer

    def _inbound(self, email: IncomingEmail, status: str, why: str, text: str) -> InboundMessage:
        return InboundMessage(gmail_message_id=email.gmail_id, gmail_thread_id=email.thread_id,
                              from_address=email.from_address, subject=email.subject[:500],
                              received_at=email.received_at, status=status, verification=why[:200],
                              command_text=text[:4000], processed_at=self.now())

    def _record(self, email: IncomingEmail, status: str, why: str, text: str, actions: list) -> None:
        with session_scope(self.session_factory) as s:
            s.add(self._inbound(email, status, why, text))

    def _reply(self, inbound_id: int, email: IncomingEmail, html: str | None, plain: str) -> bool:
        subject = email.subject if email.subject.lower().startswith("re:") else f"Re: {email.subject}"
        to = self.settings.authorised_email
        message = build_message(to, subject[:300], plain, html, in_reply_to=email.message_id_header or None,
                                references=email.references or None)
        try:
            sent: SentMessage = self.send(message, email.thread_id)
        except GmailError as exc:
            with session_scope(self.session_factory) as s:
                row = EmailMessage(kind=EmailKind.COMMAND_REPLY, status=EmailStatus.FAILED, to_address=to,
                                   subject=subject[:300], error=str(exc)[:2000], created_at=self.now())
                s.add(row)
                s.flush()
                inbound = s.get(InboundMessage, inbound_id)
                inbound.status, inbound.error, inbound.reply_email_id = InboundStatus.REPLY_FAILED, str(exc)[:2000], row.id
            logger.error("Reply to %s failed: %s", email.gmail_id, exc)
            return False
        with session_scope(self.session_factory) as s:
            row = EmailMessage(kind=EmailKind.COMMAND_REPLY, status=EmailStatus.SENT, to_address=to,
                               subject=subject[:300], gmail_message_id=sent.message_id,
                               gmail_thread_id=sent.thread_id, created_at=self.now(), sent_at=self.now())
            s.add(row)
            s.flush()
            s.get(InboundMessage, inbound_id).reply_email_id = row.id
        return True

    def _retry_failed_replies(self, report: ProcessReport) -> None:
        """Resend replies that failed earlier, from the stored audit rows (actions are NOT redone)."""
        with session_scope(self.session_factory) as s:
            pending = s.scalars(select(InboundMessage).where(InboundMessage.status == InboundStatus.REPLY_FAILED)).all()
            work = [(m.id, m.gmail_message_id, m.gmail_thread_id, m.subject,
                     [ActionResult(a.command, a.job_id, a.source, a.raw_text, a.outcome, a.detail) for a in m.actions])
                    for m in pending]
        for inbound_id, gmail_id, thread_id, subject, results in work:
            html, plain = render("command_reply", self.settings.app_config.app.timezone, results=results,
                                 any_apply_accepted=False, missing_profile=[], help_lines=HELP_LINES)
            email = IncomingEmail(gmail_id, thread_id, self.settings.authorised_email or "", subject, "", "", None,
                                  (), "", False)
            if self._reply(inbound_id, email, html, plain):
                with session_scope(self.session_factory) as s:
                    row = s.get(InboundMessage, inbound_id)
                    row.status, row.error = InboundStatus.PROCESSED, None
                report.replies_retried += 1
