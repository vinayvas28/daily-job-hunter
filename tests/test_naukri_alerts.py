"""Jobs from Naukri job-alert emails: parsing, trust, the same discovery rules, and applying stays yours."""
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import ApplicationRequest, Job, JobStatus
from app.services.commands.executor import CommandExecutor
from app.services.commands.inbox import IncomingEmail
from app.services.commands.parsing import parse
from app.services.job_discovery.naukri_alerts import NaukriAlertImporter, parse_alert, trusted_alert
from app.services.job_discovery.posting import JobPosting
from app.services.job_discovery.service import DiscoveryReport, DiscoveryService
from tests.discovery_helpers import make_criteria

HTML = (Path(__file__).parent / "fixtures" / "naukri_alert.html").read_text(encoding="utf-8")
RECEIVED = datetime(2026, 9, 21, 3, 45, tzinfo=timezone.utc)
NAUKRI_AUTH = "mx.google.com; dkim=pass header.i=@naukri.com; spf=pass; dmarc=pass header.from=naukri.com"


def jobs():
    return {p.title: p for p in parse_alert(HTML, RECEIVED)}


def test_parses_every_card_and_nothing_else():
    j = jobs()
    assert list(j) == ["Technical Support Engineer", "Application Support Engineer", "Senior Solutions Engineer",
                       "Technical Support Engineer Intern"]
    tse = j["Technical Support Engineer"]
    assert (tse.company, tse.locations, tse.salary.text) == ("ExampleSoft", ["Gurugram"], "4-7 Lacs PA")
    assert tse.external_id == "200926500001" and tse.posted_at.date().isoformat() == "2026-09-20"
    assert "Experience: 1-3 years." in tse.description and tse.source == "naukri"


def test_links_lose_the_tracking_that_identifies_you():
    for p in jobs().values():
        assert "?" not in p.url and "SECRET" not in p.url and "/jd/" not in p.url
    assert jobs()["Technical Support Engineer"].url == (
        "https://www.naukri.com/job-listings-technical-support-engineer-examplesoft-gurugram-1-to-3-years-200926500001")


def test_hybrid_locations_internships_and_footer():
    j = jobs()
    app_support = j["Application Support Engineer"]
    assert app_support.locations == ["Pune", "Bengaluru"] and app_support.salary is None
    intern = j["Technical Support Engineer Intern"]
    assert intern.locations == ["Noida"]                              # from the link: the card shows a duration
    assert "Internship: 6 months duration, Unpaid." in intern.description
    assert all("Naukri app" not in loc for p in j.values() for loc in p.locations)   # footer not absorbed


@pytest.mark.parametrize("sender, auth, ok", [
    ("naukrialerts@naukri.com", NAUKRI_AUTH, True),
    ("naukrialerts@naukri.com", "spf=softfail; dkim=fail", False),          # forged "alert"
    ("alerts@naukri-jobs.example", NAUKRI_AUTH, False),                     # look-alike domain
])
def test_only_authenticated_naukri_emails_are_used(sender, auth, ok):
    assert trusted_alert(sender, auth)[0] is ok


class Inbox:
    def __init__(self, *emails):
        self.emails = {e.gmail_id: e for e in emails}
        self.queries = []

    def search(self, query, limit=20):
        self.queries.append(query)
        return list(self.emails)

    def get_with_html(self, gid):
        return self.emails[gid], HTML


def alert(gid, auth=NAUKRI_AUTH, sender="naukrialerts@naukri.com"):
    return IncomingEmail(gid, "t", sender, "New Technical Support Engineer jobs", "<m>", "", RECEIVED, ("INBOX",),
                         auth, False, "")


def run_import(factory, *emails, dry_run=False):
    discovery = DiscoveryService(factory, None, make_criteria(), now=lambda: RECEIVED)
    inbox = Inbox(*emails)
    out = NaukriAlertImporter(inbox, discovery, lookback_days=3).run(DiscoveryReport(), dry_run=dry_run)
    return out, inbox


def stored(factory):
    with session_scope(factory) as s:
        return {j.title: (j.source, j.status, j.is_active) for j in s.scalars(select(Job))}


def test_import_applies_the_same_rules_and_ignores_forgeries(session_factory):
    out, inbox = run_import(session_factory, alert("a1"), alert("a2"), alert("fake", auth="dkim=fail"))
    assert inbox.queries == ["from:naukri.com newer_than:3d"]
    assert out.emails == 2 and out.postings == 4 and len(out.untrusted) == 1     # same jobs in both alerts: once
    in_db = stored(session_factory)
    assert "Senior Solutions Engineer" not in in_db                              # seniority rule, as for any job
    assert {"Technical Support Engineer", "Application Support Engineer"} <= set(in_db)
    assert all(src == "naukri" for src, _, _ in in_db.values())


def test_dry_run_saves_nothing_and_absence_never_closes_a_job(session_factory):
    run_import(session_factory, alert("a1"), dry_run=True)
    assert stored(session_factory) == {}
    run_import(session_factory, alert("a1"))
    discovery = DiscoveryService(session_factory, None, make_criteria(), now=lambda: RECEIVED)
    discovery.ingest("Naukri alerts", "naukri", [], DiscoveryReport())                  # an alert without them
    assert all(active for _, _, active in stored(session_factory).values())


def test_role_found_later_on_the_company_board_takes_over(session_factory):
    run_import(session_factory, alert("a1"))
    gh = JobPosting(source="greenhouse", board_token="examplesoft", external_id="gh-1", company="ExampleSoft",
                    title="Technical Support Engineer", url="https://boards.greenhouse.io/examplesoft/jobs/1",
                    locations=["Gurugram, India"], description="Full posting.", posted_at=RECEIVED)
    DiscoveryService(session_factory, None, make_criteria(), now=lambda: RECEIVED).ingest(
        "ExampleSoft", "greenhouse", [gh], DiscoveryReport())
    assert stored(session_factory)["Technical Support Engineer"][0] == "greenhouse"   # now automatable


def test_apply_on_a_naukri_job_sends_the_link_and_queues_nothing(session_factory, settings):
    run_import(session_factory, alert("a1"))
    with session_scope(session_factory) as s:
        job_id = s.scalars(select(Job.id).where(Job.title == "Technical Support Engineer")).one()
    [cmd] = parse(f"APPLY JOB-{job_id:03d}").commands
    with session_scope(session_factory) as s:
        [r] = CommandExecutor(s, settings.project_root, RECEIVED).execute(cmd)
        assert r.outcome == "INFO_SENT" and "apply on Naukri yourself" in r.detail
        assert r.info["link"].startswith("https://www.naukri.com/job-listings-")
        assert s.scalars(select(ApplicationRequest)).all() == []
        assert s.get(Job, job_id).status == JobStatus.DISCOVERED
