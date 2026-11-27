"""Single-user login for the dashboard.

The password is never stored, only a salted hash (werkzeug's scrypt/pbkdf2)
in ``DASHBOARD_PASSWORD_HASH``. If no hash is configured, login is impossible:
the dashboard fails closed rather than open.
"""
from __future__ import annotations

import hmac
import logging
from functools import wraps
from urllib.parse import urlparse

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

bp = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user"):
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def _safe_next(target: str | None) -> str:
    """Only allow redirects to local paths (prevents open-redirect attacks)."""
    if not target:
        return url_for("dashboard.index")
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return url_for("dashboard.index")
    return target


@bp.route("/login", methods=["GET", "POST"])
def login():
    settings = current_app.extensions["settings"]
    configured = bool(settings.dashboard_password_hash)

    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        username_ok = hmac.compare_digest(username.encode(), settings.dashboard_username.encode())
        password_ok = configured and check_password_hash(settings.dashboard_password_hash, password)
        if username_ok and password_ok:
            session.clear()  # new session on login: prevents session fixation
            session["user"] = settings.dashboard_username
            session.permanent = True
            logger.info("Dashboard login succeeded")
            return redirect(_safe_next(request.args.get("next")))
        logger.warning("Dashboard login failed")
        flash("Invalid username or password.", "danger")
        return render_template("auth/login.html", configured=configured), 401

    return render_template("auth/login.html", configured=configured)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("Signed out.", "info")
    return redirect(url_for("auth.login"))
