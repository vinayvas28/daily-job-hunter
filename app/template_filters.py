"""Jinja filters shared by the dashboard and the email templates."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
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


def _span(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} m"
    if seconds < 86400:
        return f"{seconds // 3600} h {seconds % 3600 // 60} m"
    return f"{seconds // 86400} d {seconds % 86400 // 3600} h"


def relative(value: datetime | None, now: datetime | None = None) -> str:
    """ "8 s ago" / "in 4 m" / "in 21 h 12 m": next to a clock time, so people don't do the sum."""
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    seconds = int((value - (now or datetime.now(timezone.utc))).total_seconds())
    return f"in {_span(seconds)}" if seconds > 0 else f"{_span(-seconds)} ago"


def duration(value: timedelta | None) -> str:
    """How long a run took: "30 s", "4 m 12 s", "1 h 3 m"."""
    if value is None:
        return ""
    s = max(0, int(value.total_seconds()))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} m {s % 60} s"
    return f"{s // 3600} h {s % 3600 // 60} m"


def safe_url(value: str | None) -> str | None:
    """Only http(s) links from job boards may be rendered (blocks javascript: URLs)."""
    if value and urlsplit(value).scheme.lower() in {"http", "https"}:
        return value
    return None
