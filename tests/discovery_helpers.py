"""Helpers for discovery tests: a fake HTTP transport serving fixture files.

DEVELOPMENT TEST DATA ONLY. Passing tests here prove the parsing/matching
logic, not that the real APIs work. Those are covered by tests/live.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.services.job_discovery.boards import Board
from app.services.job_discovery.evaluation import Criteria
from app.services.job_discovery.http import HttpClient
from app.services.job_discovery.matching import TargetRoleSpec, TitleMatcher
from app.settings import PROJECT_ROOT, load_app_config

FIXTURES = Path(__file__).parent / "fixtures"
FIXED_NOW = datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc)

BOARDS = {
    "greenhouse": Board(company="Example Co", platform="greenhouse", token="exampleco"),
    "lever": Board(company="Example Lever", platform="lever", token="exampleco"),
    "ashby": Board(company="Example Ashby", platform="ashby", token="exampleco"),
}

# The real target-role list (not personal data), so matching tests are realistic.
PRIMARY = [
    "Customer Success Engineer", "Technical Support Engineer", "Application Support Engineer",
    "Implementation Engineer", "Solutions Engineer", "Product Support Engineer",
    "Associate Technical Consultant", "IT Business Analyst",
]
SECONDARY = ["Junior Cybersecurity Analyst", "IT Risk Analyst", "GRC Analyst", "Security Support Engineer"]
ROLES = [TargetRoleSpec(t, "primary", i) for i, t in enumerate(PRIMARY)] + [
    TargetRoleSpec(t, "secondary", len(PRIMARY) + i) for i, t in enumerate(SECONDARY)
]
EXCLUDED = ["Senior", "Sr.", "Lead", "Principal", "Staff", "Director", "Head of"]
LOCATIONS = ["Gurugram", "Delhi NCR", "Bengaluru", "Hyderabad", "Pune"]


def real_aliases() -> dict[str, list[str]]:
    return load_app_config(PROJECT_ROOT / "config.yaml").discovery.role_aliases


def make_matcher() -> TitleMatcher:
    return TitleMatcher(ROLES, aliases=real_aliases(), excluded_keywords=EXCLUDED, max_title_level=2)


def make_criteria() -> Criteria:
    return Criteria(
        matcher=make_matcher(),
        preferred_locations=LOCATIONS,
        remote_allowed=True,
        hard_max_experience_years=3,
        max_posting_age_days=30,
    )


def fixture_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def fixture_transport(overrides: dict[str, httpx.Response] | None = None) -> httpx.MockTransport:
    """Serve fixture files by API host; ``overrides`` maps host -> canned response."""
    files = {
        "boards-api.greenhouse.io": "greenhouse_board.json",
        "api.lever.co": "lever_board.json",
        "api.ashbyhq.com": "ashby_board.json",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if overrides and host in overrides:
            return overrides[host]
        if host in files:
            return httpx.Response(200, json=fixture_json(files[host]))
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def fixture_http(**overrides) -> HttpClient:
    return HttpClient(transport=fixture_transport(overrides or None), sleep=lambda s: None)
