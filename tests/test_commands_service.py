"""End-to-end command processing with a fake Gmail inbox/sender and a temp DB.

DEVELOPMENT TEST DATA ONLY: fictional messages and jobs; nothing touches Gmail.
"""
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (
    ApplicationRequest,
    CommandAction,
    EmailMessage,
    InboundMessage,
    Job,
    JobStatus,
)
from app.services.commands import IncomingEmail, ReplyProcessor
from app.services.email import GmailTemporaryError, SentMessage
from app.services.profile import load_profile_file, upsert_profile
from tests.analysis_helpers import make_text_pdf
from tests.test_email_digest import add_job

AUTH = "sam.example@gmail.com"
NOW = datetime(2026, 11, 28, 5, 0, tzinfo=timezone.utc)
QUOTED = "\n\nOn Fri, 27 Nov 2026 at 16:20, Sam <sam.example@gmail.com> wrote:\n> APPLY JOB-001\n> DETAILS JOB-002\n"


def msg(gid, text, sender=AUTH, labels=("SENT",), own=False, subject="Re: Daily Job Hunter – 3 New Opportunities"):
    return IncomingEmail(gmail_id=gid, thread_id="thread-digest", from_address=sender, subject=subject,
                         message_id_header=f"<{gid}@mail.gmail.com>", references="<digest@x>", received_at=NOW,
                         labels=labels, auth_results="", is_own_app_email=own, text=text)


class FakeInbox:
    def __init__(self, *messages):
        self.messages = {m.gmail_id: m for m in messages}
        self.queries = []

    def list_candidates(self, authorised, lookback_days, limit):
        self.queries.append((authorised, lookback_days, limit))
        return list(reversed(self.messages))  # Gmail lists newest first

    def get(self, gmail_id):
        return self.messages[gmail_id]


class FakeSend:
    def __init__(self, fail=False):
        self.fail, self.sent = fail, []

    def __call__(self, message, thread_id):
        if self.fail:
            raise GmailTemporaryError("Gmail 503")
        self.sent.append((message, thread_id))
        return SentMessage(f"reply-{len(self.sent)}", thread_id)


@pytest.fixture
def setup(tmp_path, session_factory, settings, profile_dict, write_profile):
    profile_dict["resume_path"] = str(make_text_pdf(tmp_path / "resume.pdf"))
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    for n in range(1, 5):
        add_job(session_factory, n, score=90 - n, status=JobStatus.EMAILED if n <= 3 else JobStatus.DISCOVERED)
    return replace(settings, authorised_email=AUTH)


def run(factory, settings, inbox, send=None, dry_run=False, analyzer=None):
    send = send or FakeSend()
    report = ReplyProcessor(factory, settings, inbox, send, analyzer, now=lambda: NOW).run(dry_run=dry_run)
    return report, send


def rows(factory, model):
    with session_scope(factory) as s:
        return s.scalars(select(model).order_by(model.id)).all()


def job(factory, n):
    with session_scope(factory) as s:
        return s.get(Job, n)


def test_spec_example_apply_two_jobs(session_factory, setup):
    report, send = run(session_factory, setup, FakeInbox(msg("m1", "Please apply for JOB-001 and JOB-003." + QUOTED)))
    assert report.processed == 1 and report.applications_queued == 2
    assert [r.job_id for r in rows(session_factory, ApplicationRequest)] == [1, 3]
    assert job(session_factory, 1).status == JobStatus.APPLICATION_REQUESTED
    assert job(session_factory, 1).application_requested_at is not None
    assert job(session_factory, 2).status == JobStatus.EMAILED  # quoted "DETAILS JOB-002"/"APPLY JOB-001" ignored
    # Audit trail
    [inbound] = rows(session_factory, InboundMessage)
    assert inbound.status == "PROCESSED" and inbound.verification == "sent from this Gmail account"
    assert [(a.command, a.job_ref, a.outcome) for a in rows(session_factory, CommandAction)] == [
        ("APPLY", "JOB-001", "ACCEPTED"), ("APPLY", "JOB-003", "ACCEPTED")]
    # Reply: same thread, threaded headers, explains next steps
    [(reply, thread_id)] = send.sent
    assert thread_id == "thread-digest" and reply["In-Reply-To"] == "<m1@mail.gmail.com>"
    assert reply["To"] == AUTH and reply["Subject"].startswith("Re: Daily Job Hunter")
    body = reply.get_body(("plain",)).get_content()
    assert "application request queued" in body and "I won't guess" in body
    assert rows(session_factory, EmailMessage)[-1].kind == "COMMAND_REPLY"


def test_duplicate_requests_are_not_requeued(session_factory, setup):
    run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001")))
    report, send = run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001"), msg("m2", "APPLY JOB-001, JOB-001")))
    assert report.skipped_known == 1  # m1 is never processed twice
    assert len(rows(session_factory, ApplicationRequest)) == 1
    assert [a.outcome for a in rows(session_factory, CommandAction)][-1] == "DUPLICATE"
    assert "already application requested" in send.sent[0][0].get_body(("plain",)).get_content()


def test_validation_against_database(session_factory, setup):
    with session_scope(session_factory) as s:
        s.get(Job, 4).is_active = False
    run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-099\nAPPLY JOB-004")))
    outcomes = [(a.job_ref, a.outcome, a.detail) for a in rows(session_factory, CommandAction)]
    assert outcomes[0][:2] == ("JOB-099", "REJECTED") and "doesn't exist" in outcomes[0][2]
    assert outcomes[1][:2] == ("JOB-004", "REJECTED") and "no longer listed" in outcomes[1][2]
    assert rows(session_factory, ApplicationRequest) == []


def test_ambiguous_instruction_is_not_executed(session_factory, setup):
    report, send = run(session_factory, setup, FakeInbox(msg("m1", "Should I apply for JOB-002?")))
    assert report.applications_queued == 0 and rows(session_factory, ApplicationRequest) == []
    [action] = rows(session_factory, CommandAction)
    assert action.outcome == "NEEDS_CLARIFICATION"
    body = send.sent[0][0].get_body(("plain",)).get_content()
    assert "reply with exactly: APPLY JOB-002" in body


def test_unauthorised_sender_is_logged_and_ignored_without_reply(session_factory, setup):
    report, send = run(session_factory, setup, FakeInbox(
        msg("m1", "APPLY JOB-001", sender="attacker@evil.test", labels=("INBOX",)),
        msg("m2", "APPLY JOB-002", labels=("INBOX",)),  # forged From: not SENT, no DMARC
    ))
    assert report.unauthorised == 2 and send.sent == []
    assert [r.status for r in rows(session_factory, InboundMessage)] == ["UNAUTHORISED", "UNAUTHORISED"]
    assert rows(session_factory, ApplicationRequest) == []


def test_own_app_emails_and_chit_chat(session_factory, setup):
    report, send = run(session_factory, setup, FakeInbox(
        msg("digest", "REPLY TO THIS EMAIL ...\n  APPLY JOB-001", own=True), msg("m2", "Thanks!" + QUOTED)))
    assert report.skipped_known == 1 and report.no_command == 1 and send.sent == []
    assert [r.status for r in rows(session_factory, InboundMessage)] == ["NO_COMMAND"]


def test_details_and_requirements_and_help(session_factory, setup):
    _, send = run(session_factory, setup, FakeInbox(msg("m1", "DETAILS JOB-002\nSHOW REQUIREMENTS JOB-001\nHELP\nUPDATE PROFILE")))
    body = send.sent[0][0].get_body(("plain",)).get_content()
    assert "Match score 88/100" in body                      # DETAILS from stored analysis
    assert "MISSING  Linux (required)" in body               # SHOW REQUIREMENTS from evidence
    assert "APPLY JOB-001, JOB-003" in body                  # HELP / command list
    assert "profile.yaml" in body                            # UPDATE PROFILE instructions
    assert all(a.outcome == "INFO_SENT" for a in rows(session_factory, CommandAction))


def test_reply_failure_keeps_decisions_and_retries_reply_only(session_factory, setup):
    report, _ = run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001")), send=FakeSend(fail=True))
    assert report.reply_failed == 1
    assert rows(session_factory, InboundMessage)[0].status == "REPLY_FAILED"
    assert len(rows(session_factory, ApplicationRequest)) == 1  # the decision stands
    report, send = run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001")))
    assert report.replies_retried == 1 and report.skipped_known == 1
    assert rows(session_factory, InboundMessage)[0].status == "PROCESSED"
    assert len(rows(session_factory, ApplicationRequest)) == 1 and len(send.sent) == 1


def test_dry_run_changes_nothing(session_factory, setup):
    report, send = run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001")), dry_run=True)
    assert report.messages[0]["results"] == [("APPLY", 1, "ACCEPTED")]
    assert send.sent == [] and rows(session_factory, InboundMessage) == []
    assert rows(session_factory, ApplicationRequest) == [] and job(session_factory, 1).status == JobStatus.EMAILED


def test_one_bad_message_does_not_stop_the_rest(session_factory, setup, monkeypatch):
    import app.services.commands.service as svc

    real = svc.strip_quoted
    monkeypatch.setattr(svc, "strip_quoted", lambda t: (_ for _ in ()).throw(ValueError("boom")) if "BOOM" in t else real(t))
    report, _ = run(session_factory, setup, FakeInbox(msg("m1", "BOOM"), msg("m2", "APPLY JOB-001")))
    assert report.errors == 1 and report.processed == 1
    assert {r.status for r in rows(session_factory, InboundMessage)} == {"ERROR", "PROCESSED"}


def test_requires_authorised_email(session_factory, settings):
    from app.services.email import GmailError

    with pytest.raises(GmailError, match="AUTHORISED_EMAIL"):
        ReplyProcessor(session_factory, settings, FakeInbox(), FakeSend()).run()


def test_inbox_query_is_narrow(session_factory, setup):
    inbox = FakeInbox()
    run(session_factory, setup, inbox)
    assert inbox.queries == [(AUTH, 7, 25)]


def test_real_gmail_query_string():
    from app.services.commands.inbox import GmailInbox

    class Svc:
        def users(self): return self
        def messages(self): return self
        def list(self, **kw):
            self.kw = kw
            return self
        def execute(self, num_retries=0): return {"messages": [{"id": "a"}]}

    svc = Svc()
    assert GmailInbox(svc).list_candidates(AUTH, 7, 25) == ["a"]
    assert svc.kw["q"] == f"from:{AUTH} to:me newer_than:7d" and svc.kw["includeSpamTrash"] is False


def test_command_notes_are_recorded_without_waiting_on_the_lock(session_factory, setup):
    """The note must not be written while this message's own transaction holds the write lock: on SQLite that
    waited 5 s (busy_timeout) per command and then lost the event."""
    import time

    from sqlalchemy import select as _select

    from app.models import ActivityEvent, record_execution

    started = time.monotonic()
    with record_execution(session_factory, "process_replies"):
        run(session_factory, setup, FakeInbox(msg("m1", "APPLY JOB-001")))
    took = time.monotonic() - started
    with session_scope(session_factory) as s:
        notes = [e.message for e in s.scalars(_select(ActivityEvent).where(ActivityEvent.kind == "command"))]
    assert notes == ["Emailed command: APPLY JOB-001 → accepted"]
    assert took < 3
