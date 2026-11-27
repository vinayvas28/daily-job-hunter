"""Flask application factory.

``create_app`` builds a fresh app per call (rather than a module-level global),
so tests can create isolated apps with their own temporary databases.
"""
from __future__ import annotations

import logging
import secrets
from datetime import timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Flask, render_template
from flask_wtf.csrf import CSRFProtect

from app.db import make_engine, make_session_factory
from app.logging_setup import configure_logging
from app.settings import INSECURE_SECRET_KEYS, Settings, load_settings

csrf = CSRFProtect()
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> Flask:
    settings = settings or load_settings()
    configure_logging(settings.log_dir, settings.log_level)

    app = Flask(__name__)
    secret_key = settings.secret_key
    if secret_key in INSECURE_SECRET_KEYS or len(secret_key) < 32:
        # Only reachable outside production (load_settings refuses it there).
        logger.warning("FLASK_SECRET_KEY is weak or unset; using a temporary key. "
                       "Dashboard sessions will reset on restart.")
        secret_key = secrets.token_hex(32)

    app.config.update(
        SECRET_KEY=secret_key,
        TESTING=settings.env == "testing",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # Secure cookies need HTTPS; enable when the dashboard is served over TLS.
        SESSION_COOKIE_SECURE=False,
        PERMANENT_SESSION_LIFETIME=8 * 3600,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    )

    engine = make_engine(settings.database_url)
    app.extensions["settings"] = settings
    app.extensions["db_engine"] = engine
    app.extensions["db_session_factory"] = make_session_factory(engine)

    csrf.init_app(app)

    from app.routes.auth import bp as auth_bp
    from app.routes.dashboard import bp as dashboard_bp
    from app.routes.jobs import bp as jobs_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(jobs_bp)

    tz = ZoneInfo(settings.app_config.app.timezone)

    @app.template_filter("localtime")
    def _localtime(value, fmt="%d %b %Y, %H:%M"):
        """Render a UTC datetime in the configured time zone (IST by default)."""
        if value is None:
            return "—"
        if value.tzinfo is None:  # SQLite returns naive datetimes; we always store UTC
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(tz).strftime(fmt)

    @app.template_filter("safe_url")
    def _safe_url(value):
        """Only http(s) links from job boards may be rendered (blocks javascript: URLs)."""
        if value and urlsplit(value).scheme.lower() in {"http", "https"}:
            return value
        return None

    @app.context_processor
    def _inject_app_name():
        return {"app_name": settings.app_config.app.name}

    @app.after_request
    def _security_headers(response):
        # All assets (incl. Bootstrap) are served locally, so 'self' suffices.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'",
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.errorhandler(404)
    def _not_found(_err):
        return render_template("error.html", code=404, message="Page not found."), 404

    @app.errorhandler(500)
    def _server_error(_err):
        logger.exception("Unhandled error while serving request")
        return render_template("error.html", code=500, message="Something went wrong. Check logs/app.log."), 500

    return app
