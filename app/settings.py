"""Central configuration loading.

Three layers, each with one job:
  * ``.env``        -> secrets and machine-specific values (never committed)
  * ``config.yaml`` -> non-secret application behaviour (committed)
  * profile YAML    -> personal candidate data (see app.services.profile)

Everything else in the codebase receives a ``Settings`` object instead of
reading ``os.environ`` directly, which keeps configuration testable.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent

VALID_ENVS = {"development", "production", "testing"}
INSECURE_SECRET_KEYS = {"", "change-me", "dev", "secret"}


class ConfigError(RuntimeError):
    """Raised when configuration is missing or invalid."""


# ---------------------------------------------------------------- config.yaml
class AppSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = "Daily Job Hunter"
    timezone: str = "Asia/Kolkata"

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown time zone: {value}") from exc
        return value


class ShortlistSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_size: int = Field(default=3, ge=1, le=10)
    daily_run_time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class DiscoverySection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards_file: str = "config/companies.yaml"
    max_posting_age_days: int = Field(default=30, ge=1, le=365)
    max_title_level: int | None = Field(default=2, ge=1, le=10)
    request_timeout_seconds: float = Field(default=20, gt=0, le=120)
    request_delay_seconds: float = Field(default=0.5, ge=0, le=10)
    max_retries: int = Field(default=2, ge=0, le=5)
    role_aliases: dict[str, list[str]] = Field(default_factory=dict)


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: AppSection = AppSection()
    shortlist: ShortlistSection = ShortlistSection()
    discovery: DiscoverySection = DiscoverySection()


def load_app_config(path: Path) -> AppConfig:
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return AppConfig.model_validate(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        raise ConfigError(f"{path.name} is invalid:\n{exc}") from exc


# ------------------------------------------------------------------ Settings
@dataclass(frozen=True)
class Settings:
    env: str
    secret_key: str
    database_url: str
    profile_path: Path
    log_dir: Path
    log_level: str
    dashboard_username: str
    dashboard_password_hash: str | None
    dashboard_host: str
    dashboard_port: int
    app_config: AppConfig = field(default_factory=AppConfig)
    project_root: Path = PROJECT_ROOT

    @property
    def private_dir(self) -> Path:
        return self.project_root / "data" / "private"

    @property
    def is_production(self) -> bool:
        return self.env == "production"


def _resolve(path_str: str, root: Path) -> Path:
    path = Path(path_str)
    return path if path.is_absolute() else (root / path)


def _resolve_sqlite_url(url: str, root: Path) -> str:
    """Make relative SQLite paths relative to the project root, not the CWD.

    Task Scheduler starts processes in C:\\Windows\\System32 by default, so a
    CWD-relative database path would silently create a second, empty database.
    """
    prefix = "sqlite:///"
    if url.startswith(prefix) and url != "sqlite:///:memory:":
        db_path = Path(url[len(prefix):])
        if not db_path.is_absolute():
            db_path = root / db_path
        return prefix + db_path.as_posix()
    return url


def load_settings(
    env_file: Path | None = None,
    overrides: Mapping[str, str] | None = None,
    config_path: Path | None = None,
    project_root: Path = PROJECT_ROOT,
) -> Settings:
    """Build Settings from environment (+ optional .env file) and config.yaml.

    ``overrides`` takes precedence over the environment; tests use it to
    avoid mutating ``os.environ``.
    """
    env_path = env_file if env_file is not None else project_root / ".env"
    if env_path.exists():
        # override=False: real environment variables beat the .env file.
        load_dotenv(env_path, override=False)

    source: dict[str, str] = dict(os.environ)
    if overrides:
        source.update(overrides)

    def get(key: str, default: str = "") -> str:
        return source.get(key, default).strip()

    env = get("APP_ENV", "development").lower()
    if env not in VALID_ENVS:
        raise ConfigError(f"APP_ENV must be one of {sorted(VALID_ENVS)}, got {env!r}")

    secret_key = get("FLASK_SECRET_KEY")
    if secret_key in INSECURE_SECRET_KEYS or len(secret_key) < 32:
        if env == "production":
            raise ConfigError(
                "FLASK_SECRET_KEY must be a random string of at least 32 characters "
                "in production. See .env.example."
            )

    try:
        port = int(get("DASHBOARD_PORT", "5000"))
    except ValueError as exc:
        raise ConfigError("DASHBOARD_PORT must be an integer") from exc

    log_level = get("LOG_LEVEL", "INFO").upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError(f"LOG_LEVEL {log_level!r} is not a valid logging level")

    return Settings(
        env=env,
        secret_key=secret_key,
        database_url=_resolve_sqlite_url(
            get("DATABASE_URL", "sqlite:///data/private/job_hunter.db"), project_root
        ),
        profile_path=_resolve(get("PROFILE_PATH", "data/private/profile.yaml"), project_root),
        log_dir=_resolve(get("LOG_DIR", "logs"), project_root),
        log_level=log_level,
        dashboard_username=get("DASHBOARD_USERNAME", "admin"),
        dashboard_password_hash=get("DASHBOARD_PASSWORD_HASH") or None,
        dashboard_host=get("DASHBOARD_HOST", "127.0.0.1"),
        dashboard_port=port,
        app_config=load_app_config(config_path or project_root / "config.yaml"),
        project_root=project_root,
    )
