"""Outbox: application notification emails that failed to send are kept and retried.

Only for one-off notifications (review, result). NOT for the daily digest (its jobs stay
eligible and go out in the next digest anyway) or command replies (they have their own
retry), so nothing is ever sent twice.

Files live in data/private/outbox (gitignored: they contain personal data):
  <name>.eml            waiting to be retried
  <name>.attempts       how many retries have failed
  failed/<name>.eml     gave up after outbox_max_attempts (shown by monitor-applications)
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage as MimeMessage
from pathlib import Path
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import EmailMessage, EmailStatus
from app.services.email.gmail import GmailError

logger = logging.getLogger(__name__)
_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


class Outbox:
    def __init__(self, directory: Path, max_attempts: int = 5) -> None:
        self.dir = directory
        self.max_attempts = max_attempts

    def save(self, message: MimeMessage, label: str) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        name = f"{utcnow():%Y%m%dT%H%M%S%f}-{_SAFE.sub('-', label)[:40]}"
        (self.dir / f"{name}.eml").write_bytes(message.as_bytes(policy=policy.SMTP))
        return name

    def pending(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.eml")) if self.dir.exists() else []

    def given_up(self) -> list[str]:
        d = self.dir / "failed"
        return sorted(p.stem for p in d.glob("*.eml")) if d.exists() else []

    def load(self, name: str) -> MimeMessage:
        return message_from_bytes((self.dir / f"{name}.eml").read_bytes(), _class=MimeMessage, policy=policy.default)

    def attempts(self, name: str) -> int:
        f = self.dir / f"{name}.attempts"
        return int(f.read_text()) if f.exists() else 0

    def failed_once_more(self, name: str) -> bool:
        """Count a failed retry; returns True when it has now given up."""
        n = self.attempts(name) + 1
        if n >= self.max_attempts:
            (self.dir / "failed").mkdir(exist_ok=True)
            (self.dir / f"{name}.eml").replace(self.dir / "failed" / f"{name}.eml")
            (self.dir / f"{name}.attempts").unlink(missing_ok=True)
            return True
        (self.dir / f"{name}.attempts").write_text(str(n))
        return False

    def done(self, name: str) -> None:
        (self.dir / f"{name}.eml").unlink(missing_ok=True)
        (self.dir / f"{name}.attempts").unlink(missing_ok=True)


def outbox_sender(send: Callable, outbox: Outbox, label: str) -> Callable:
    """Wrap a send function: if Gmail fails, keep the message and say so in the error."""
    def wrapped(message: MimeMessage):
        try:
            return send(message)
        except GmailError as exc:
            name = outbox.save(message, label)
            logger.warning("Email kept in the outbox for retry: %s", name)
            raise type(exc)(f"{exc} (queued for retry: {name})") from exc
    return wrapped


@dataclass
class OutboxReport:
    sent: int = 0
    still_failing: int = 0
    given_up: list[str] | None = None


def retry_outbox(outbox: Outbox, send: Callable, session_factory: sessionmaker[Session],
                 now: Callable[[], datetime] = utcnow) -> OutboxReport:
    """Resend kept emails; on success mark the matching FAILED EmailMessage row as SENT."""
    report = OutboxReport(given_up=[])
    for name in outbox.pending():
        try:
            sent = send(outbox.load(name))
        except GmailError as exc:
            logger.warning("Outbox retry failed for %s: %s", name, exc)
            if outbox.failed_once_more(name):
                report.given_up.append(name)
            else:
                report.still_failing += 1
            continue
        outbox.done(name)
        report.sent += 1
        with session_scope(session_factory) as s:
            row = s.scalars(select(EmailMessage).where(EmailMessage.status == EmailStatus.FAILED,
                                                       EmailMessage.error.contains(name))).first()
            if row:
                row.status, row.sent_at, row.error = EmailStatus.SENT, now(), f"sent on retry (outbox {name})"
                row.gmail_message_id, row.gmail_thread_id = sent.message_id, sent.thread_id
    return report
