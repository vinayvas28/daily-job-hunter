"""Update job preferences from the dashboard, keeping profile.yaml the single source of truth.

Only the ``preferences:`` block of the file is rewritten; every other line (personal details,
skills, experience, your comments) stays byte-for-byte as you wrote it. The whole profile is
validated BEFORE writing, a backup is kept (profile.yaml.bak), and the file is checked again
after writing (the backup is restored if anything is off). Then it's imported, exactly like
``import-profile``.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

import yaml
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.services.profile.loader import ProfileError, load_profile_file
from app.services.profile.repository import upsert_profile
from app.services.profile.schema import CandidateProfileFile, Preferences

_BLOCK_START = re.compile(r"^preferences:[ \t]*(#.*)?$", re.M)
_TOP_LEVEL = re.compile(r"^[A-Za-z_]", re.M)


def _errors(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'] if p != 'preferences') or 'preferences'}: {e['msg']}"
                     for e in exc.errors())


def replace_preferences_block(text: str, prefs: Preferences, when: datetime) -> str:
    start = _BLOCK_START.search(text)
    if start is None:
        raise ProfileError("profile.yaml has no top-level 'preferences:' section to update.")
    nxt = _TOP_LEVEL.search(text, start.end() + 1)
    end = nxt.start() if nxt else len(text)
    body = yaml.safe_dump(prefs.model_dump(mode="json"), sort_keys=False, allow_unicode=True, default_flow_style=False)
    block = (f"preferences:  # edited on the dashboard {when:%d %b %Y %H:%M}\n"
             + "".join(f"  {line}\n" for line in body.splitlines()))
    return text[: start.start()] + block + ("\n" if nxt else "") + text[end:]


def save_preferences(session: Session, path: Path, form: dict, now: datetime) -> Preferences:
    """Validate, write (with backup) and import. Raises ProfileError with a readable message."""
    try:
        prefs = Preferences.model_validate(form)
    except ValidationError as exc:
        raise ProfileError(_errors(exc)) from exc
    original = path.read_text(encoding="utf-8")
    new_text = replace_preferences_block(original, prefs, now)
    try:  # the WHOLE file must still be a valid profile
        CandidateProfileFile.model_validate(yaml.safe_load(new_text))
    except ValidationError as exc:
        raise ProfileError(_errors(exc)) from exc
    backup = path.with_name(path.name + ".bak")
    shutil.copy2(path, backup)
    path.write_text(new_text, encoding="utf-8")
    try:
        data = load_profile_file(path)
        if data.preferences != prefs:
            raise ProfileError("the saved file didn't read back as entered")
    except ProfileError:
        shutil.copy2(backup, path)  # put your file back exactly as it was
        raise
    upsert_profile(session, data)
    return prefs
