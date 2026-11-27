"""Validation schema for the candidate profile YAML file.

Pydantic gives typed errors that name the exact field that failed, e.g.
``preferences.max_experience_years: must be >= min_experience_years``,
which is much easier to act on than a KeyError deep in the code.
``extra="forbid"`` rejects typos such as ``skils:`` instead of ignoring them.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, field_validator, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PersonalInfo(_Strict):
    full_name: str = Field(min_length=1, max_length=200)
    headline: str | None = Field(default=None, max_length=300)
    location: str | None = Field(default=None, max_length=200)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, pattern=r"^\+?[\d\s()-]{7,20}$")
    linkedin_url: HttpUrl | None = None
    github_url: HttpUrl | None = None
    summary: str | None = Field(default=None, max_length=4000)


class EducationEntry(_Strict):
    degree: str = Field(min_length=1)
    field_of_study: str | None = None
    institution: str | None = None
    start_year: int | None = Field(default=None, ge=1950, le=2100)
    end_year: int | None = Field(default=None, ge=1950, le=2100)

    @model_validator(mode="after")
    def _years_in_order(self) -> EducationEntry:
        if self.start_year and self.end_year and self.end_year < self.start_year:
            raise ValueError("end_year must not be before start_year")
        return self


class ExperienceEntry(_Strict):
    company: str = Field(min_length=1)
    title: str = Field(min_length=1)
    location: str | None = None
    start_date: date
    end_date: date | None = None  # omit for a current role
    highlights: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _dates_in_order(self) -> ExperienceEntry:
        if self.end_date and self.end_date < self.start_date:
            raise ValueError(f"{self.title}: end_date is before start_date")
        return self


class ProjectEntry(_Strict):
    name: str = Field(min_length=1)
    description: str | None = None
    technologies: list[str] = Field(default_factory=list)


class Preferences(_Strict):
    primary_roles: list[str] = Field(min_length=1)
    secondary_roles: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    remote_allowed: bool = True
    remote_eligibility_country: str = "India"
    min_experience_years: float = Field(default=0, ge=0, le=40)
    max_experience_years: float = Field(default=2, ge=0, le=40)
    hard_max_experience_years: float = Field(default=3, ge=0, le=40)
    seniority_levels: list[Literal["intern", "entry", "associate", "junior", "mid"]] = Field(
        default_factory=lambda: ["entry", "associate", "junior"]
    )
    excluded_title_keywords: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Preferences:
        if self.max_experience_years < self.min_experience_years:
            raise ValueError("max_experience_years must be >= min_experience_years")
        if self.hard_max_experience_years < self.max_experience_years:
            raise ValueError("hard_max_experience_years must be >= max_experience_years")
        overlap = {r.lower() for r in self.primary_roles} & {r.lower() for r in self.secondary_roles}
        if overlap:
            raise ValueError(f"roles listed as both primary and secondary: {sorted(overlap)}")
        return self


class CandidateProfileFile(_Strict):
    """Top-level structure of profile.yaml."""

    schema_version: Literal[1] = 1
    personal: PersonalInfo
    resume_path: str = Field(min_length=1)
    total_experience_years: float = Field(ge=0, le=60)
    skills: dict[str, list[str]] = Field(min_length=1, description="category -> skill names")
    education: list[EducationEntry] = Field(default_factory=list)
    experience: list[ExperienceEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    preferences: Preferences

    @field_validator("skills")
    @classmethod
    def _no_duplicate_skills(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        seen: dict[str, str] = {}
        for category, names in value.items():
            for name in names:
                key = name.strip().lower()
                if key in seen:
                    raise ValueError(f"skill {name!r} appears in both {seen[key]!r} and {category!r}")
                seen[key] = category
        return value
