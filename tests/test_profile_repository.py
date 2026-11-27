from sqlalchemy import func, select

from app.db import session_scope
from app.models import CandidateProfile, Skill, TargetRole
from app.services.profile import get_profile, load_profile_file, upsert_profile


def _import(factory, path):
    with session_scope(factory) as s:
        upsert_profile(s, load_profile_file(path))


def test_import_creates_all_rows(session_factory, profile_dict, write_profile):
    _import(session_factory, write_profile(profile_dict))
    with session_scope(session_factory) as s:
        p = get_profile(s)
        assert p.full_name == "Test Candidate"
        assert {sk.name for sk in p.skills} == {"Python", "SQL", "Docker"}
        assert [r.title for r in p.preferences.target_roles] == [
            "Technical Support Engineer",
            "Solutions Engineer",
            "GRC Analyst",
        ]
        assert [r.priority for r in p.preferences.target_roles] == ["primary", "primary", "secondary"]
        assert [loc.name for loc in p.preferences.locations] == ["Pune", "Bengaluru"]
        assert p.experience[0].end_date is None  # current role


def test_import_is_idempotent(session_factory, profile_dict, write_profile):
    path = write_profile(profile_dict)
    _import(session_factory, path)
    _import(session_factory, path)
    with session_scope(session_factory) as s:
        assert s.scalar(select(func.count()).select_from(CandidateProfile)) == 1
        assert s.scalar(select(func.count()).select_from(Skill)) == 3
        assert s.scalar(select(func.count()).select_from(TargetRole)) == 3


def test_reimport_replaces_changed_collections(session_factory, profile_dict, write_profile):
    _import(session_factory, write_profile(profile_dict))
    profile_dict["skills"] = {"Programming": ["Python", "JavaScript"]}
    profile_dict["preferences"]["secondary_roles"] = []
    profile_dict["personal"]["location"] = "Gurugram, India"
    _import(session_factory, write_profile(profile_dict, "v2.yaml"))
    with session_scope(session_factory) as s:
        p = get_profile(s)
        assert {sk.name for sk in p.skills} == {"Python", "JavaScript"}
        assert len(p.preferences.target_roles) == 2
        assert p.location == "Gurugram, India"
        # Orphaned rows really are deleted, not just detached.
        assert s.scalar(select(func.count()).select_from(Skill)) == 2


def test_get_profile_empty_db(session_factory):
    with session_scope(session_factory) as s:
        assert get_profile(s) is None
