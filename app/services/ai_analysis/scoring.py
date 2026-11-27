"""Compare requirements with candidate facts and compute the score, in Python.

Statuses:
  MATCHED        the candidate evidences the requirement
  PARTIAL        related evidence only (same skill group, small experience gap,
                 degree in a different field, non-preferred Indian city, ...)
  MISSING        the posting states it and the candidate has no evidence of it
  NOT_SPECIFIED  the posting doesn't state it. Never counted against the candidate:
                 the component is left out and the other weights are rescaled.

The language model has no input here: it never sees, changes or overrides
these results or the score.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.services.ai_analysis.facts import CandidateFacts
from app.services.ai_analysis.requirements import Importance, JobRequirements, Requirement
from app.services.ai_analysis.skills import SkillMatcher
from app.settings import SCORE_COMPONENTS, ScoringSection

# Bump when extraction/matching/scoring logic changes: older analyses become stale.
SCORING_VERSION = "hybrid-2026-11-27.2"


class Status:
    MATCHED = "MATCHED"
    PARTIAL = "PARTIAL"
    MISSING = "MISSING"
    NOT_SPECIFIED = "NOT_SPECIFIED"


@dataclass
class EvidenceItem:
    component: str           # one of SCORE_COMPONENTS
    category: str            # skill | experience | education | location | role
    requirement: str
    importance: str          # required | preferred | mentioned | n/a
    status: str
    job_evidence: str        # verbatim from the posting (or job metadata)
    job_source: str
    candidate_evidence: str  # verbatim from the resume / profile value ("" if none)
    candidate_source: str
    confidence: float        # extraction confidence for the job-side requirement
    notes: str = ""


@dataclass
class JobFacts:
    """The job fields the evaluator needs (snapshot, no DB session required)."""

    title: str
    description: str
    location: str
    location_category: str
    preferred_location_rank: int | None
    matched_role: str
    role_priority: str


# ---------------------------------------------------------------- evaluation
def _evaluate_skill(req: Requirement, facts: CandidateFacts, matcher: SkillMatcher) -> EvidenceItem:
    component = "preferred_skills" if req.importance == Importance.PREFERRED else "required_skills"
    item = EvidenceItem(component, "skill", req.name, req.importance, Status.MISSING, req.evidence, req.source,
                        "", "", req.confidence)
    fact = facts.skills.get(req.name)
    if fact:
        item.status, item.candidate_evidence, item.candidate_source = Status.MATCHED, fact.evidence, fact.source
        return item
    related = [s for s in facts.groups.get(matcher.group_of(req.name), []) if s != req.name]
    if related:
        rel = facts.skills[related[0]]
        item.status, item.candidate_evidence, item.candidate_source = Status.PARTIAL, rel.evidence, rel.source
        item.notes = f"related skill in the same area ({matcher.group_of(req.name)}): {', '.join(sorted(related))}"
    else:
        item.notes = "no evidence in resume or profile"
    return item


def _evaluate_experience(req: Requirement | None, facts: CandidateFacts, cfg: ScoringSection) -> EvidenceItem:
    have = f"{facts.total_years:g} years total professional experience"
    if req is None:
        return EvidenceItem("experience", "experience", "Years of experience", "n/a", Status.NOT_SPECIFIED,
                            "No years-of-experience requirement found in the posting", "job posting",
                            have, "profile.yaml", 1.0, "not stated, so not scored")
    need = req.details["min_years"]
    if facts.total_years >= need:
        status, notes = Status.MATCHED, f"has {facts.total_years:g} ≥ {need:g} years"
    elif need - facts.total_years <= cfg.experience_partial_gap_years:
        status, notes = Status.PARTIAL, f"{need - facts.total_years:.1f} years short of {need:g}"
    else:
        status, notes = Status.MISSING, f"{need - facts.total_years:.1f} years short of {need:g}"
    return EvidenceItem("experience", "experience", req.name, req.importance, status, req.evidence, req.source,
                        have, "profile.yaml", req.confidence, notes)


def _evaluate_education(req: Requirement | None, facts: CandidateFacts, cfg: ScoringSection) -> EvidenceItem:
    have = f"{facts.degree or 'No degree listed'}" + (f" in {facts.degree_field}" if facts.degree_field else "")
    if req is None:
        return EvidenceItem("education", "education", "Degree", "n/a", Status.NOT_SPECIFIED,
                            "No degree requirement found in the posting", "job posting",
                            have, "profile.yaml", 1.0, "not stated, so not scored")
    d = req.details
    related = {f.lower() for f in cfg.related_degree_fields}
    status, notes = Status.MATCHED, "degree level and field meet the requirement"
    if facts.degree_level < d["level"]:
        status, notes = Status.MISSING, "required degree level is higher than yours"
    elif d["only_specific"] and facts.degree_family not in d["specific_degrees"]:
        status, notes = Status.MISSING, f"posting lists only {', '.join(d['specific_degrees'])} degrees"
    elif d["fields"] and not (set(d["fields"]) & related):
        status, notes = Status.PARTIAL, f"degree level met; requested field(s): {', '.join(d['fields'])}"
    if status == Status.MISSING and d["equivalent_ok"]:
        status, notes = Status.PARTIAL, notes + "; posting accepts equivalent experience"
    return EvidenceItem("education", "education", req.name, req.importance, status, req.evidence, req.source,
                        have, "profile.yaml", req.confidence, notes)


def _evaluate_location(job: JobFacts, facts: CandidateFacts) -> EvidenceItem:
    cat, rank = job.location_category, job.preferred_location_rank
    pref = (f"preferred location #{rank + 1}: {facts.preferred_locations[rank]}"
            if rank is not None and rank < len(facts.preferred_locations) else "")
    if cat == "india":
        status, notes = (Status.MATCHED, pref) if rank is not None else (
            Status.PARTIAL, "in India but not one of your preferred locations")
    elif cat in {"remote_india", "remote_global"}:
        status, notes = ((Status.MATCHED, "remote, open to India") if facts.remote_allowed
                         else (Status.MISSING, "remote, but you prefer onsite"))
    elif cat == "remote_unspecified":
        status, notes = Status.PARTIAL, "remote; eligibility for India not stated"
    else:
        status, notes = Status.MISSING, "outside India"
    candidate = ", ".join(facts.preferred_locations) + (" (remote OK)" if facts.remote_allowed else "")
    return EvidenceItem("location", "location", "Work location", "n/a", status, job.location or "Not stated",
                        f"job location ({cat})", candidate, "profile.yaml preferences", 0.9, notes)


def _evaluate_role(job: JobFacts, facts: CandidateFacts) -> EvidenceItem:
    status = Status.MATCHED if job.role_priority == "primary" else Status.PARTIAL
    return EvidenceItem("role_alignment", "role", "Target role", "n/a", status, job.title, "job title",
                        f"{job.matched_role} ({job.role_priority} target role)", "profile.yaml preferences", 0.9,
                        f"title matches your {job.role_priority} target role")


def evaluate(requirements: JobRequirements, job: JobFacts, facts: CandidateFacts, matcher: SkillMatcher,
             cfg: ScoringSection) -> list[EvidenceItem]:
    items = [_evaluate_skill(r, facts, matcher) for r in requirements.skills]
    items.append(_evaluate_experience(requirements.experience, facts, cfg))
    items.append(_evaluate_education(requirements.education, facts, cfg))
    items.append(_evaluate_location(job, facts))
    items.append(_evaluate_role(job, facts))
    return items


# ---------------------------------------------------------------- scoring
@dataclass
class ComponentScore:
    weight: float
    included: bool
    credit: float = 0.0          # 0..1
    points: float = 0.0          # contribution to the 0..100 total
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class ScoreBreakdown:
    overall: int
    coverage: float              # share of total weight that could be evaluated
    components: dict[str, ComponentScore]

    def to_json(self) -> dict:
        return {"overall": self.overall, "coverage": round(self.coverage, 3),
                "components": {k: asdict(v) for k, v in self.components.items()}}


def compute_score(items: list[EvidenceItem], cfg: ScoringSection) -> ScoreBreakdown:
    credit_for = cfg.status_credit
    components: dict[str, ComponentScore] = {}
    for name in SCORE_COMPONENTS:
        scored = [i for i in items if i.component == name and i.status != Status.NOT_SPECIFIED]
        comp = ComponentScore(weight=cfg.weights[name], included=bool(scored) and cfg.weights[name] > 0)
        comp.counts = {s: sum(1 for i in items if i.component == name and i.status == s)
                       for s in (Status.MATCHED, Status.PARTIAL, Status.MISSING, Status.NOT_SPECIFIED)}
        if scored:
            w = [cfg.mentioned_skill_weight if i.importance == Importance.MENTIONED else 1.0 for i in scored]
            total_w = sum(w)
            comp.credit = (sum(wi * credit_for[i.status] for wi, i in zip(w, scored)) / total_w) if total_w else 0.0
            if not total_w:
                comp.included = False
        components[name] = comp

    included_weight = sum(c.weight for c in components.values() if c.included)
    all_weight = sum(c.weight for c in components.values())
    for comp in components.values():
        if comp.included and included_weight:
            comp.points = 100 * comp.weight * comp.credit / included_weight
    overall = round(sum(c.points for c in components.values())) if included_weight else 0
    return ScoreBreakdown(overall=overall, coverage=included_weight / all_weight if all_weight else 0.0,
                          components=components)


# ---------------------------------------------------------------- explanations (Python-generated)
LABELS = {
    "required_skills": "Required skills", "preferred_skills": "Preferred skills", "experience": "Experience",
    "education": "Education", "location": "Location", "role_alignment": "Role alignment",
}


def explain(items: list[EvidenceItem], breakdown: ScoreBreakdown) -> str:
    parts = [f"Score {breakdown.overall}/100, based on {breakdown.coverage:.0%} of the scoring criteria "
             "(criteria the posting doesn't state are not scored)."]
    for name, comp in breakdown.components.items():
        c = comp.counts
        if name in ("required_skills", "preferred_skills"):
            total = c["MATCHED"] + c["PARTIAL"] + c["MISSING"]
            if total:
                parts.append(f"{LABELS[name]}: {c['MATCHED']} matched, {c['PARTIAL']} partial, "
                             f"{c['MISSING']} missing of {total}.")
        else:
            item = next(i for i in items if i.component == name)
            detail = f" ({item.notes})" if item.notes else ""
            parts.append(f"{LABELS[name]}: {item.status.replace('_', ' ').lower()}{detail}.")
    return " ".join(parts)


def strengths_and_concerns(items: list[EvidenceItem]) -> tuple[list[str], list[str], list[str]]:
    """(strengths, missing skills, concerns), all derived from verified evidence."""
    strengths = [f"{i.requirement} ({i.importance})" for i in items
                 if i.category == "skill" and i.status == Status.MATCHED and i.importance != Importance.MENTIONED]
    missing = [i.requirement for i in items if i.category == "skill" and i.status == Status.MISSING
               and i.importance != Importance.MENTIONED]
    concerns = [f"{i.requirement}: {i.notes}" for i in items
                if i.category in {"experience", "education", "location"} and i.status in {Status.MISSING, Status.PARTIAL}]
    concerns += [f"Missing required skill: {i.requirement}" for i in items
                 if i.category == "skill" and i.status == Status.MISSING and i.importance == Importance.REQUIRED]
    return strengths, missing, concerns
