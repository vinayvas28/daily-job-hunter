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
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping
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
    min_score: int = Field(default=50, ge=0, le=100)  # jobs below this verified score are never emailed


GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_secret_path: str = "data/private/gmail_client_secret.json"
    # keyring = Windows Credential Manager (recommended); file = token_path (plain JSON, gitignored)
    token_store: Literal["keyring", "file"] = "keyring"
    token_path: str = "data/private/gmail_token.json"
    # Least privilege: send + read-only (no modify/delete). Changing scopes requires re-running gmail-auth.
    scopes: list[str] = Field(default_factory=lambda: [GMAIL_SEND_SCOPE, GMAIL_READ_SCOPE], min_length=1)
    send_retries: int = Field(default=2, ge=0, le=5)

    @field_validator("scopes")
    @classmethod
    def _google_scopes(cls, value: list[str]) -> list[str]:
        bad = [s for s in value if not s.startswith("https://www.googleapis.com/auth/gmail.")]
        if bad:
            raise ValueError(f"only Gmail scopes are allowed, got {bad}")
        return value


class EmailSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    send_when_empty: bool = True       # send a short "no new matches" email instead of nothing
    commands_enabled: bool = True      # replies are read and acted on (Phase 5)
    preview_dir: str = "data/private/email_previews"


class CommandsSection(BaseModel):
    """Email command processing (Module F)."""

    model_config = ConfigDict(extra="forbid")
    lookback_days: int = Field(default=7, ge=1, le=30)          # only read emails this recent
    max_messages_per_run: int = Field(default=25, ge=1, le=200)
    llm_suggestions: bool = True       # ask the language model "did you mean ...?" for unclear text (never executed)
    llm_timeout_seconds: float = Field(default=300, gt=0, le=1800)
    watch_every_seconds: int = Field(default=20, ge=10, le=600)  # reply watcher: how often to look for a new reply


class NaukriAlertsSection(BaseModel):
    """Jobs from your own Naukri job-alert emails (Naukri.com itself is never visited)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    lookback_days: int = Field(default=3, ge=1, le=60)


class DiscoverySection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards_file: str = "config/companies.yaml"
    max_posting_age_days: int = Field(default=30, ge=1, le=365)
    max_title_level: int | None = Field(default=2, ge=1, le=10)
    request_timeout_seconds: float = Field(default=20, gt=0, le=120)
    request_delay_seconds: float = Field(default=0.5, ge=0, le=10)
    max_retries: int = Field(default=2, ge=0, le=5)
    role_aliases: dict[str, list[str]] = Field(default_factory=dict)


class PricingSection(BaseModel):
    """USD per million tokens, used only to *estimate* spend for logs/dashboard.
    The Anthropic Console is the source of truth for what you are billed."""

    model_config = ConfigDict(extra="forbid")
    input_per_mtok: float = Field(default=0.10, ge=0)
    output_per_mtok: float = Field(default=0.50, ge=0)
    cache_read_multiplier: float = Field(default=0.1, ge=0)
    cache_write_multiplier: float = Field(default=1.25, ge=0)


class AnthropicProviderSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(default="claude-haiku-5-5", min_length=1)
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = Field(default=16000, ge=1024, le=64000)
    request_timeout_seconds: float = Field(default=120, gt=0, le=600)
    pricing: PricingSection = PricingSection()


class OllamaProviderSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = "http://127.0.0.1:11434"
    model: str = Field(default="qwen2.5:3b", min_length=1)
    num_ctx: int = Field(default=12288, ge=2048, le=131072)
    temperature: float = Field(default=0.0, ge=0, le=2)
    seed: int | None = 42
    think: bool | None = None  # only for models with a thinking mode (e.g. qwen3); None = don't send
    keep_alive: str = "10m"
    request_timeout_seconds: float = Field(default=900, gt=0, le=3600)

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not re.match(r"^https?://[^/\s]+/?$", value):
            raise ValueError("base_url must look like http://127.0.0.1:11434")
        return value.rstrip("/")


SCORE_COMPONENTS = ("required_skills", "preferred_skills", "experience", "education", "location", "role_alignment")
STATUSES_WITH_CREDIT = ("MATCHED", "PARTIAL", "MISSING")


class ScoringSection(BaseModel):
    """Python-side scoring. The language model never changes these results."""

    model_config = ConfigDict(extra="forbid")
    weights: dict[str, float] = Field(default_factory=lambda: {
        "required_skills": 35, "preferred_skills": 10, "experience": 20,
        "education": 10, "location": 10, "role_alignment": 15,
    })
    status_credit: dict[str, float] = Field(default_factory=lambda: {"MATCHED": 1.0, "PARTIAL": 0.5, "MISSING": 0.0})
    mentioned_skill_weight: float = Field(default=0.5, ge=0, le=1)  # skills seen only in duties/untitled text
    experience_partial_gap_years: float = Field(default=1.0, ge=0, le=10)
    related_degree_fields: list[str] = Field(default_factory=lambda: [
        "computer science", "computer engineering", "information technology", "it", "engineering",
        "technical", "related", "stem", "data science", "artificial intelligence", "analytics",
        "information systems", "computer applications",
    ])

    @field_validator("weights")
    @classmethod
    def _valid_weights(cls, value: dict[str, float]) -> dict[str, float]:
        unknown = set(value) - set(SCORE_COMPONENTS)
        missing = set(SCORE_COMPONENTS) - set(value)
        if unknown or missing:
            raise ValueError(f"weights must have exactly {list(SCORE_COMPONENTS)}; "
                             f"unknown {sorted(unknown)}, missing {sorted(missing)}")
        if any(w < 0 for w in value.values()) or sum(value.values()) <= 0:
            raise ValueError("weights must be >= 0 and not all zero")
        return value

    @field_validator("status_credit")
    @classmethod
    def _valid_credit(cls, value: dict[str, float]) -> dict[str, float]:
        if set(value) != set(STATUSES_WITH_CREDIT):
            raise ValueError(f"status_credit must have exactly {list(STATUSES_WITH_CREDIT)}")
        if not all(0 <= v <= 1 for v in value.values()):
            raise ValueError("status_credit values must be between 0 and 1")
        if not value["MATCHED"] >= value["PARTIAL"] >= value["MISSING"]:
            raise ValueError("status_credit must satisfy MATCHED >= PARTIAL >= MISSING")
        return value


class AnalysisSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["ollama", "anthropic"] = "ollama"
    use_llm: bool = True  # False = Python-only analysis (fast; no summary/similarities)
    skills_file: str = "config/skills.yaml"
    max_jobs_per_run: int = Field(default=25, ge=1, le=500)  # caps model calls per run
    scoring: ScoringSection = ScoringSection()
    ollama: OllamaProviderSection = OllamaProviderSection()
    anthropic: AnthropicProviderSection = AnthropicProviderSection()


class ApplicationsSection(BaseModel):
    """Browser automation (Module G)."""

    model_config = ConfigDict(extra="forbid")
    answers_file: str = "data/private/answers.yaml"
    screenshot_dir: str = "data/private/screenshots"
    headless: bool = True
    page_timeout_seconds: float = Field(default=30, gt=0, le=300)
    max_pages: int = Field(default=6, ge=1, le=20)
    max_per_run: int = Field(default=3, ge=1, le=20)
    attach_screenshots: int = Field(default=2, ge=0, le=6)  # in the review email
    submission_enabled: bool = True     # master switch: false = approvals are recorded but nothing is submitted
    max_submit_attempts: int = Field(default=3, ge=1, le=10)  # failures BEFORE clicking submit; then give up
    # Security codes a site emails you after Submit (e.g. Greenhouse). Permission given by you on
    # 2026-11-27. Visual CAPTCHAs and logins are never handled automatically.
    fill_email_security_codes: bool = True
    security_code_wait_seconds: int = Field(default=180, ge=30, le=900)
    submit_wait_seconds: int = Field(default=60, ge=5, le=300)  # how long to wait for the site after clicking submit


class TrackingSection(BaseModel):
    """Application tracking, monitoring and error recovery (Module H / Phase 7)."""

    model_config = ConfigDict(extra="forbid")
    read_employer_emails: bool = True       # look for employer confirmations of UNVERIFIED applications
    employer_email_lookback_days: int = Field(default=30, ge=1, le=180)
    stale_in_progress_minutes: int = Field(default=120, ge=10, le=10080)  # preparation that never finished
    stale_task_hours: int = Field(default=6, ge=1, le=168)                # task runs left RUNNING by a crash
    outbox_dir: str = "data/private/outbox"  # notification emails that failed to send, retried later
    outbox_max_attempts: int = Field(default=5, ge=1, le=50)


class ScheduleSection(BaseModel):
    """Windows Task Scheduler (Phase 8). Times are the computer's local time (IST here)."""

    model_config = ConfigDict(extra="forbid")
    task_folder: str = Field(default="DailyJobHunter", pattern=r"^[A-Za-z0-9_-]+$")
    daily_time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    daily_use_llm: bool = False        # local AI text is slow here; scores alone are enough for the email
    replies_every_minutes: int = Field(default=15, ge=5, le=720)
    instant_replies: bool = True       # also install the email-watch task (acts on a reply within ~20 s)
    monitor_every_minutes: int = Field(default=60, ge=15, le=1440)
    max_run_minutes: int = Field(default=120, ge=10, le=720)  # Task Scheduler stops a run after this


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: AppSection = AppSection()
    shortlist: ShortlistSection = ShortlistSection()
    discovery: DiscoverySection = DiscoverySection()
    analysis: AnalysisSection = AnalysisSection()
    email: EmailSection = EmailSection()
    gmail: GmailSection = GmailSection()
    commands: CommandsSection = CommandsSection()
    applications: ApplicationsSection = ApplicationsSection()
    tracking: TrackingSection = TrackingSection()
    schedule: ScheduleSection = ScheduleSection()
    naukri_alerts: NaukriAlertsSection = NaukriAlertsSection()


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
    # repr=False keeps the key out of tracebacks and debug prints of Settings.
    anthropic_api_key: str | None = field(default=None, repr=False)
    # The only address the app emails (and, from Phase 5, takes commands from).
    authorised_email: str | None = field(default=None, repr=False)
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

    authorised_email = get("AUTHORISED_EMAIL").lower() or None
    if authorised_email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", authorised_email):
        raise ConfigError("AUTHORISED_EMAIL is not a valid email address")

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
        anthropic_api_key=get("ANTHROPIC_API_KEY") or None,
        authorised_email=authorised_email,
    )
