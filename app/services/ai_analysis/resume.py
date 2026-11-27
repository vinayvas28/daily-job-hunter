"""Resume text extraction and data minimisation.

The resume PDF is the source of truth for the candidate. Text is extracted
locally (pypdf), and contact details (name, email, phone, profile URLs) are
removed before anything is sent to the API, because a fit assessment doesn't
need them.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.logging_setup import redact

_PROFILE_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:linkedin\.com|github\.com|gitlab\.com)/[^\s|,;)]+", re.IGNORECASE
)
MIN_RESUME_CHARS = 200


class ResumeError(RuntimeError):
    pass


def extract_resume_text(path: Path) -> str:
    if not path.is_file():
        raise ResumeError(f"Resume not found at {path}. Set resume_path in your profile.")
    try:
        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, OSError, ValueError) as exc:
        raise ResumeError(f"Could not read resume PDF: {type(exc).__name__}: {exc}") from exc
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < MIN_RESUME_CHARS:
        raise ResumeError(
            "Extracted almost no text from the resume. Is it a scanned image? "
            "Export a text-based PDF from Word/Docs instead."
        )
    return text


def minimise(text: str, full_name: str | None) -> str:
    """Remove contact details and the candidate's name; keep everything else."""
    text = _PROFILE_URL_RE.sub("[profile link removed]", text)
    text = redact(text, extra_terms=[full_name] if full_name else ())
    # Tidy separator debris left on the contact line, e.g. "[REDACTED-PHONE] | [REDACTED-EMAIL] | ..."
    lines = []
    for line in text.splitlines():
        stripped = re.sub(r"\[(?:REDACTED[^\]]*|profile link removed)\]", "", line)
        if line.strip() and not re.sub(r"[\s|•,;:-]", "", stripped):
            continue  # line held nothing but removed details
        lines.append(line)
    return "\n".join(lines).strip()


def fingerprint(*parts: str) -> str:
    """Stable hash of the candidate inputs; a change means existing scores are stale."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()
