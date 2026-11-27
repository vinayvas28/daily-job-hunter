"""Read the security code an application site emailed you, for the submission in progress.

Used only with your permission (applications.fill_email_security_codes; granted 2026-11-27).
Visual CAPTCHAs and logins are NOT covered: those still stop and hand the application to you.

An email is used only if ALL of these hold:
  - it arrived after the submit click (small allowance for clock differences),
  - it is from a known applicant-tracking system or the company's own domain,
  - Gmail authenticated the sender (DKIM or DMARC pass),
  - it names the company, and
  - a code (6-10 letters/digits, with at least one digit) follows the words "security/verification code".
The newest such email wins. Example (Greenhouse, real format):
    "Copy and paste this code into the security code field on your application:\n# 51840627"
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from app.services.commands.inbox import IncomingEmail
from app.services.tracking.monitor import _AUTH_PASS, ATS_DOMAINS, _slug

logger = logging.getLogger(__name__)
_PHRASE = re.compile(r"(security|verification) code", re.I)
_TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{6,10})(?![A-Za-z0-9])")
CLOCK_SKEW = timedelta(seconds=30)


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def extract_code(email: IncomingEmail, company: str, sent_after: datetime, authorised: str) -> tuple[str | None, str]:
    """(code, why). The code is None unless every rule above holds."""
    if email.is_own_app_email or "SENT" in email.labels or email.from_address == (authorised or "").lower():
        return None, "sent by you or by this app"
    if email.received_at is None or email.received_at < _utc(sent_after) - CLOCK_SKEW:
        return None, "older than this submission"
    domain = email.from_address.rsplit("@", 1)[-1]
    if not (any(domain == d or domain.endswith("." + d) for d in ATS_DOMAINS) or _slug(company) in _slug(domain)):
        return None, f"sender domain {domain} is not a job-application system or the company"
    if not _AUTH_PASS.search(email.auth_results):
        return None, "Gmail could not authenticate the sender"
    text = f"{email.subject}\n{email.text}"
    if _slug(company) not in _slug(text):
        return None, "doesn't name the company"
    for phrase in _PHRASE.finditer(text):
        for token in _TOKEN.finditer(text, phrase.end(), phrase.end() + 200):
            if any(ch.isdigit() for ch in token.group(1)):
                return token.group(1), f'from "{email.subject}"'
    return None, "no code found after the words 'security code'"


class SecurityCodeReader:
    """Callable for ApplicationBrowser.submit(code_provider=...): polls your inbox for the code."""

    def __init__(self, inbox, authorised: str, company: str, wait_seconds: int = 180, poll_seconds: float = 5,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        self.inbox, self.authorised, self.company = inbox, authorised, company
        self.wait, self.poll, self.sleep, self.clock = wait_seconds, poll_seconds, sleep, clock

    def __call__(self, sent_after: datetime) -> str | None:
        deadline = self.clock() + self.wait
        since = int((_utc(sent_after) - CLOCK_SKEW).timestamp())
        query = f'("security code" OR "verification code") after:{since} -from:me'
        seen: set[str] = set()
        while True:
            for gid in self.inbox.search(query, limit=10):  # Gmail lists newest first
                if gid in seen:
                    continue
                seen.add(gid)
                code, why = extract_code(self.inbox.get(gid), self.company, sent_after, self.authorised)
                if code:
                    logger.info("Security code for %s found %s", self.company, why)
                    return code
                logger.info("Ignored an email while waiting for the %s code: %s", self.company, why)
            if self.clock() >= deadline:
                logger.warning("No %s security code email within %s s", self.company, self.wait)
                return None
            self.sleep(self.poll)
