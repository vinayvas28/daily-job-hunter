"""Skills taxonomy: find known skills in any text, with the exact evidence.

Used identically on job postings and on the resume, so both sides of every
comparison come from the same rules. Matching is whole-word: an alias only
matches when not surrounded by letters or digits, so "Git" doesn't match
"GitLab" and "SAP" doesn't match "SAPIENT".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class SkillsConfigError(RuntimeError):
    pass


class SkillEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1)
    group: str = Field(min_length=1)
    aliases: list[str] = Field(min_length=1)
    case_sensitive: bool = False


class SkillsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: list[SkillEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_names(self) -> SkillsFile:
        names = [s.name.lower() for s in self.skills]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate skill names: {dupes}")
        return self


@dataclass(frozen=True)
class SkillHit:
    skill: str
    group: str
    alias: str          # the alias that matched
    start: int          # character offsets in the searched text
    end: int


class SkillMatcher:
    def __init__(self, entries: list[SkillEntry]) -> None:
        self.entries = {e.name: e for e in entries}
        self._patterns: list[tuple[SkillEntry, re.Pattern[str]]] = []
        for entry in entries:
            aliases = sorted(entry.aliases, key=len, reverse=True)  # longest alias wins
            alternation = "|".join(re.escape(a) for a in aliases)
            flags = 0 if entry.case_sensitive else re.IGNORECASE
            self._patterns.append(
                (entry, re.compile(rf"(?<![A-Za-z0-9])(?:{alternation})(?![A-Za-z0-9])", flags))
            )

    def group_of(self, skill: str) -> str:
        return self.entries[skill].group

    def find(self, text: str) -> list[SkillHit]:
        """Every occurrence of every skill, in text order."""
        hits = []
        for entry, pattern in self._patterns:
            for m in pattern.finditer(text):
                hits.append(SkillHit(entry.name, entry.group, m.group(0), m.start(), m.end()))
        return sorted(hits, key=lambda h: (h.start, h.skill))


def load_skill_matcher(path: Path) -> tuple[SkillMatcher, str]:
    """Returns the matcher and the raw file text (part of the analysis fingerprint)."""
    if not path.exists():
        raise SkillsConfigError(f"Skills file not found: {path}")
    raw = path.read_text(encoding="utf-8")
    try:
        data = SkillsFile.model_validate(yaml.safe_load(raw) or {})
    except yaml.YAMLError as exc:
        raise SkillsConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        lines = [f"  - {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        raise SkillsConfigError(f"{path.name} is invalid:\n" + "\n".join(lines)) from exc
    return SkillMatcher(data.skills), raw
