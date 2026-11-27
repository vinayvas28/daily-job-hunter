"""END-TO-END: the whole product, the way it is used, with only the network edges faked.

  job boards (fixture HTTP) -> discovery -> verified scoring -> daily email -> you reply APPLY
  -> real Chromium fills a LOCAL DEMO FORM, stops before Submit -> review email -> you reply APPROVE
  -> re-fill + compare + submit once -> confirmation seen -> APPLIED -> result email -> monitoring
  -> audit trail and dashboard show the whole story.

Fictional data only; no Gmail, no real websites. A controllable clock orders the events.
"""
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Application, Job, JobEvent, JobStatus
from app.services.ai_analysis.service import AnalysisService, build_candidate_context
from app.services.applications import ApplicationBrowser, ApplicationPreparer, ApplicationSubmitter
from app.services.commands import IncomingEmail, ReplyProcessor
from app.services.email import SentMessage
from app.services.email.digest import DailyDigestService
from app.services.job_discovery.service import DiscoveryService
from app.services.profile import get_profile, load_profile_file, upsert_profile
from app.services.tracking import ApplicationMonitor, job_history
from tests.analysis_helpers import make_text_pdf
from tests.discovery_helpers import BOARDS, FIXED_NOW, fixture_http, make_criteria
from tests.test_applications_browser import FORMS, HAVE_BROWSER

pytestmark = pytest.mark.skipif(not HAVE_BROWSER, reason="Playwright Chromium not installed")
ME = "sam.example@gmail.com"


class Clock:
    def __init__(self):
        self.t = FIXED_NOW

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class Outbox:
    """Fake Gmail sender for every kind of email (digest, replies, reviews, results)."""

    def __init__(self):
        self.sent = []

    def __call__(self, message, thread_id=None):
        self.sent.append(message)
        return SentMessage(f"m{len(self.sent)}", thread_id or f"t{len(self.sent)}")

    def subjects(self):
        return [m["Subject"] for m in self.sent]


class Inbox:
    """Fake Gmail inbox holding the replies you send from your own account."""

    def __init__(self):
        self.messages = {}

    def reply(self, text, at):
        gid = f"r{len(self.messages) + 1}"
        self.messages[gid] = IncomingEmail(gid, "thread", ME, "Re: Daily Job Hunter", f"<{gid}@x>", "", at,
                                           ("SENT",), "", False, text)

    def list_candidates(self, authorised, lookback_days, limit):
        return list(reversed(self.messages))

    def get(self, gid):
        return self.messages[gid]

    def search(self, query, limit=20):
        return []


def test_the_whole_journey(tmp_path, session_factory, settings, profile_dict, write_profile, monkeypatch):
    clock, outbox, inbox = Clock(), Outbox(), Inbox()
    answers = tmp_path / "answers.yaml"
    answers.write_text("salary_expectation: '600000'\nwork_authorization_india: 'Yes'\nrequires_sponsorship: 'No'\n",
                       encoding="utf-8")
    cfg = settings.app_config.model_copy(update={
        "shortlist": settings.app_config.shortlist.model_copy(update={"min_score": 0}),
        "applications": settings.app_config.applications.model_copy(update={"answers_file": str(answers)}),
    })
    s = replace(settings, authorised_email=ME, app_config=cfg)
    profile_dict["resume_path"] = str(make_text_pdf(tmp_path / "resume.pdf"))
    with session_scope(session_factory) as db:
        upsert_profile(db, load_profile_file(write_profile(profile_dict)))

    # 1. 09:00 - discovery over the (fixture) job boards
    report = DiscoveryService(session_factory, fixture_http(), make_criteria(), now=clock).run(list(BOARDS.values()))
    assert sum(b.new for b in report.boards) >= 3

    # 2. verified scoring (Python only, as scheduled by default)
    with session_scope(session_factory) as db:
        candidate = build_candidate_context(get_profile(db), s.project_root, cfg.analysis)
    assert AnalysisService(session_factory, None, cfg.analysis).run(candidate).analysed >= 3

    # 3. the daily email
    digest = DailyDigestService(session_factory, s, connect_sender=lambda: outbox, now=clock).run()
    assert digest.sent and digest.public_ids
    job_ref, job_id = digest.public_ids[0], digest.job_ids[0]
    assert "New" in outbox.subjects()[-1]

    # The job's application form is a local demo form (no real website is ever contacted).
    monkeypatch.setattr("app.services.applications.service.form_url", lambda job: (FORMS / "single_page.html").as_uri())
    browser = ApplicationBrowser(headless=True, timeout_seconds=15, screenshot_dir=tmp_path / "shots",
                                 submit_wait_seconds=10)

    # 4. you reply APPLY
    clock.advance(minutes=30)
    inbox.reply(f"APPLY {job_ref}", clock())
    ReplyProcessor(session_factory, s, inbox, outbox, None, now=clock).run()
    with session_scope(session_factory) as db:
        assert db.get(Job, job_id).status == JobStatus.APPLICATION_REQUESTED

    # 5. preparation: filled, stopped before Submit, review emailed
    clock.advance(minutes=15)
    [prepared] = ApplicationPreparer(session_factory, s, browser, outbox, now=clock).run()
    assert prepared.status == "AWAITING_APPROVAL", prepared
    assert "Review application" in outbox.subjects()[-1]
    review_body = outbox.sent[-1].get_body(("plain",)).get_content()
    assert f"APPROVE {job_ref}" in review_body and "600000" in review_body

    # 6. you reply APPROVE (after reading the review)
    clock.advance(minutes=10)
    inbox.reply(f"APPROVE {job_ref}", clock())
    ReplyProcessor(session_factory, s, inbox, outbox, None, now=clock).run()
    with session_scope(session_factory) as db:
        assert db.scalars(select(Application.status).where(Application.job_id == job_id)).all()[-1] == "APPROVED"

    # 7. submission: re-filled, compared, submitted once, confirmation verified
    clock.advance(minutes=5)
    [submitted] = ApplicationSubmitter(session_factory, s, browser, outbox, now=clock).run()
    assert submitted.outcome == "CONFIRMED" and submitted.status == "APPLIED"
    result_mail = outbox.sent[-1]
    assert result_mail["Subject"].startswith("Daily Job Hunter – Application submitted")
    assert "Thank you for applying" in result_mail.get_body(("plain",)).get_content()

    # 8. monitoring afterwards changes nothing that is already verified
    monitor = ApplicationMonitor(session_factory, s, inbox, outbox, now=clock).run()
    assert monitor.confirmed == [] and monitor.requeued == [] and monitor.interrupted_submissions == []

    # 9. the full, explainable history
    with session_scope(session_factory) as db:
        h = job_history(db, job_id)
        assert h.job.status == JobStatus.APPLIED and h.submitted_at is not None
        assert "Thank you for applying" in h.confirmation
        job_path = [e.to_status for e in h.events if e.entity == "job"]
        assert job_path == ["DISCOVERED", "SHORTLISTED", "EMAILED", "APPLICATION_REQUESTED", "IN_PROGRESS",
                            "AWAITING_APPROVAL", "APPLIED"]
        app_path = [e.to_status for e in h.events if e.entity == "application"]
        assert app_path == ["AWAITING_APPROVAL", "APPROVED", "SUBMITTING", "APPLIED"]
        reasons = {e.to_status: e.reason for e in h.events if e.entity == "application"}
        assert "APPROVE by email" in reasons["APPROVED"] and "page confirmed" in reasons["APPLIED"]
        assert db.scalar(select(JobEvent.id).where(JobEvent.to_status == "APPLIED", JobEvent.job_id != job_id)) is None

    # 10. never twice: a second submission run finds nothing to do
    assert ApplicationSubmitter(session_factory, s, browser, outbox, now=clock).run() == []
