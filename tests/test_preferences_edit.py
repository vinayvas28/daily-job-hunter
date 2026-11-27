"""Editing job preferences from the dashboard rewrites ONLY the preferences block."""
from datetime import datetime, timezone

import pytest
import yaml

from app.db import session_scope
from app.services.profile import ProfileError, get_profile
from app.services.profile.preferences import save_preferences

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def profile_file(tmp_path, profile_dict):
    prefs = profile_dict.pop("preferences")
    text = ("# my profile - keep this comment\n" + yaml.safe_dump(profile_dict, sort_keys=False)
            + "preferences:\n  # old comment in the block\n"
            + "".join(f"  {line}\n" for line in yaml.safe_dump(prefs, sort_keys=False).splitlines()))
    path = tmp_path / "profile.yaml"
    path.write_text(text, encoding="utf-8")
    return path


FORM = {"primary_roles": ["Technical Support Engineer", "Solutions Engineer"], "secondary_roles": ["GRC Analyst"],
        "locations": ["Gurugram", "Remote India"], "remote_allowed": True, "remote_eligibility_country": "India",
        "min_experience_years": 0, "max_experience_years": 2, "hard_max_experience_years": 3,
        "seniority_levels": ["entry", "junior"], "excluded_title_keywords": ["Senior", "Lead"]}


def test_only_the_preferences_block_changes_and_db_is_updated(session_factory, profile_file):
    before = profile_file.read_text(encoding="utf-8")
    head = before[: before.index("preferences:")]
    with session_scope(session_factory) as s:
        save_preferences(s, profile_file, FORM, NOW)
    after = profile_file.read_text(encoding="utf-8")
    assert after.startswith(head)                                   # everything above: byte-for-byte
    assert "edited on the dashboard 28 Nov 2026" in after and "old comment in the block" not in after
    assert (profile_file.parent / "profile.yaml.bak").read_text(encoding="utf-8") == before
    with session_scope(session_factory) as s:
        p = get_profile(s).preferences
        assert [r.title for r in p.target_roles if r.priority == "primary"] == FORM["primary_roles"]
        assert [loc.name for loc in p.locations] == ["Gurugram", "Remote India"]


@pytest.mark.parametrize("change, message", [
    ({"primary_roles": []}, "primary_roles"),
    ({"max_experience_years": 5, "hard_max_experience_years": 3}, "hard_max_experience_years must be"),
    ({"secondary_roles": ["Solutions Engineer"]}, "both primary and secondary"),
    ({"seniority_levels": ["director"]}, "seniority_levels"),
])
def test_invalid_input_changes_nothing(session_factory, profile_file, change, message):
    before = profile_file.read_text(encoding="utf-8")
    with session_scope(session_factory) as s, pytest.raises(ProfileError, match=message):
        save_preferences(s, profile_file, {**FORM, **change}, NOW)
    assert profile_file.read_text(encoding="utf-8") == before
    assert not (profile_file.parent / "profile.yaml.bak").exists()
