"""Shared fixtures.

DEVELOPMENT TEST DATA ONLY: every profile here is fictional and every database
is a temporary file. None of it is evidence that a real integration works.
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from werkzeug.security import generate_password_hash

from app import create_app
from app.db import Base, make_engine, make_session_factory
from app.settings import PROJECT_ROOT, load_settings

TEST_PASSWORD = "correct-horse-battery-staple"

FICTIONAL_PROFILE: dict = {
    "schema_version": 1,
    "personal": {
        "full_name": "Test Candidate",
        "location": "Pune, India",
        "email": "test.candidate@example.com",
        "phone": "+91 90000 00000",
    },
    "resume_path": "data/private/does-not-exist.pdf",
    "total_experience_years": 1.5,
    "skills": {"Programming": ["Python", "SQL"], "Tools": ["Docker"]},
    "education": [{"degree": "B.Tech", "field_of_study": "CS", "end_year": 2024}],
    "experience": [
        {
            "company": "Example Corp",
            "title": "Support Engineer",
            "start_date": "2024-07-01",
            "highlights": ["Resolved incidents."],
        }
    ],
    "projects": [{"name": "Demo", "technologies": ["Flask"]}],
    "preferences": {
        "primary_roles": ["Technical Support Engineer", "Solutions Engineer"],
        "secondary_roles": ["GRC Analyst"],
        "locations": ["Pune", "Bengaluru"],
    },
}


@pytest.fixture
def profile_dict() -> dict:
    return copy.deepcopy(FICTIONAL_PROFILE)


@pytest.fixture
def write_profile(tmp_path: Path):
    def _write(data: dict, name: str = "profile.yaml") -> Path:
        path = tmp_path / name
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return path

    return _write


@pytest.fixture
def settings(tmp_path: Path):
    return load_settings(
        env_file=tmp_path / "no.env",
        overrides={
            "APP_ENV": "testing",
            "FLASK_SECRET_KEY": "x" * 64,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
            "PROFILE_PATH": str(tmp_path / "profile.yaml"),
            "LOG_DIR": str(tmp_path / "logs"),
            "DASHBOARD_USERNAME": "admin",
            "DASHBOARD_PASSWORD_HASH": generate_password_hash(TEST_PASSWORD),
            # Never let tests pick up a real key from the environment.
            "ANTHROPIC_API_KEY": "",
            "AUTHORISED_EMAIL": "",
        },
        project_root=PROJECT_ROOT,
    )


@pytest.fixture
def session_factory(settings):
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def app(settings, session_factory):
    application = create_app(settings)
    # Point the app at the already-created schema.
    application.extensions["db_session_factory"] = session_factory
    application.config["WTF_CSRF_ENABLED"] = False
    yield application
    application.extensions["db_engine"].dispose()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def logged_in_client(client):
    resp = client.post("/login", data={"username": "admin", "password": TEST_PASSWORD})
    assert resp.status_code == 302
    return client
