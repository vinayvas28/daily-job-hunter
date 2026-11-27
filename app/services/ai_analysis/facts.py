"""Verified facts about the candidate, each with its evidence and source.

Skills come from the resume text (source of truth) through the same taxonomy
used on postings; profile.yaml skills are a secondary source. Years, degree,
locations and target roles come from the imported profile.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.models import CandidateProfile
from app.services.ai_analysis.skills import SkillMatcher


@dataclass(frozen=True)
class Fact:
    evidence: str   # verbatim line from the resume, or the profile value
    source: str     # "resume" | "profile.yaml skills" | ...


@dataclass
class CandidateFacts:
    skills: dict[str, Fact] = field(default_factory=dict)      # skill name -> where it's evidenced
    groups: dict[str, list[str]] = field(default_factory=dict)  # group -> skills held in it
    total_years: float = 0.0
    degree: str | None = None
    degree_field: str | None = None
    degree_level: int = 0                                        # 0 none, 1 bachelor, 2 master, 3 PhD
    degree_family: str | None = None                             # engineering / science / ...
    preferred_locations: list[str] = field(default_factory=list)
    remote_allowed: bool = True
    target_roles: dict[str, str] = field(default_factory=dict)   # title -> primary/secondary

    def summary(self) -> dict:
        """Stable, JSON-able form (part of the analysis fingerprint)."""
        return {
            "skills": sorted(self.skills), "total_years": self.total_years, "degree": self.degree,
            "degree_field": self.degree_field, "degree_level": self.degree_level,
            "preferred_locations": self.preferred_locations, "remote_allowed": self.remote_allowed,
            "target_roles": dict(sorted(self.target_roles.items())),
        }


def _degree_level_and_family(degree: str) -> tuple[int, str | None]:
    d = degree.lower().replace(" ", "")
    if re.search(r"ph\.?d|doctor", d):
        return 3, None
    if re.search(r"m\.?tech|m\.?e\b|master|m\.?sc|mba|mca", d):
        family = "engineering" if re.search(r"m\.?tech", d) else None
        return 2, family
    if re.search(r"b\.?tech|b\.?e\b|^be$", d):
        return 1, "engineering"
    if re.search(r"b\.?sc", d):
        return 1, "science"
    if "bca" in d:
        return 1, "computer applications"
    if "bba" in d:
        return 1, "business"
    if re.search(r"b\.?com", d):
        return 1, "commerce"
    if re.search(r"bachelor|b\.?a\b|b\.?s\b", d):
        return 1, None
    return 0, None


_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z &/,-]{0,40}):\s+\S")


def _category_label_end(line: str) -> int:
    """End offset of a skills-category label like "Cloud & DevOps:" (0 if none).

    Resumes group skills under labels; the label names a category, not a skill
    the candidate claims. Only short labels (<= 4 words) at the line start count.
    """
    m = _LABEL_RE.match(line)
    if m and len(m.group(1).split()) <= 4:
        return m.end(1)
    return 0


def build_candidate_facts(profile: CandidateProfile, resume_text: str, matcher: SkillMatcher) -> CandidateFacts:
    facts = CandidateFacts(total_years=profile.total_experience_years)

    for line in resume_text.splitlines():
        line = line.strip()
        label_end = _category_label_end(line)
        for hit in matcher.find(line):
            if hit.end <= label_end:
                continue  # "Cloud & DevOps: Azure, Docker" -> the label is not a claimed skill
            facts.skills.setdefault(hit.skill, Fact(line[:240], "resume"))
    for skill in profile.skills:
        for hit in matcher.find(skill.name):
            facts.skills.setdefault(hit.skill, Fact(skill.name, "profile.yaml skills"))
    for name in facts.skills:
        facts.groups.setdefault(matcher.group_of(name), []).append(name)

    if profile.education:
        best = max(profile.education, key=lambda e: _degree_level_and_family(e.degree)[0])
        facts.degree, facts.degree_field = best.degree, best.field_of_study
        facts.degree_level, facts.degree_family = _degree_level_and_family(best.degree)

    pref = profile.preferences
    if pref:
        facts.preferred_locations = [loc.name for loc in pref.locations]
        facts.remote_allowed = pref.remote_allowed
        facts.target_roles = {r.title: r.priority for r in pref.target_roles}
    return facts
