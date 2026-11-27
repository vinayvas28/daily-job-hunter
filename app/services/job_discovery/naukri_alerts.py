"""Jobs from YOUR Naukri job-alert emails (read-only; Naukri.com itself is never visited).

Naukri has no public job feed and its site forbids automated access, so the assistant doesn't
scrape it. Instead it reads the job alerts Naukri already emails you and treats each listed job
like any discovered posting: the same title / seniority / location / age / experience rules,
the same scoring, the same daily email. Applying stays with you, on Naukri (it needs your login).

Trust: an alert is used only if it is from @naukri.com AND Gmail authenticated it (DKIM/DMARC
pass), so a forged "alert" can't inject fake jobs. Links are reduced to the public job page:
the tracking parameters (uid, xid, ...) that identify you are dropped.

Real alert layout (Sep 2026), per job:  title (link /jd/job-listings-...-<min>-to-<max>-years-<id>),
company, [AmbitionBox rating link], location, salary, "Apply" (same link).
"""
from __future__ import annotations

import html as html_lib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlparse

from app.services.job_discovery.posting import JobPosting, Salary

SOURCE = "naukri"
BOARD = "naukri-alerts"
SENDER_DOMAIN = "naukri.com"
_SLUG = re.compile(r"^/(?:jd/)?(job-listings-[a-z0-9-]+?-(\d+)-to-(\d+)-years?-(\d{6,}))/?$")
_AUTH_PASS = re.compile(r"\b(dkim|dmarc)=pass\b[^;]*naukri\.com", re.I)
_NOISE = {"apply", "apply now", "view all recommendations", "yes", "no"}
_RATING = re.compile(r"^\d(\.\d)?$")
_DURATION = re.compile(r"\bduration\b|^\d+\s*(months?|weeks?)\b", re.I)   # internship cards
_STIPEND = re.compile(r"^(unpaid|paid|stipend\b.*|\d[\d,.]*\s*(/|per)\s*month.*)$", re.I)
_SALARY_HINT = re.compile(r"\b(lacs?|lakhs?|lpa|pa|per (annum|month)|not disclosed|rs\.?|inr|₹)\b", re.I)


@dataclass
class _Card:
    path: str
    texts: list[str] = field(default_factory=list)


class _AlertParser(HTMLParser):
    """Collects, for every job link, the visible text that follows it until the next job."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: dict[str, _Card] = {}
        self.order: list[str] = []
        self._href: str | None = None
        self._current: _Card | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head", "title"):
            self._skip += 1
        if tag == "a":
            self._href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head", "title"):
            self._skip = max(0, self._skip - 1)
        if tag == "a":
            self._href = None

    def handle_data(self, data):
        text = " ".join(data.split())
        if not text or self._skip:
            return
        path = urlparse(html_lib.unescape(self._href or "")).path if self._href else ""
        host = urlparse(html_lib.unescape(self._href or "")).netloc if self._href else ""
        if path and _SLUG.match(path) and host.endswith(SENDER_DOMAIN):
            key = _SLUG.match(path).group(1)
            if key not in self.cards:
                self.cards[key] = _Card(key)
                self.order.append(key)
            self._current = self.cards[key]
        if self._current is not None:
            self._current.texts.append(text)
            # A card ends with its own "Apply" link; "View All Recommendations" ends the job list.
            if text.lower() in ("apply", "apply now", "view all recommendations"):
                self._current = None


def _posted_from_id(job_id: str, received: datetime) -> datetime:
    """Naukri ids start with the posting date DDMMYY (e.g. 180926... = 18 Sep 2026). Used only if plausible."""
    try:
        d = datetime.strptime(job_id[:6], "%d%m%y").replace(tzinfo=timezone.utc)
    except ValueError:
        return received
    return d if received - timedelta(days=120) <= d <= received + timedelta(days=1) else received


def _locations(text: str) -> tuple[list[str], bool]:
    remote = bool(re.search(r"\bremote\b|work from home|\bwfh\b", text, re.I))
    text = re.sub(r"^(hybrid|remote|work from home)\s*-\s*", "", text, flags=re.I)
    parts = [re.sub(r"\s*\(.*?\)", "", p).strip() for p in re.split(r",|/(?!\s*NCR)", text)]
    return [p for p in parts if p] or ([text] if text else []), remote


def _places_from_slug(slug: str) -> list[str]:
    """Internship cards show no location; the link does (".../job-listings-...-hyderabad-0-to-1-years-...").
    Only words the location rules already know as Indian places are taken from it."""
    from app.services.job_discovery.location import _INDIA_TERMS

    words = slug.lower()
    found = [t for t in sorted(_INDIA_TERMS, key=len, reverse=True) if t != "india"
             and re.search(rf"(?<![a-z]){re.escape(t.replace(' ', '-'))}(?![a-z])", words)]
    keep = [t for t in found if not any(t != o and t in o for o in found)]  # "delhi" inside "new-delhi"
    return [t.title() for t in keep]


def parse_alert(html: str, received: datetime) -> list[JobPosting]:
    parser = _AlertParser()
    parser.feed(html)
    postings = []
    for key in parser.order:
        card = parser.cards[key]
        m = _SLUG.match("/" + card.path)
        lo, hi, job_id = m.group(2), m.group(3), m.group(4)
        texts = [t for t in card.texts if t.lower() not in _NOISE and not _RATING.match(t)]
        if len(texts) < 3:  # need at least title, company, location
            continue
        title, company = texts[0], texts[1]
        rest = texts[2:]
        internship = [t for t in rest if _DURATION.search(t) or _STIPEND.match(t)]
        rest = [t for t in rest if t not in internship]
        salary_text = next((t for t in rest if _SALARY_HINT.search(t)), None)
        location_text = next((t for t in rest if t != salary_text), "")
        if location_text:
            locations, remote = _locations(location_text)
        else:
            locations, remote = _places_from_slug(card.path), False
            location_text = ", ".join(locations) + (" (from the job link)" if locations else "not shown in the alert")
        url = f"https://www.naukri.com/{card.path}"
        description = (f"From your Naukri job alert ({received:%d %b %Y}); only this summary is available.\n"
                       + (f"Internship: {', '.join(internship)}.\n" if internship else "")
                       + f"Experience: {lo}-{hi} years.\nLocation: {location_text}.\n"
                       + (f"Salary: {salary_text}.\n" if salary_text and "not disclosed" not in salary_text.lower()
                          else ""))
        postings.append(JobPosting(
            source=SOURCE, board_token=BOARD, external_id=job_id, company=company, title=title, url=url,
            apply_url=url, locations=locations, is_remote=remote, description=description,
            posted_at=_posted_from_id(job_id, received),
            salary=Salary(text=salary_text) if salary_text and "not disclosed" not in salary_text.lower() else None,
        ))
    return postings


def trusted_alert(from_address: str, auth_results: str) -> tuple[bool, str]:
    domain = from_address.rsplit("@", 1)[-1].lower()
    if not (domain == SENDER_DOMAIN or domain.endswith("." + SENDER_DOMAIN)):
        return False, f"not from {SENDER_DOMAIN}"
    if not _AUTH_PASS.search(auth_results or ""):
        return False, "Gmail could not authenticate it as Naukri (no DKIM/DMARC pass)"
    return True, "authenticated Naukri email"


@dataclass
class AlertImportReport:
    emails: int = 0
    untrusted: list[str] = field(default_factory=list)
    postings: int = 0
    result: object | None = None  # BoardResult from DiscoveryService.ingest


class NaukriAlertImporter:
    """Reads recent Naukri alert emails and hands their jobs to discovery (same rules, same storage)."""

    def __init__(self, inbox, discovery, lookback_days: int = 3, max_emails: int = 30) -> None:
        self.inbox, self.discovery = inbox, discovery
        self.lookback_days, self.max_emails = lookback_days, max_emails

    def run(self, report, dry_run: bool = False) -> AlertImportReport:
        out = AlertImportReport()
        query = f"from:{SENDER_DOMAIN} newer_than:{self.lookback_days}d"
        postings: dict[str, JobPosting] = {}
        for gid in self.inbox.search(query, limit=self.max_emails):
            email, html = self.inbox.get_with_html(gid)
            ok, why = trusted_alert(email.from_address, email.auth_results)
            if not ok:
                out.untrusted.append(f"{email.subject[:60]}: {why}")
                continue
            out.emails += 1
            for p in parse_alert(html, email.received_at or datetime.now(timezone.utc)):
                postings.setdefault(p.external_id, p)  # the same job is often in several alerts
        out.postings = len(postings)
        out.result = self.discovery.ingest("Naukri alerts", SOURCE, list(postings.values()), report, dry_run)
        return out
