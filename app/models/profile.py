"""Candidate profile tables.

The database is the runtime source of truth. ``profile.yaml`` is the import
format that seeds and updates it (see app.services.profile.repository).
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, utcnow

_CHILD = {"cascade": "all, delete-orphan", "passive_deletes": True}


class CandidateProfile(Base):
    __tablename__ = "candidate_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    headline: Mapped[str | None] = mapped_column(String(300))
    location: Mapped[str | None] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(40))
    linkedin_url: Mapped[str | None] = mapped_column(String(500))
    github_url: Mapped[str | None] = mapped_column(String(500))
    summary: Mapped[str | None] = mapped_column(Text)
    total_experience_years: Mapped[float] = mapped_column(Float, default=0.0)
    resume_path: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    skills: Mapped[list[Skill]] = relationship(back_populates="profile", order_by="Skill.id", **_CHILD)
    education: Mapped[list[Education]] = relationship(back_populates="profile", order_by="Education.id", **_CHILD)
    experience: Mapped[list[WorkExperience]] = relationship(
        back_populates="profile", order_by="WorkExperience.start_date.desc()", **_CHILD
    )
    projects: Mapped[list[Project]] = relationship(back_populates="profile", order_by="Project.id", **_CHILD)
    preferences: Mapped[JobPreference | None] = relationship(back_populates="profile", uselist=False, **_CHILD)


class Skill(Base):
    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("profile_id", "name", name="uq_skill_profile_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(100))

    profile: Mapped[CandidateProfile] = relationship(back_populates="skills")


class Education(Base):
    __tablename__ = "education"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), index=True)
    degree: Mapped[str] = mapped_column(String(200))
    field_of_study: Mapped[str | None] = mapped_column(String(200))
    institution: Mapped[str | None] = mapped_column(String(300))
    start_year: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)

    profile: Mapped[CandidateProfile] = relationship(back_populates="education")


class WorkExperience(Base):
    __tablename__ = "work_experience"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), index=True)
    company: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))
    location: Mapped[str | None] = mapped_column(String(200))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)  # NULL = current role
    highlights: Mapped[list[str]] = mapped_column(JSON, default=list)

    profile: Mapped[CandidateProfile] = relationship(back_populates="experience")


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("candidate_profiles.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    technologies: Mapped[list[str]] = mapped_column(JSON, default=list)

    profile: Mapped[CandidateProfile] = relationship(back_populates="projects")


class JobPreference(Base):
    __tablename__ = "job_preferences"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="CASCADE"), unique=True
    )
    min_experience_years: Mapped[float] = mapped_column(Float, default=0)
    max_experience_years: Mapped[float] = mapped_column(Float, default=2)
    # Jobs asking up to this many years are still considered (not auto-excluded).
    hard_max_experience_years: Mapped[float] = mapped_column(Float, default=3)
    remote_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    remote_eligibility_country: Mapped[str] = mapped_column(String(100), default="India")
    seniority_levels: Mapped[list[str]] = mapped_column(JSON, default=list)
    excluded_title_keywords: Mapped[list[str]] = mapped_column(JSON, default=list)

    profile: Mapped[CandidateProfile] = relationship(back_populates="preferences")
    # Ranks are assigned primary-first, so ordering by rank lists primary roles first.
    target_roles: Mapped[list[TargetRole]] = relationship(
        back_populates="preference", order_by="TargetRole.rank", **_CHILD
    )
    locations: Mapped[list[PreferredLocation]] = relationship(
        back_populates="preference", order_by="PreferredLocation.rank", **_CHILD
    )


class TargetRole(Base):
    __tablename__ = "target_roles"
    __table_args__ = (UniqueConstraint("preference_id", "title", name="uq_role_pref_title"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    preference_id: Mapped[int] = mapped_column(ForeignKey("job_preferences.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    priority: Mapped[str] = mapped_column(String(20))  # "primary" | "secondary"
    rank: Mapped[int] = mapped_column(Integer)

    preference: Mapped[JobPreference] = relationship(back_populates="target_roles")


class PreferredLocation(Base):
    __tablename__ = "preferred_locations"
    __table_args__ = (UniqueConstraint("preference_id", "name", name="uq_location_pref_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    preference_id: Mapped[int] = mapped_column(ForeignKey("job_preferences.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    rank: Mapped[int] = mapped_column(Integer)

    preference: Mapped[JobPreference] = relationship(back_populates="locations")
