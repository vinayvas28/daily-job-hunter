import pytest

from app import create_app
from app.db import session_scope
from app.services.profile import load_profile_file, upsert_profile
from tests.conftest import TEST_PASSWORD


@pytest.mark.parametrize("path", ["/", "/profile"])
def test_pages_require_login(client, path):
    resp = client.get(path)
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_wrong_password_rejected(client):
    resp = client.post("/login", data={"username": "admin", "password": "wrong"})
    assert resp.status_code == 401
    assert b"Invalid username or password" in resp.data


def test_wrong_username_rejected(client):
    resp = client.post("/login", data={"username": "root", "password": TEST_PASSWORD})
    assert resp.status_code == 401


def test_login_then_overview(logged_in_client):
    resp = logged_in_client.get("/")
    assert resp.status_code == 200
    assert b"Not imported" in resp.data  # empty DB


def test_profile_page_shows_imported_profile(logged_in_client, app, profile_dict, write_profile):
    with session_scope(app.extensions["db_session_factory"]) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    resp = logged_in_client.get("/profile")
    assert resp.status_code == 200
    assert b"Test Candidate" in resp.data
    assert b"GRC Analyst" in resp.data


def test_open_redirect_blocked(client):
    resp = client.post(
        "/login?next=https://evil.example.com/",
        data={"username": "admin", "password": TEST_PASSWORD},
    )
    assert resp.headers["Location"] == "/"


def test_local_next_honoured(client):
    resp = client.post("/login?next=/profile", data={"username": "admin", "password": TEST_PASSWORD})
    assert resp.headers["Location"] == "/profile"


def test_logout_clears_session(logged_in_client):
    logged_in_client.post("/logout")
    assert logged_in_client.get("/").status_code == 302


def test_fails_closed_without_password_hash(settings, session_factory):
    from dataclasses import replace

    app = create_app(replace(settings, dashboard_password_hash=None))
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    assert b"No dashboard password is configured" in client.get("/login").data
    assert client.post("/login", data={"username": "admin", "password": ""}).status_code == 401


def test_csrf_enforced_when_enabled(settings, session_factory):
    app = create_app(settings)  # CSRF on, as in real use
    resp = app.test_client().post("/login", data={"username": "admin", "password": TEST_PASSWORD})
    assert resp.status_code == 400


def test_security_headers(client):
    resp = client.get("/login")
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]


def test_404_page(logged_in_client):
    resp = logged_in_client.get("/does-not-exist")
    assert resp.status_code == 404
