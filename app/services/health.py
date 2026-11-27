"""What's configured and what's missing: shared by `check-config` and the dashboard's
Configuration page. Reports only set/not set for secrets, never their values."""
from __future__ import annotations

from dataclasses import dataclass, field

from app.settings import INSECURE_SECRET_KEYS, Settings


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    hint: str = ""
    warnings: list[str] = field(default_factory=list)


def token_store(settings: Settings):
    from app.services.email import FileTokenStore, KeyringTokenStore

    g = settings.app_config.gmail
    return KeyringTokenStore() if g.token_store == "keyring" else FileTokenStore(settings.project_root / g.token_path)


def config_checks(settings: Settings, check_ollama: bool = True) -> list[Check]:
    from app.services.profile import ProfileError, check_profile, load_profile_file

    s = settings
    g = s.app_config.gmail
    checks = [
        Check(".env file", (s.project_root / ".env").exists(), "run: python -m app.cli generate-secret-key"),
        Check("FLASK_SECRET_KEY", s.secret_key not in INSECURE_SECRET_KEYS and len(s.secret_key) >= 32,
              "run: python -m app.cli generate-secret-key"),
        Check("DASHBOARD_PASSWORD_HASH", bool(s.dashboard_password_hash), "run: python -m app.cli set-dashboard-password"),
        Check("AUTHORISED_EMAIL (digest recipient)", bool(s.authorised_email), "set it in .env"),
        Check(f"Gmail OAuth client file ({g.client_secret_path})", (s.project_root / g.client_secret_path).exists(),
              "see README: One-time Gmail setup"),
    ]
    try:
        authorised = token_store(s).load() is not None
    except Exception:  # noqa: BLE001 - keyring backend problems shouldn't break the report
        authorised = False
    checks.append(Check("Gmail authorisation", authorised, "run: python -m app.cli gmail-auth"))
    analysis = s.app_config.analysis
    if analysis.provider == "ollama":
        if check_ollama:
            from app.services.ai_analysis import AnalysisRetryable
            from app.services.ai_analysis.ollama_client import OllamaAnalyzer

            try:
                installed, running = OllamaAnalyzer(analysis.ollama).installed_models(), True
            except AnalysisRetryable:
                installed, running = [], False
            checks.append(Check(f"Ollama server at {analysis.ollama.base_url}", running, "start the Ollama app"))
            has_model = analysis.ollama.model in installed or f"{analysis.ollama.model}:latest" in installed
            checks.append(Check(f"Model {analysis.ollama.model}", has_model,
                                "" if not running else f"run: ollama pull {analysis.ollama.model}"))
    else:
        checks.append(Check("ANTHROPIC_API_KEY (provider is anthropic)", bool(s.anthropic_api_key), "set it in .env"))
    shown = (s.profile_path.relative_to(s.project_root) if s.profile_path.is_relative_to(s.project_root)
             else s.profile_path)
    warnings: list[str] = []
    if s.profile_path.exists():
        try:
            warnings = check_profile(load_profile_file(s.profile_path), s.project_root).warnings
        except ProfileError as exc:
            warnings = [f"ERROR: {exc}"]
    checks.append(Check(f"Profile file ({shown})", s.profile_path.exists(),
                        "copy config/profile.example.yaml there and edit it", warnings))
    return checks
