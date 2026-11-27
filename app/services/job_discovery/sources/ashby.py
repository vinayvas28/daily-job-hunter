"""Ashby public Job Posting API (no key).

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
GET https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=true
"""
from __future__ import annotations

from typing import Any

from app.services.job_discovery.boards import Board
from app.services.job_discovery.posting import JobPosting, Salary
from app.services.job_discovery.sources.base import JobSource
from app.services.job_discovery.text import html_to_text, parse_iso_datetime, unique

BASE_URL = "https://api.ashbyhq.com/posting-api/job-board/{token}"


def _salary(raw: dict[str, Any]) -> Salary | None:
    comp = raw.get("compensation") or {}
    text = comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary")
    return Salary(text=text) if text else None


class AshbySource(JobSource):
    platform = "ashby"

    def fetch_raw(self, board: Board) -> list[dict[str, Any]]:
        data = self.http.get_json(BASE_URL.format(token=board.token), params={"includeCompensation": "true"})
        return data.get("jobs", []) if isinstance(data, dict) else data

    def parse(self, raw: dict[str, Any], board: Board) -> JobPosting | None:
        if raw.get("isListed") is False:
            return None  # hidden by the company; not a public opening
        address = (raw.get("address") or {}).get("postalAddress") or {}
        locations = unique(
            [raw.get("location")]
            + [s.get("location") for s in raw.get("secondaryLocations") or []]
            + [address.get("addressCountry")]
        )
        return JobPosting(
            source=self.platform,
            board_token=board.token,
            external_id=raw["id"],
            company=board.company,
            title=raw["title"].strip(),
            url=raw["jobUrl"],
            apply_url=raw.get("applyUrl"),
            locations=locations,
            is_remote=bool(raw.get("isRemote")) or (raw.get("workplaceType") or "").lower() == "remote",
            description=raw.get("descriptionPlain") or html_to_text(raw.get("descriptionHtml")),
            posted_at=parse_iso_datetime(raw.get("publishedAt")),
            department=raw.get("department"),
            employment_type=raw.get("employmentType"),
            salary=_salary(raw),
        )
