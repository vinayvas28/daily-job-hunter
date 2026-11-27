"""Decide whether a posting is worth storing, and record why.

Pure function of (posting, criteria, now): no I/O, so every rule is unit-tested.
Rules run cheapest-first; the first failing rule is the recorded reason.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.models import CandidateProfile
from app.services.job_discovery.experience import ExperienceRequirement, extract_experience
from app.services.job_discovery.location import LocationAssessment, assess_location
from app.services.job_discovery.matching import RoleMatch, TargetRoleSpec, TitleMatcher
from app.services.job_discovery.posting import JobPosting
from app.settings import DiscoverySection


class SkipReason:
    TITLE = "title_not_target_role"
    SENIORITY = "too_senior"
    LOCATION = "location_ineligible"
    STALE = "posting_too_old"
    EXPERIENCE = "experience_above_limit"


@dataclass
class Criteria:
    matcher: TitleMatcher
    preferred_locations: list[str]
    remote_allowed: bool
    hard_max_experience_years: float
    max_posting_age_days: int


@dataclass
class Evaluation:
    keep: bool
    reason: str | None = None
    detail: str | None = None
    role: RoleMatch | None = None
    location: LocationAssessment | None = None
    experience: ExperienceRequirement = field(default_factory=ExperienceRequirement)


def criteria_from_profile(profile: CandidateProfile, cfg: DiscoverySection) -> Criteria:
    pref = profile.preferences
    if pref is None or not pref.target_roles:
        raise ValueError("Profile has no job preferences / target roles. Re-run import-profile.")
    roles = [TargetRoleSpec(r.title, r.priority, r.rank) for r in pref.target_roles]
    return Criteria(
        matcher=TitleMatcher(
            roles,
            aliases=cfg.role_aliases,
            excluded_keywords=list(pref.excluded_title_keywords),
            max_title_level=cfg.max_title_level,
        ),
        preferred_locations=[loc.name for loc in pref.locations],
        remote_allowed=pref.remote_allowed,
        hard_max_experience_years=pref.hard_max_experience_years,
        max_posting_age_days=cfg.max_posting_age_days,
    )


def evaluate(posting: JobPosting, criteria: Criteria, now: datetime) -> Evaluation:
    role = criteria.matcher.match(posting.title)
    if role is None:
        return Evaluation(False, SkipReason.TITLE)

    seniority = criteria.matcher.seniority_reason(posting.title)
    if seniority:
        return Evaluation(False, SkipReason.SENIORITY, seniority, role=role)

    location = assess_location(
        posting.locations, posting.is_remote, criteria.preferred_locations, criteria.remote_allowed
    )
    if not location.eligible:
        return Evaluation(False, SkipReason.LOCATION, location.category, role=role, location=location)

    if posting.posted_at and posting.posted_at < now - timedelta(days=criteria.max_posting_age_days):
        return Evaluation(False, SkipReason.STALE, posting.posted_at.date().isoformat(), role=role, location=location)

    experience = extract_experience(posting.title, posting.description)
    if experience.min_years is not None and experience.min_years > criteria.hard_max_experience_years:
        return Evaluation(
            False, SkipReason.EXPERIENCE, experience.text, role=role, location=location, experience=experience
        )

    return Evaluation(True, role=role, location=location, experience=experience)
