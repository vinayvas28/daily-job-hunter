"""Greenhouse Job Board API (public, no key).

Docs: https://developers.greenhouse.io/job-board.html
GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
"""
from __future__ import annotations

from typing import Any

from app.services.job_discovery.boards import Board
from app.services.job_discovery.posting import JobPosting
from app.services.job_discovery.sources.base import JobSource
from app.services.job_discovery.text import html_to_text, parse_iso_datetime, unique

BASE_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


class GreenhouseSource(JobSource):
    platform = "greenhouse"

    def fetch_raw(self, board: Board) -> list[dict[str, Any]]:
        data = self.http.get_json(BASE_URL.format(token=board.token), params={"content": "true"})
        return data.get("jobs", []) if isinstance(data, dict) else data

    def parse(self, raw: dict[str, Any], board: Board) -> JobPosting:
        locations = unique(
            [(raw.get("location") or {}).get("name")]
            + [o.get("location") or o.get("name") for o in raw.get("offices") or []]
        )
        departments = raw.get("departments") or []
        return JobPosting(
            source=self.platform,
            board_token=board.token,
            external_id=str(raw["id"]),
            company=board.company,
            title=raw["title"].strip(),
            url=raw["absolute_url"],
            apply_url=raw["absolute_url"],
            locations=locations,
            is_remote=any("remote" in loc.lower() for loc in locations),
            # Greenhouse double-escapes: the HTML itself is HTML-escaped.
            description=html_to_text(raw.get("content"), unescape_first=True),
            posted_at=parse_iso_datetime(raw.get("first_published") or raw.get("updated_at")),
            department=departments[0].get("name") if departments else None,
        )
