"""Extract years-of-experience requirements from job text.

Lenient by design: when a description states several requirements (e.g.
"5+ years in sales, 2+ years with SQL"), the *smallest* minimum is used, so a
job is only excluded when every stated requirement is above the limit. A job
with no detectable requirement is kept (min_years=None).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_NUM = r"(?<![\d.,])(\d{1,2}(?:\.\d)?)"  # not the tail of a longer number ("100 years")
_YEARS = r"\s*\+?\s*(?:years?|yrs?)\b"
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_RANGE_RE = re.compile(rf"{_NUM}\s*\+?\s*(?:-|–|—|to)\s*{_NUM}{_YEARS}", re.I)
_PLUS_RE = re.compile(rf"{_NUM}\s*\+\s*(?:years?|yrs?)\b", re.I)
_MIN_RE = re.compile(rf"(?:minimum|min\.?|at least|more than|over)\s*(?:of\s*)?{_NUM}{_YEARS}", re.I)
_PLAIN_RE = re.compile(rf"{_NUM}{_YEARS}", re.I)
_EXPERIENCE_WORD = re.compile(r"experience|exp\b|background|track record", re.I)
_FRESHER_RE = re.compile(r"\bfreshers?\b|\bno (?:prior )?experience (?:is )?required\b", re.I)
MAX_PLAUSIBLE_YEARS = 25


@dataclass(frozen=True)
class ExperienceRequirement:
    min_years: float | None = None
    max_years: float | None = None
    text: str | None = None


_WORD_ALT = "|".join(_NUMBER_WORDS)
_WORD_WITH_DIGIT_RE = re.compile(rf"\b(?:{_WORD_ALT})\s*\((\d{{1,2}})\)", re.I)   # "two (2)"
_WORD_RE = re.compile(rf"\b({_WORD_ALT})\b", re.I)


def _words_to_digits(text: str) -> str:
    """"two (2) years" -> "2 years"; "three to five years" -> "3 to 5 years"."""
    text = _WORD_WITH_DIGIT_RE.sub(r"\1", text)
    return _WORD_RE.sub(lambda m: str(_NUMBER_WORDS[m.group(1).lower()]), text)


def _near_experience(text: str, start: int, end: int) -> bool:
    # "Experience: 3+ years" (word before) or "3 years of relevant experience" (after).
    window = text[max(0, start - 40) : end + 60]
    return bool(_EXPERIENCE_WORD.search(window))


def extract_experience(title: str, description: str) -> ExperienceRequirement:
    candidates: list[tuple[float, float | None, str]] = []

    def scan(text: str, require_context: bool) -> None:
        text = _words_to_digits(text)
        taken: list[tuple[int, int]] = []

        def overlaps(s: int, e: int) -> bool:
            return any(s < te and e > ts for ts, te in taken)

        for regex, kind in ((_RANGE_RE, "range"), (_MIN_RE, "min"), (_PLUS_RE, "plus"), (_PLAIN_RE, "plain")):
            for m in regex.finditer(text):
                if overlaps(m.start(), m.end()):
                    continue
                if require_context and not _near_experience(text, m.start(), m.end()):
                    continue
                lo = float(m.group(1))
                hi = float(m.group(2)) if kind == "range" else None
                if lo > MAX_PLAUSIBLE_YEARS or (hi is not None and (hi < lo or hi > MAX_PLAUSIBLE_YEARS)):
                    continue
                taken.append((m.start(), m.end()))
                snippet = text[max(0, m.start() - 40) : m.end() + 40].replace("\n", " ").strip()
                candidates.append((lo, hi, snippet))

    scan(title, require_context=False)   # e.g. "Senior CSM (4 to 8 years)"
    scan(description, require_context=True)

    if not candidates:
        if _FRESHER_RE.search(f"{title}\n{description}"):
            return ExperienceRequirement(min_years=0, max_years=None, text="freshers welcome")
        return ExperienceRequirement()
    lo, hi, snippet = min(candidates, key=lambda c: c[0])
    return ExperienceRequirement(min_years=lo, max_years=hi, text=snippet[:300])
