"""Lever Postings API (public, no key).

Docs: https://github.com/lever/postings-api
GET https://api.lever.co/v0/postings/{token}?mode=json
"""
from __future__ import annotations

from typing import Any

from app.services.job_discovery.boards import Board
from app.services.job_discovery.posting import JobPosting, Salary
from app.services.job_discovery.sources.base import JobSource
from app.services.job_discovery.text import clean_whitespace, html_to_text, parse_epoch_millis, unique

BASE_URL = "https://api.lever.co/v0/postings/{token}"
COUNTRY_NAMES = {"IN": "India"}


def _salary(raw: dict[str, Any]) -> Salary | None:
    rng = raw.get("salaryRange") or {}
    text = (raw.get("salaryDescriptionPlain") or "").strip() or None
    if not rng and not text:
        return None
    lo, hi, cur, interval = rng.get("min"), rng.get("max"), rng.get("currency"), rng.get("interval")
    if not text and (lo or hi):
        amount = f"{lo:,.0f}–{hi:,.0f}" if lo and hi else f"{(lo or hi):,.0f}"
        text = " ".join(p for p in (cur, amount, interval) if p)
    return Salary(min_amount=lo, max_amount=hi, currency=cur, interval=interval, text=text)


class LeverSource(JobSource):
    platform = "lever"

    def fetch_raw(self, board: Board) -> list[dict[str, Any]]:
        return self.http.get_json(BASE_URL.format(token=board.token), params={"mode": "json"})

    def parse(self, raw: dict[str, Any], board: Board) -> JobPosting:
        cats = raw.get("categories") or {}
        country = raw.get("country")
        locations = unique(
            [cats.get("location")] + list(cats.get("allLocations") or []) + [COUNTRY_NAMES.get(country, country)]
        )
        workplace = (raw.get("workplaceType") or "").lower()

        sections = [raw.get("descriptionPlain") or ""]
        for block in raw.get("lists") or []:
            sections.append(f"{block.get('text', '').strip()}\n{html_to_text(block.get('content'))}")
        sections.append(raw.get("additionalPlain") or "")

        return JobPosting(
            source=self.platform,
            board_token=board.token,
            external_id=raw["id"],
            company=board.company,
            title=raw["text"].strip(),
            url=raw["hostedUrl"],
            apply_url=raw.get("applyUrl"),
            locations=locations,
            is_remote=workplace == "remote" or any("remote" in loc.lower() for loc in locations),
            description=clean_whitespace("\n\n".join(s for s in sections if s.strip())),
            posted_at=parse_epoch_millis(raw.get("createdAt")),
            department=cats.get("department") or cats.get("team"),
            employment_type=cats.get("commitment"),
            salary=_salary(raw),
        )
