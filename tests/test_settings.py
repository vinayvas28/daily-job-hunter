from pathlib import Path

import pytest

from app.settings import PROJECT_ROOT, ConfigError, load_app_config, load_settings


def _load(tmp_path, **overrides):
    base = {"APP_ENV": "testing", "LOG_DIR": str(tmp_path / "logs")}
    base.update(overrides)
    return load_settings(env_file=tmp_path / "missing.env", overrides=base)


def test_defaults_resolve_relative_to_project_root(tmp_path):
    s = _load(tmp_path, DATABASE_URL="sqlite:///data/private/x.db", PROFILE_PATH="data/private/p.yaml")
    assert s.database_url == "sqlite:///" + (PROJECT_ROOT / "data/private/x.db").as_posix()
    assert s.profile_path == PROJECT_ROOT / "data/private/p.yaml"


def test_production_rejects_weak_secret_key(tmp_path):
    with pytest.raises(ConfigError, match="FLASK_SECRET_KEY"):
        _load(tmp_path, APP_ENV="production", FLASK_SECRET_KEY="change-me")


def test_production_accepts_strong_secret_key(tmp_path):
    s = _load(tmp_path, APP_ENV="production", FLASK_SECRET_KEY="a" * 64)
    assert s.is_production


def test_invalid_env_name(tmp_path):
    with pytest.raises(ConfigError, match="APP_ENV"):
        _load(tmp_path, APP_ENV="staging")


def test_invalid_port(tmp_path):
    with pytest.raises(ConfigError, match="DASHBOARD_PORT"):
        _load(tmp_path, DASHBOARD_PORT="abc")


def test_empty_password_hash_is_none(tmp_path):
    assert _load(tmp_path, DASHBOARD_PASSWORD_HASH="").dashboard_password_hash is None


def test_password_hash_survives_env_file_roundtrip(tmp_path):
    """werkzeug hashes contain '$'; dotenv must not treat it as interpolation."""
    from dotenv import dotenv_values, set_key
    from werkzeug.security import check_password_hash, generate_password_hash

    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    hashed = generate_password_hash("a-long-test-password")
    set_key(str(env), "DASHBOARD_PASSWORD_HASH", hashed, quote_mode="always")
    stored = dotenv_values(env)["DASHBOARD_PASSWORD_HASH"]
    assert stored == hashed
    assert check_password_hash(stored, "a-long-test-password")


def test_real_config_yaml_is_valid():
    cfg = load_app_config(PROJECT_ROOT / "config.yaml")
    assert cfg.app.timezone == "Asia/Kolkata"
    assert cfg.shortlist.daily_size == 3


@pytest.mark.parametrize(
    "content, match",
    [
        ("app:\n  timezone: Mars/Olympus\n", "time zone"),
        ("shortlist:\n  daily_run_time: '25:00'\n", "daily_run_time"),
        ("shortlist:\n  daily_sise: 3\n", "daily_sise"),  # typo is rejected
        ("app: [unclosed\n", "not valid YAML"),
    ],
)
def test_invalid_config_yaml(tmp_path: Path, content, match):
    path = tmp_path / "config.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError, match=match):
        load_app_config(path)
