"""Logging configuration with personal-data redaction.

Every log record passes through ``RedactingFilter`` before it is written, so
an accidental ``logger.info(f"... {email}")`` does not leak an email address
or phone number into log files.
"""
from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Phone candidates: digits with optional spaces/dashes/parentheses. A candidate
# is only redacted if it holds 10-15 digits (E.164 range), so dates such as
# 2026-11-27 (8 digits) and short IDs survive.
PHONE_CANDIDATE_RE = re.compile(r"(?<![\w+])\+?\(?\d[\d\s()-]{6,}\d(?!\w)")
# Common secret shapes: API keys and bearer tokens.
SECRET_RE = re.compile(r"(sk-ant-[A-Za-z0-9_-]+|Bearer\s+[A-Za-z0-9._-]+)")

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


ISO_DATE_PREFIX_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _redact_phone(match: re.Match[str]) -> str:
    candidate = match.group()
    if ISO_DATE_PREFIX_RE.match(candidate):  # "2026-11-27 09:00" is a timestamp
        return candidate
    digits = sum(ch.isdigit() for ch in candidate)
    return "[REDACTED-PHONE]" if 10 <= digits <= 15 else candidate


def redact(text: str, extra_terms: Iterable[str] = ()) -> str:
    text = SECRET_RE.sub("[REDACTED-SECRET]", text)
    text = EMAIL_RE.sub("[REDACTED-EMAIL]", text)
    text = PHONE_CANDIDATE_RE.sub(_redact_phone, text)
    for term in extra_terms:
        if term:
            text = re.sub(re.escape(term), "[REDACTED]", text, flags=re.IGNORECASE)
    return text


class RedactingFilter(logging.Filter):
    """Rewrites each record's message with sensitive values removed."""

    def __init__(self, extra_terms: Iterable[str] = ()) -> None:
        super().__init__()
        self.extra_terms = tuple(t for t in extra_terms if t)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact(message, self.extra_terms)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text, self.extra_terms)
        return True


def configure_logging(
    log_dir: Path, level: str = "INFO", extra_terms: Iterable[str] = ()
) -> None:
    """Configure root logging: console + rotating file, both redacted.

    Safe to call more than once (handlers are replaced, not duplicated).
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        if getattr(handler, "_job_hunter", False):
            root.removeHandler(handler)
            handler.close()

    redactor = RedactingFilter(extra_terms)
    formatter = logging.Formatter(LOG_FORMAT)

    file_handler = RotatingFileHandler(
        log_dir / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    console_handler = logging.StreamHandler()
    for handler in (file_handler, console_handler):
        handler.setFormatter(formatter)
        handler.addFilter(redactor)
        handler._job_hunter = True  # type: ignore[attr-defined]
        root.addHandler(handler)
