"""Phase 7: monitoring, employer confirmations, recovery, outbox, manual records, history."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (
    Application,
    ApplicationRequest,
    ApplicationStatus,
    EmailMessage,
    ExecutionLog,
    Job,
    JobEvent,
    JobStatus,
    RequestStatus,
)
from app.services.commands.inbox import IncomingEmail
from app.services.email import GmailError, SentMessage
from app.services.email.compose import build_message
from app.services.tracking import (
    ApplicationMonitor,
    Outbox,
    Waiting,
    job_history,
    match_confirmation,
    outbox_sender,
    record_manual_application,
    retry_outbox,
)
from tests.test_email_digest import add_job

NOW = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
SUBMITTED = NOW - timedelta(hours=3)
ME = "sam@example.com"
GH_AUTH = "mx.google.com; dkim=pass header.i=@greenhouse-mail.io; spf=pass; dmarc=pass header.from=greenhouse-mail.io"


def mail(subject="Thank you for applying to Company 1", text="We have received your application for Support "
         "Engineer 1 at Company 1.", sender="no-reply@us.greenhouse-mail.io", received=NOW - timedelta(hours=1),
         auth=GH_AUTH, labels=("INBOX",), own=False, gid="g1"):
    return IncomingEmail(gid, "t", sender, subject, "<m>", "", received, labels, auth, own, text)


W = Waiting(1, 1, "JOB-001", "Company 1", "Support Engineer 1", "company1", "https://x.test/1", SUBMITTED)


# ---------------------------------------------------------------- matching rules

def test_a_genuine_ats_confirmation_matches():
    ok, why = match_confirmation(mail(), W, ME)
    assert ok and "Thank you for applying" in why


@pytest.mark.parametrize("change, reason", [
    (dict(received=SUBMITTED - timedelta(minutes=1)), "before the submission"),
    (dict(sender="jobs@random-recruiter.com"), "neither the company's"),
    (dict(auth="mx.google.com; dkim=fail; spf=softfail"), "could not authenticate"),
    (dict(subject="Thank you for applying", text="We received your application."), "doesn't name the company"),
    (dict(subject="Company 1 newsletter", text="Company 1 is hiring! Apply now."), "doesn't say the application"),
    (dict(sender=ME, labels=("SENT",)), "sent by you"),
    (dict(own=True), "sent by you"),
])
def test_anything_less_than_reliable_evidence_is_rejected(change, reason):
    ok, why = match_confirmation(mail(**change), W, ME)
    assert not ok and reason in why


def test_company_domain_sender_is_accepted():
    ok, _ = match_confirmation(mail(sender="careers@company1.com",
                                    auth="dkim=pass header.i=@company1.com; dmarc=pass"), W, ME)
    assert ok


def test_two_waiting_applications_at_one_company_need_the_title():
    ok, why = match_confirmation(mail(text="We have received your application at Company 1."), W, ME,
                                 same_company_waiting=2)
    assert not ok and "doesn't name this job" in why
    assert match_confirmation(mail(), W, ME, same_company_waiting=2)[0]  # names "Support Engineer 1"


# ---------------------------------------------------------------- monitor

@pytest.fixture
def cfg(settings, tmp_path):
    return replace(settings, authorised_email=ME, project_root=tmp_path)


def unverified_app(factory, n=1, submitted=SUBMITTED):
    add_job(factory, n, score=80, status=JobStatus.MANUAL_ACTION_REQUIRED)
    with session_scope(factory) as s:
        req = ApplicationRequest(job_id=n, status=RequestStatus.REQUESTED, requested_at=submitted)
        s.add(req)
        s.flush()
        s.add(Application(job_id=n, request_id=req.id, status=ApplicationStatus.UNVERIFIED, url="u", attempt=1,
                          submitted_at=submitted, error="no confirmation"))


class FakeInbox:
    def __init__(self, *emails):
        self.emails = {e.gmail_id: e for e in emails}
        self.queries = []

    def search(self, query, limit=20):
        self.queries.append(query)
        return list(self.emails)

    def get(self, gid):
        return self.emails[gid]


class FakeSend:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def __call__(self, message):
        if self.fail:
            raise GmailError("network down")
        self.sent.append(message)
        return SentMessage("m", "t")


def statuses(factory, n=1):
    with session_scope(factory) as s:
        app = s.scalars(select(Application).where(Application.job_id == n)).one()
        return app.status, s.get(Job, n).status, app


def test_employer_email_turns_unverified_into_applied(session_factory, cfg):
    unverified_app(session_factory)
    inbox, send = FakeInbox(mail()), FakeSend()
    report = ApplicationMonitor(session_factory, cfg, inbox, send, now=lambda: NOW).run()
    assert report.confirmed == ["JOB-001"]
    app_status, job_status, app = statuses(session_factory)
    assert (app_status, job_status) == ("APPLIED", "APPLIED") and app.confirmation.startswith("Employer email")
    assert inbox.queries == [f'"Company 1" after:{int(SUBMITTED.timestamp())} -from:me']  # narrow search only
    body = send.sent[0].get_body(("plain",)).get_content()
    assert "The employer's email confirmed your application" in body
    with session_scope(session_factory) as s:
        assert s.scalars(select(ApplicationRequest)).one().status == RequestStatus.COMPLETED
        ev = s.scalars(select(JobEvent).where(JobEvent.to_status == "APPLIED", JobEvent.entity == "job")).one()
        assert "employer's email" in ev.reason


def test_no_reliable_email_keeps_it_unverified(session_factory, cfg):
    unverified_app(session_factory)
    report = ApplicationMonitor(session_factory, cfg, FakeInbox(mail(auth="dkim=fail")), FakeSend(),
                                now=lambda: NOW).run()
    assert report.still_unverified == ["JOB-001"] and statuses(session_factory)[0] == "UNVERIFIED"


def test_reading_employer_mail_can_be_switched_off(session_factory, cfg):
    unverified_app(session_factory)
    t = cfg.app_config.tracking.model_copy(update={"read_employer_emails": False})
    off = replace(cfg, app_config=cfg.app_config.model_copy(update={"tracking": t}))
    inbox = FakeInbox(mail())
    report = ApplicationMonitor(session_factory, off, inbox, FakeSend(), now=lambda: NOW).run()
    assert inbox.queries == [] and "switched off" in report.skipped[0]


def test_interrupted_submission_becomes_unverified_never_retried(session_factory, cfg):
    add_job(session_factory, 1, score=80, status=JobStatus.AWAITING_APPROVAL)
    with session_scope(session_factory) as s:
        s.add(Application(job_id=1, status=ApplicationStatus.SUBMITTING, url="u", attempt=1))
    with session_scope(session_factory) as s:  # make the last change look 3 hours old
        for e in s.scalars(select(JobEvent)):
            e.at = NOW - timedelta(hours=3)
    report = ApplicationMonitor(session_factory, cfg, now=lambda: NOW).run()
    assert report.interrupted_submissions == ["JOB-001"]
    assert statuses(session_factory)[:2] == ("UNVERIFIED", "MANUAL_ACTION_REQUIRED")


def test_recent_submission_is_left_alone(session_factory, cfg):
    add_job(session_factory, 1, score=80, status=JobStatus.AWAITING_APPROVAL)
    with session_scope(session_factory) as s:
        s.add(Application(job_id=1, status=ApplicationStatus.SUBMITTING, url="u", attempt=1))
    with session_scope(session_factory) as s:
        for e in s.scalars(select(JobEvent)):
            e.at = NOW - timedelta(minutes=5)
    assert ApplicationMonitor(session_factory, cfg, now=lambda: NOW).run().interrupted_submissions == []


def test_interrupted_preparation_is_requeued_but_needs_input_is_not(session_factory, cfg):
    add_job(session_factory, 1, score=80, status=JobStatus.IN_PROGRESS)                # crashed mid-preparation
    add_job(session_factory, 2, score=80, status=JobStatus.IN_PROGRESS)                # waiting for your answers
    with session_scope(session_factory) as s:
        s.add(Application(job_id=2, status=ApplicationStatus.NEEDS_INPUT, url="u", attempt=1))
        for e in s.scalars(select(JobEvent)):
            e.at = NOW - timedelta(hours=5)
    report = ApplicationMonitor(session_factory, cfg, now=lambda: NOW).run()
    assert report.requeued == ["JOB-001"]
    with session_scope(session_factory) as s:
        assert (s.get(Job, 1).status, s.get(Job, 2).status) == ("APPLICATION_REQUESTED", "IN_PROGRESS")


def test_crashed_task_runs_are_closed(session_factory, cfg):
    with session_scope(session_factory) as s:
        s.add_all([ExecutionLog(task_name="old", status="RUNNING", started_at=NOW - timedelta(hours=10)),
                   ExecutionLog(task_name="new", status="RUNNING", started_at=NOW - timedelta(minutes=10))])
    assert ApplicationMonitor(session_factory, cfg, now=lambda: NOW).run().stale_tasks == 1
    with session_scope(session_factory) as s:
        assert [r.status for r in s.scalars(select(ExecutionLog).order_by(ExecutionLog.id))] == ["FAILED", "RUNNING"]


# ---------------------------------------------------------------- outbox

def test_failed_notification_is_kept_and_resent(session_factory, tmp_path):
    box = Outbox(tmp_path / "outbox", max_attempts=2)
    msg = build_message(ME, "Daily Job Hunter – Application submitted", "body", None)
    with pytest.raises(GmailError, match="queued for retry"):
        outbox_sender(FakeSend(fail=True), box, "result")(msg)
    [name] = box.pending()
    with session_scope(session_factory) as s:
        s.add(EmailMessage(kind="APPLICATION_RESULT", status="FAILED", to_address=ME, subject="x",
                           error=f"network down (queued for retry: {name})", created_at=NOW))
    send = FakeSend()
    report = retry_outbox(box, send, session_factory, now=lambda: NOW)
    assert report.sent == 1 and box.pending() == []
    assert send.sent[0]["Subject"] == "Daily Job Hunter – Application submitted"
    with session_scope(session_factory) as s:
        assert s.scalars(select(EmailMessage)).one().status == "SENT"


def test_outbox_gives_up_after_max_attempts(session_factory, tmp_path):
    box = Outbox(tmp_path / "outbox", max_attempts=2)
    box.save(build_message(ME, "s", "b", None), "result")
    assert retry_outbox(box, FakeSend(fail=True), session_factory).still_failing == 1
    report = retry_outbox(box, FakeSend(fail=True), session_factory)
    assert len(report.given_up) == 1 and box.pending() == [] and len(box.given_up()) == 1


# ---------------------------------------------------------------- manual record + history

def test_manual_application_needs_evidence_and_is_attributed(session_factory):
    unverified_app(session_factory)
    with session_scope(session_factory) as s, pytest.raises(ValueError, match="evidence"):
        record_manual_application(s, 1, "yes", NOW)
    with session_scope(session_factory) as s:
        record_manual_application(s, 1, "Zscaler confirmation email, 28 Nov", NOW, "R-1")
    app_status, job_status, app = statuses(session_factory)
    assert (app_status, job_status) == ("APPLIED", "APPLIED") and app.confirmation_number == "R-1"
    assert app.confirmation == "Recorded by you: Zscaler confirmation email, 28 Nov"
    with session_scope(session_factory) as s, pytest.raises(ValueError, match="already"):
        record_manual_application(s, 1, "again and again", NOW)


def test_manual_record_refused_while_a_submission_is_pending(session_factory):
    add_job(session_factory, 1, score=80, status=JobStatus.AWAITING_APPROVAL)
    with session_scope(session_factory) as s:
        s.add(Application(job_id=1, status=ApplicationStatus.APPROVED, url="u", attempt=1))
    with session_scope(session_factory) as s, pytest.raises(ValueError, match="pending"):
        record_manual_application(s, 1, "I applied on the website", NOW)


def test_history_collects_module_h_fields(session_factory):
    unverified_app(session_factory)
    with session_scope(session_factory) as s:
        h = job_history(s, 1)
        assert h.submitted_at is not None and h.latest.status == "UNVERIFIED" and h.error == "no confirmation"
        assert [e.to_status for e in h.events][:1] == ["MANUAL_ACTION_REQUIRED"]
        assert job_history(s, 99) is None


# ---------------------------------------------------------------- STATUS email command

def test_status_command_replies_with_history(session_factory, settings):
    from app.services.commands.executor import HELP_LINES, CommandExecutor
    from app.services.commands.parsing import Action, parse
    from app.services.email.compose import render

    unverified_app(session_factory)
    [cmd] = parse("STATUS JOB-001").commands
    assert cmd.action == Action.STATUS
    assert parse("What's the status of JOB-001?").unclear[0].likely_action == Action.STATUS
    with session_scope(session_factory) as s:
        [r] = CommandExecutor(s, settings.project_root, NOW).execute(cmd)
        assert r.outcome == "INFO_SENT" and r.detail == "JOB-001: manual action required"
        html, text = render("command_reply", "Asia/Kolkata", results=[r], any_apply_accepted=False,
                            missing_profile=[], help_lines=HELP_LINES)
    assert "Submitted:" in text and "Attempts: 1 (latest: UNVERIFIED)" in text
    assert "Last problem: no confirmation" in text and "Recent changes:" in text
    assert "STATUS JOB-012" in text  # listed in HELP
