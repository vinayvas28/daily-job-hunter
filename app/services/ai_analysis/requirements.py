"""Extract requirements from a job posting, deterministically, with evidence.

Rule: a requirement exists only if its text is literally in the posting. Every
Requirement carries the posting line it came from (``evidence``), where that
line was (``source``) and how sure the extractor is (``confidence``).

Postings are split into sections by their headings ("What you'll bring",
"Nice to have", "Responsibilities", "About us", ...):
  REQUIRED         -> skills are required                      (confidence 0.9)
  PREFERRED        -> skills are preferred                     (confidence 0.9)
  RESPONSIBILITIES -> skills are "mentioned" (reduced weight)  (confidence 0.7)
  GENERAL          -> text before any heading: "mentioned"     (confidence 0.5)
  IGNORED          -> company blurb, benefits, legal: skipped entirely
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.ai_analysis.skills import SkillMatcher
from app.services.job_discovery.experience import extract_experience


class Section:
    REQUIRED = "requirements"
    PREFERRED = "preferred qualifications"
    RESPONSIBILITIES = "responsibilities"
    GENERAL = "untitled text"
    IGNORED = "ignored"


class Importance:
    REQUIRED = "required"
    PREFERRED = "preferred"
    MENTIONED = "mentioned"  # appears in duties/untitled text, not as an explicit requirement


IMPORTANCE_RANK = {Importance.REQUIRED: 3, Importance.PREFERRED: 2, Importance.MENTIONED: 1}

# Checked in this order: "You will also likely have (not required)" is PREFERRED, not REQUIRED.
_HEADING_RULES: list[tuple[str, re.Pattern[str]]] = [
    (Section.PREFERRED, re.compile(
        r"nice to have|nice-to-have|preferred|desired|desirable|bonus|stand out|not required|"
        r"good to have|great to have|plus if|added advantage|ideally", re.I)),
    (Section.IGNORED, re.compile(
        r"^about (?!the role|the job|the position|the team|you\b)|^who we are|benefit|what we offer|"
        r"can offer|offer you|perks|equal opportunit|\beeo\b|privacy|inclusion|diversity|accommodation|"
        r"compensation|salary|pay transparency|^join us|^location|^travel|supports full-time|build your career|"
        r"experience at|^the \w+ experience|hiring and how we work|see yourself at|recruitment fraud|"
        r"a note on ai|use of artificial intelligence|^#li|life at|why join|our values|our culture|"
        r"what you.ll get|thinks big|additional information|take care of|^perks", re.I)),
    (Section.REQUIRED, re.compile(
        r"qualification|requirement|required|must have|must-have|what you.ll bring|what you bring|"
        r"who you are|about you|looking for|look for|skills|you.ll need|you will need|you need|minimum|"
        r"success profile|love to hear from you|job specification|^education|^experience|"
        r"what you have|ideal candidate|competenc|eligibility", re.I)),
    (Section.RESPONSIBILITIES, re.compile(
        r"what you.ll do|what you will do|responsibilit|role expectations|work you.ll do|in this role|"
        r"you will be doing|achieve|job purpose|about the role|about the job|^the role|^role$|day to day|"
        r"day-to-day|duties|job summary|overview of this role|key result|what is the role", re.I)),
]
_BULLET_RE = re.compile(r"^(?:[-•*–]|\d+[.)])\s+")
_INLINE_PREFERRED = re.compile(r"\b(preferred|nice to have|a plus|is a bonus|bonus points|ideally|desirable)\b", re.I)
_SECTION_CONFIDENCE = {
    Section.REQUIRED: 0.9, Section.PREFERRED: 0.9, Section.RESPONSIBILITIES: 0.7, Section.GENERAL: 0.5,
}


@dataclass(frozen=True)
class Line:
    text: str
    section: str
    heading: str = ""  # text of the heading this line sits under


@dataclass
class Requirement:
    category: str            # skill | experience | education
    name: str                # e.g. "SQL", "2+ years experience", "Bachelor's degree"
    importance: str
    evidence: str            # verbatim text from the posting
    source: str              # e.g. "job posting: requirements section"
    confidence: float
    details: dict = field(default_factory=dict)


def _clean_heading(line: str) -> str:
    return line.strip().strip("#*•-– ").rstrip(":").replace("’", "'").strip()


def classify_heading(line: str) -> str | None:
    """Return the Section a heading line starts, or None if it isn't a known heading."""
    raw = line.strip()
    if not raw or raw.startswith(("-", "•", "*")) and not raw.startswith("*Required") or len(raw) > 90:
        return None
    text = _clean_heading(raw)
    if not text or len(text.split()) > 10 or text.endswith("."):
        return None
    for section, pattern in _HEADING_RULES:
        if pattern.search(text):
            return section
    return None


def split_sections(description: str) -> list[Line]:
    """Assign every non-empty line to the section of the most recent known heading."""
    current, current_heading = Section.GENERAL, ""
    lines: list[Line] = []
    for raw in description.splitlines():
        if not raw.strip():
            continue
        # Inline heading first: "Requirements: Python, SQL" must keep "Python, SQL".
        head, colon, rest = raw.partition(":")
        if colon and rest.strip():
            inline = classify_heading(head)
            if inline is not None:
                current, current_heading = inline, _clean_heading(head)
                lines.append(Line(_BULLET_RE.sub("", rest.strip()), current, current_heading))
                continue
        heading = classify_heading(raw)
        if heading is not None:
            current, current_heading = heading, _clean_heading(raw)
            continue
        # Drop the bullet marker only; the rest stays verbatim (still a substring of the posting).
        lines.append(Line(_BULLET_RE.sub("", raw.strip()), current, current_heading))
    return lines


def _importance(line: Line) -> tuple[str, float]:
    if line.section == Section.REQUIRED:
        importance = Importance.REQUIRED
    elif line.section == Section.PREFERRED:
        importance = Importance.PREFERRED
    else:
        importance = Importance.MENTIONED
    confidence = _SECTION_CONFIDENCE[line.section]
    if importance != Importance.PREFERRED and _INLINE_PREFERRED.search(line.text):
        importance, confidence = Importance.PREFERRED, 0.8
    return importance, confidence


def _snippet(text: str, start: int = 0, end: int | None = None, width: int = 240) -> str:
    """Verbatim excerpt of ``text`` around [start, end), cut at word boundaries
    (always a substring of text)."""
    if len(text) <= width:
        return text
    left = max(0, min(start - width // 3, len(text) - width))
    right = left + width
    if left > 0:
        space = text.find(" ", left)
        if 0 <= space < start:
            left = space + 1
    if right < len(text):
        space = text.rfind(" ", left, right)
        if space > (end if end is not None else start):
            right = space
    return text[left:right]


def extract_skill_requirements(title: str, lines: list[Line], matcher: SkillMatcher) -> list[Requirement]:
    best: dict[str, Requirement] = {}

    def offer(req: Requirement) -> None:
        old = best.get(req.name)
        key = (IMPORTANCE_RANK[req.importance], req.confidence)
        if old is None or key > (IMPORTANCE_RANK[old.importance], old.confidence):
            best[req.name] = req

    for hit in matcher.find(title):
        offer(Requirement("skill", hit.skill, Importance.REQUIRED, title, "job title", 0.9,
                          {"alias": hit.alias, "group": hit.group}))
    for line in lines:
        if line.section == Section.IGNORED:
            continue
        importance, confidence = _importance(line)
        for hit in matcher.find(line.text):
            offer(Requirement(
                "skill", hit.skill, importance, _snippet(line.text, hit.start, hit.end),
                f"job posting: {line.section} section", confidence, {"alias": hit.alias, "group": hit.group},
            ))
    return sorted(best.values(), key=lambda r: (-IMPORTANCE_RANK[r.importance], r.name))


_REQ_YEARS_RE = re.compile(
    r"(?<![\d.,])(\d{1,2})\s*(?:\+\s*)?(?:(?:-|–|—|to)\s*(\d{1,2})\s*\+?\s*)?(?:years?|yrs?)\b(?!\s+(?:old|ago))",
    re.I,
)


def _years_in_requirement_line(text: str):
    from app.services.job_discovery.experience import ExperienceRequirement

    m = _REQ_YEARS_RE.search(text)
    if not m:
        return None
    lo, hi = float(m.group(1)), float(m.group(2)) if m.group(2) else None
    if lo > 25 or (hi is not None and (hi < lo or hi > 25)):
        return None
    return ExperienceRequirement(min_years=lo, max_years=hi, text=text[max(0, m.start() - 40):m.end() + 40])


def extract_experience_requirement(title: str, lines: list[Line]) -> Requirement | None:
    """Smallest stated years requirement (lenient, matching discovery), with its own line as evidence."""
    found: list[Requirement] = []
    title_req = extract_experience(title, "")
    if title_req.min_years is not None:
        found.append(Requirement("experience", "", Importance.REQUIRED, title, "job title", 0.9,
                                 {"min_years": title_req.min_years, "max_years": title_req.max_years}))
    for line in lines:
        if line.section == Section.IGNORED:
            continue
        # The heading gives context: "Experience:" on one line, "2-4 years" on the next.
        req = extract_experience("", f"{line.heading}\n{line.text}")
        if req.min_years is None and line.section in (Section.REQUIRED, Section.PREFERRED):
            # Inside a requirements list, "3-5 years in a support capacity" is a years
            # requirement even without the word "experience" (seen on the real Notion posting).
            req = _years_in_requirement_line(line.text) or req
        elif req.min_years is not None:
            # Within one line the FIRST figure is the main requirement: in "3+ years overall,
            # with at least 1+ year in banking" the requirement is 3, not 1 (real Zeta posting).
            req = _years_in_requirement_line(line.text) or req
        if req.min_years is None or f"{req.min_years:g}" not in line.text and str(int(req.min_years)) not in line.text:
            continue  # the number must be on this line, not only in the heading
        importance, confidence = _importance(line)
        if importance == Importance.MENTIONED:
            importance = Importance.REQUIRED  # a stated years figure is a requirement wherever it appears
        found.append(Requirement("experience", "", importance, _snippet(line.text),
                                 f"job posting: {line.section} section", confidence,
                                 {"min_years": req.min_years, "max_years": req.max_years}))
    if not found:
        return None
    best = min(found, key=lambda r: r.details["min_years"])
    lo, hi = best.details["min_years"], best.details["max_years"]
    best.name = f"{lo:g}–{hi:g} years experience" if hi else f"{lo:g}+ years experience"
    return best


# Abbreviations that are also English words ("be", "ba", "bs") must be upper-case to count.
_DEGREE_LEVELS: list[tuple[int, re.Pattern[str], re.Pattern[str] | None]] = [
    (3, re.compile(r"\bph\.?\s?d\b|doctorate", re.I), None),
    (2, re.compile(r"master'?s\b|\bm\.?\s?tech\b|\bm\.?\s?sc\b|\bmba\b|\bmca\b|post-?graduate", re.I), None),
    (1, re.compile(r"bachelor'?s?\b|\bb\.?\s?tech\b|\bb\.\s?sc\b|\bbsc\b|\bbca\b|\bbba\b|\bb\.?\s?com\b|"
                   r"undergraduate degree", re.I),
     re.compile(r"\bB\.\s?E\b\.?|\bBE\b|\bB\.?A\b\.?|\bB\.?S\b\.?")),
]
# Generic words only imply a bachelor-level requirement when no named degree is present
# (otherwise "Master's degree" would look like a bachelor's alternative via the word "degree").
_GENERIC_LEVEL = re.compile(r"\bgraduates?\b(?! program)|\bdegree\b|\bdiploma\b", re.I)
_NOT_EDUCATION = re.compile(r"(high|some|certain|large|great|varying|significant) degree|degree of", re.I)
_SPECIFIC_DEGREES: dict[str, tuple[re.Pattern[str], re.Pattern[str] | None]] = {
    "engineering": (re.compile(r"\bb\.?\s?tech\b|\bm\.?\s?tech\b", re.I), re.compile(r"\bB\.\s?E\b\.?|\bBE\b")),
    "science": (re.compile(r"\bb\.\s?sc\b|\bbsc\b|\bm\.?\s?sc\b", re.I), None),
    "computer applications": (re.compile(r"\bbca\b|\bmca\b", re.I), None),
    "business": (re.compile(r"\bbba\b|\bmba\b", re.I), None),
    "commerce": (re.compile(r"\bb\.?\s?com\b", re.I), None),
}
# "graduates" is not generic here: "Only BCA/BBA graduates" restricts to those degrees.
_GENERIC_DEGREE = re.compile(r"bachelor|master|\bdegree\b", re.I)
_FIELD_RE = re.compile(
    r"computer science|computer engineering|information technology|information systems|computer applications|"
    r"data science|artificial intelligence|analytics|engineering|\bstem\b|technical|related|"
    r"mathematics|statistics|business|finance|accounting|commerce|economics|law|marketing|management|science",
    re.I,
)
_IT_FIELD = re.compile(r"\bIT\b")  # case-sensitive: the pronoun "it" is not a field of study
_EQUIVALENT_OK = re.compile(r"or equivalent|equivalent (practical |work )?experience|or relevant experience", re.I)


def _matches(ci: re.Pattern[str], cs: re.Pattern[str] | None, text: str) -> bool:
    return bool(ci.search(text) or (cs and cs.search(text)))


_STRONG_DEGREE = re.compile(r"bachelor|master'?s|\bdegree (?:in|from)\b|\bb\.?\s?tech\b|\bph\.?\s?d\b", re.I)


def _education_candidates(lines: list[Line]):
    """Requirement sections first; elsewhere only explicit degree wording counts
    (a "Galaxy Graduate Program" blurb in the duties is not an education requirement)."""
    yield from (l for l in lines if l.section in (Section.REQUIRED, Section.PREFERRED))
    yield from (l for l in lines if l.section in (Section.GENERAL, Section.RESPONSIBILITIES)
                and _STRONG_DEGREE.search(l.text))


def extract_education_requirement(lines: list[Line]) -> Requirement | None:
    for line in _education_candidates(lines):
        if _NOT_EDUCATION.search(line.text):
            continue
        levels = [lvl for lvl, ci, cs in _DEGREE_LEVELS if _matches(ci, cs, line.text)]
        if not levels and _GENERIC_LEVEL.search(line.text):
            levels = [1]
        if not levels:
            continue
        # Degrees listed together are alternatives: "BE/B.Tech/B.Sc/M.Sc/MCA" needs only the lowest level.
        level = min(levels)
        importance, confidence = _importance(line)
        if importance == Importance.MENTIONED:
            importance = Importance.REQUIRED
        specific = sorted(k for k, (ci, cs) in _SPECIFIC_DEGREES.items() if _matches(ci, cs, line.text))
        fields = {m.group(0).lower() for m in _FIELD_RE.finditer(line.text)}
        if _IT_FIELD.search(line.text):
            fields.add("it")
        fields = sorted(fields)
        name = {1: "Bachelor's degree", 2: "Master's degree", 3: "PhD"}[level]
        return Requirement(
            "education", name, importance, _snippet(line.text), f"job posting: {line.section} section", confidence,
            {"level": level, "fields": fields, "specific_degrees": specific,
             "only_specific": bool(specific) and not _GENERIC_DEGREE.search(line.text),
             "equivalent_ok": bool(_EQUIVALENT_OK.search(line.text))},
        )
    return None


@dataclass
class JobRequirements:
    skills: list[Requirement]
    experience: Requirement | None
    education: Requirement | None
    lines: list[Line]


def extract_requirements(title: str, description: str, matcher: SkillMatcher) -> JobRequirements:
    lines = split_sections(description or "")
    return JobRequirements(
        skills=extract_skill_requirements(title, lines, matcher),
        experience=extract_experience_requirement(title, lines),
        education=extract_education_requirement(lines),
        lines=lines,
    )
