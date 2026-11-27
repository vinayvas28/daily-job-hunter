"""Jinja filters shared by the dashboard and the email templates."""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def make_localtime(tz_name: str):
    tz = ZoneInfo(tz_name)

    def localtime(value: datetime | None, fmt: str = "%d %b %Y, %H:%M") -> str:
        """Render a UTC datetime in the configured time zone (IST by default)."""
        if value is None:
            return "—"
        if value.tzinfo is None:  # SQLite returns naive datetimes; we always store UTC
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(tz).strftime(fmt)

    return localtime


def safe_url(value: str | None) -> str | None:
    """Only http(s) links from job boards may be rendered (blocks javascript: URLs)."""
    if value and urlsplit(value).scheme.lower() in {"http", "https"}:
        return value
    return None
