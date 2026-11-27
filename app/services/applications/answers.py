"""The only values the form filler may type, each with where it came from.

  profile facts  -> data/private/profile.yaml (reconciled with your resume)
  your answers   -> data/private/answers.yaml (things only you can state)
Nothing else. There is deliberately no "default" or "best guess" source.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.models import CandidateProfile


class AnswersError(RuntimeError):
    pass


def _yaml_text(value) -> str:
    """YAML turns bare Yes/No/On/Off into booleans; give back the word the user wrote
    (otherwise "requires_sponsorship: No" would be typed into a form as "False")."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


class AnswersFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    salary_expectation: str | None = None
    notice_period: str | None = None
    earliest_start_date: str | None = None
    work_authorization_india: str | None = None
    requires_sponsorship: str | None = None
    willing_to_relocate: str | None = None
    current_company: str | None = None
    current_title: str | None = None
    how_did_you_hear: str | None = None
    portfolio_url: str | None = None
    # Your answers to any other question, matched by text in the question:
    # {"home address": "...", "previously worked for": "No"}. Blank values are ignored.
    custom_answers: dict[str, str] = {}

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_none(cls, value):
        if value is None or isinstance(value, dict):
            return value
        value = _yaml_text(value).strip()
        return value or None

    @field_validator("custom_answers", mode="before")
    @classmethod
    def _clean_custom(cls, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("custom_answers must be a mapping of question text to your answer")
        cleaned = {}
        for k, v in value.items():
            k, v = str(k).strip(), ("" if v is None else _yaml_text(v).strip())
            if len(k) < 2:
                raise ValueError(f"custom_answers key {k!r} is too short to match a question reliably")
            if v:
                cleaned[k] = v
        return cleaned


def load_answers(path: Path) -> AnswersFile:
    if not path.exists():
        return AnswersFile()  # no answers given: every such question will be asked
    try:
        return AnswersFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except yaml.YAMLError as exc:
        raise AnswersError(f"{path.name} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        lines = [f"  - {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        raise AnswersError(f"{path.name} is invalid:\n" + "\n".join(lines)) from exc


@dataclass(frozen=True)
class Answer:
    value: str
    source: str  # "profile" | "your answers" | "resume file"


class AnswerBook:
    def __init__(self, values: dict[str, Answer], custom: dict[str, str] | None = None) -> None:
        self._values = values
        self._custom = {k.lower(): Answer(v, "your answers") for k, v in (custom or {}).items()}

    def get(self, key: str) -> Answer | None:
        return self._values.get(key)

    def custom_for(self, label: str) -> Answer | None:
        """Your answer to a question by its text: whole words only (so "sex" doesn't match
        "sexual orientation"); the longest matching phrase wins."""
        text = " ".join(label.lower().split())
        hits = [k for k in self._custom
                if re.search(rf"(?<![a-z0-9]){re.escape(' '.join(k.split()))}(?![a-z0-9])", text)]
        return self._custom[max(hits, key=len)] if hits else None

    def keys(self) -> set[str]:
        return set(self._values)

    @classmethod
    def build(cls, profile: CandidateProfile, answers: AnswersFile, project_root: Path) -> AnswerBook:
        values: dict[str, Answer] = {}

        def put(key: str, value, source: str = "profile") -> None:
            if value not in (None, ""):
                values[key] = Answer(str(value), source)

        name_parts = profile.full_name.split()
        put("full_name", profile.full_name)
        if len(name_parts) >= 2:
            put("first_name", name_parts[0])
            put("last_name", " ".join(name_parts[1:]))
        put("email", profile.email)
        put("phone", profile.phone)
        if profile.location:
            put("location", profile.location)
            # "City, State, Country" or "City, Country": the city is first, the country LAST
            # (not "everything after the first comma": "Haryana, India" is not a country).
            parts = [p.strip() for p in profile.location.split(",") if p.strip()]
            put("city", parts[0] if parts else None)
            put("country", parts[-1] if len(parts) >= 2 else None)
        put("linkedin", profile.linkedin_url)
        put("github", profile.github_url)
        put("years_experience", f"{profile.total_experience_years:g}")

        if profile.education:
            edu = max(profile.education, key=lambda e: e.end_year or 0)
            put("degree", edu.degree)
            put("field_of_study", edu.field_of_study)
            put("school", edu.institution)
            put("graduation_year", edu.end_year)
        if profile.experience:
            latest = max(profile.experience, key=lambda e: e.start_date)
            put("recent_company", latest.company)
            put("recent_title", latest.title)
            if latest.end_date is None:  # only a genuinely current role answers "current ..." questions
                put("current_company", latest.company)
                put("current_title", latest.title)

        resume = Path(profile.resume_path)
        resume = resume if resume.is_absolute() else project_root / resume
        if resume.is_file():
            values["resume"] = Answer(str(resume), "resume file")

        for key, value in answers.model_dump(exclude={"custom_answers"}).items():
            if value is not None:
                put({"portfolio_url": "website"}.get(key, key), value, "your answers")
        return cls(values, answers.custom_answers)
