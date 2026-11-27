"""Persist a validated profile to the database and read it back.

Import is *idempotent*: running it twice with the same YAML leaves the same
rows. Child collections (skills, roles, ...) are replaced wholesale, which is
the simplest correct strategy for data that is edited as a whole document.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    CandidateProfile,
    Education,
    JobPreference,
    PreferredLocation,
    Project,
    Skill,
    TargetRole,
    WorkExperience,
)
from app.services.profile.schema import CandidateProfileFile


def get_profile(session: Session) -> CandidateProfile | None:
    """Return the (single) candidate profile with all children loaded."""
    stmt = (
        select(CandidateProfile)
        .options(
            selectinload(CandidateProfile.skills),
            selectinload(CandidateProfile.education),
            selectinload(CandidateProfile.experience),
            selectinload(CandidateProfile.projects),
            selectinload(CandidateProfile.preferences).selectinload(JobPreference.target_roles),
            selectinload(CandidateProfile.preferences).selectinload(JobPreference.locations),
        )
        .order_by(CandidateProfile.id)
        .limit(1)
    )
    return session.scalars(stmt).first()


def upsert_profile(session: Session, data: CandidateProfileFile) -> CandidateProfile:
    profile = get_profile(session)
    if profile is None:
        profile = CandidateProfile()
        session.add(profile)

    p = data.personal
    profile.full_name = p.full_name
    profile.headline = p.headline
    profile.location = p.location
    profile.email = str(p.email) if p.email else None
    profile.phone = p.phone
    profile.linkedin_url = str(p.linkedin_url) if p.linkedin_url else None
    profile.github_url = str(p.github_url) if p.github_url else None
    profile.summary = p.summary
    profile.total_experience_years = data.total_experience_years
    profile.resume_path = data.resume_path

    # Clear and flush first so unique constraints (e.g. skill name) don't
    # collide between old and new rows inside the same transaction.
    profile.skills.clear()
    profile.education.clear()
    profile.experience.clear()
    profile.projects.clear()
    if profile.preferences is not None:
        profile.preferences.target_roles.clear()
        profile.preferences.locations.clear()
    session.flush()

    profile.skills.extend(
        Skill(name=name.strip(), category=category)
        for category, names in data.skills.items()
        for name in names
    )
    profile.education.extend(Education(**e.model_dump()) for e in data.education)
    profile.experience.extend(WorkExperience(**e.model_dump()) for e in data.experience)
    profile.projects.extend(Project(**pr.model_dump()) for pr in data.projects)

    prefs = data.preferences
    pref = profile.preferences or JobPreference()
    pref.min_experience_years = prefs.min_experience_years
    pref.max_experience_years = prefs.max_experience_years
    pref.hard_max_experience_years = prefs.hard_max_experience_years
    pref.remote_allowed = prefs.remote_allowed
    pref.remote_eligibility_country = prefs.remote_eligibility_country
    pref.seniority_levels = list(prefs.seniority_levels)
    pref.excluded_title_keywords = list(prefs.excluded_title_keywords)
    roles = [(t, "primary") for t in prefs.primary_roles] + [(t, "secondary") for t in prefs.secondary_roles]
    pref.target_roles.extend(
        TargetRole(title=title, priority=priority, rank=i) for i, (title, priority) in enumerate(roles)
    )
    pref.locations.extend(PreferredLocation(name=name, rank=i) for i, name in enumerate(prefs.locations))
    profile.preferences = pref

    session.flush()
    return profile
