"""Read and validate the profile YAML file."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.services.profile.schema import CandidateProfileFile


class ProfileError(RuntimeError):
    """Profile file missing, unreadable or invalid."""


@dataclass
class ProfileCheck:
    """Non-fatal findings about a valid profile (shown to the user)."""

    warnings: list[str] = field(default_factory=list)


def load_profile_file(path: Path) -> CandidateProfileFile:
    if not path.exists():
        raise ProfileError(
            f"Profile file not found at {path}.\n"
            "Copy config/profile.example.yaml to that location and edit it."
        )
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f"Cannot read profile file: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ProfileError(f"Profile file is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProfileError("Profile file must contain a YAML mapping at the top level.")
    try:
        return CandidateProfileFile.model_validate(raw)
    except ValidationError as exc:
        lines = [
            f"  - {'.'.join(str(p) for p in err['loc']) or '(root)'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise ProfileError("Profile file is invalid:\n" + "\n".join(lines)) from exc


def resolve_resume_path(profile: CandidateProfileFile, project_root: Path) -> Path:
    path = Path(profile.resume_path)
    return path if path.is_absolute() else project_root / path


def check_profile(profile: CandidateProfileFile, project_root: Path) -> ProfileCheck:
    """Checks that don't block an import but must be shown to the user."""
    check = ProfileCheck()
    resume = resolve_resume_path(profile, project_root)
    private_dir = (project_root / "data" / "private").resolve()

    if not resume.exists():
        check.warnings.append(
            f"Resume not found at {resume}. Place your resume PDF there; "
            "it will be used as the source of truth and uploaded to applications."
        )
    elif resume.suffix.lower() != ".pdf":
        check.warnings.append(f"Resume should be a PDF, got {resume.suffix!r}.")
    try:
        resume.resolve().relative_to(private_dir)
    except ValueError:
        check.warnings.append(
            "Resume is outside data/private/. Keep it there so .gitignore protects it."
        )
    if not profile.personal.email:
        check.warnings.append("No email set; application forms will need it (Phase 6).")
    if not profile.personal.phone:
        check.warnings.append("No phone set; many application forms require one (Phase 6).")
    return check
