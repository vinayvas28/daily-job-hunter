"""APPROVE command + submission records/emails (fake browser and sender, temp DB)."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import (
    Application,
    ApplicationRequest,
    ApplicationStatus,
    CommandOutcome,
    EmailMessage,
    Job,
    JobStatus,
    RequestStatus,
)
from app.services.applications import ApplicationSubmitter, SubmitOutcome, SubmitResult
from app.services.applications.browser import PrepareResult
from app.services.commands.executor import CommandExecutor
from app.services.commands.parsing import Action, Command, parse
from app.services.commands.suggest import suggest
from app.services.email import SentMessage
from app.services.profile import load_profile_file, upsert_profile
from tests.analysis_helpers import make_text_pdf
from tests.test_email_digest import add_job

NOW = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)
REVIEW_SENT = NOW - timedelta(hours=1)


@pytest.fixture
def setup(tmp_path, session_factory, settings, profile_dict, write_profile):
    profile_dict["resume_path"] = str(make_text_pdf(tmp_path / "resume.pdf"))
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    job_id = add_job(session_factory, 1, score=85, status=JobStatus.AWAITING_APPROVAL)
    with session_scope(session_factory) as s:
        req = ApplicationRequest(job_id=job_id, status=RequestStatus.REQUESTED, requested_at=NOW)
        review = EmailMessage(kind="APPLICATION_REVIEW", status="SENT", to_address="sam@example.com",
                              subject="Review", sent_at=REVIEW_SENT, created_at=REVIEW_SENT)
        s.add_all([req, review])
        s.flush()
        s.add(Application(job_id=job_id, request_id=req.id, status=ApplicationStatus.AWAITING_APPROVAL, url="u",
                          fields=[{"page": 1, "label": "First Name", "action": "FILL", "value": "Sam"}],
                          consent_items=["I agree"], submit_label="Submit application", review_email_id=review.id,
                          prepared_at=REVIEW_SENT))
    return replace(settings, authorised_email="sam@example.com", project_root=tmp_path)


def approve(factory, setup, received=NOW, n=1):
    with session_scope(factory) as s:
        [r] = CommandExecutor(s, setup.project_root, NOW, received).execute(Command(Action.APPROVE, (n,), "strict", "x"))
        return r


def app_row(factory):
    with session_scope(factory) as s:
        return s.scalars(select(Application).order_by(Application.id.desc())).first()


def job(factory):
    with session_scope(factory) as s:
        return s.get(Job, 1)


# ---- APPROVE command

def test_parser_accepts_only_the_exact_approval_command():
    [cmd] = parse("APPROVE JOB-012").commands
    assert (cmd.action, cmd.job_numbers, cmd.source) == (Action.APPROVE, (12,), "strict")
    for sentence in ("I approve JOB-012", "Please submit JOB-012", "Yes go ahead and submit JOB-012"):
        result = parse(sentence)
        assert result.commands == [] and "exact approval command" in result.unclear[0].reason
        assert suggest(result.unclear[0]) == "APPROVE JOB-012"
    [u] = parse("Don't approve JOB-012").unclear
    assert suggest(u) is None  # never suggested back as the opposite


def test_approve_after_review(session_factory, setup):
    r = approve(session_factory, setup)
    assert r.outcome == CommandOutcome.ACCEPTED
    app = app_row(session_factory)
    assert app.status == ApplicationStatus.APPROVED and app.approved_at is not None
    assert approve(session_factory, setup).outcome == CommandOutcome.DUPLICATE


def test_approval_sent_before_the_review_is_rejected(session_factory, setup):
    r = approve(session_factory, setup, received=REVIEW_SENT - timedelta(minutes=5))
    assert r.outcome == CommandOutcome.REJECTED and "before the latest review" in r.detail
    assert app_row(session_factory).status == ApplicationStatus.AWAITING_APPROVAL


@pytest.mark.parametrize("status, text", [
    (ApplicationStatus.NEEDS_INPUT, "still need your answers"),
    (ApplicationStatus.MANUAL_ACTION_REQUIRED, "submitted by you"),
])
def test_cannot_approve_unready_applications(session_factory, setup, status, text):
    with session_scope(session_factory) as s:
        s.scalars(select(Application)).one().status = status
    r = approve(session_factory, setup)
    assert r.outcome == CommandOutcome.REJECTED and text in r.detail


def test_nothing_to_approve(session_factory, setup):
    add_job(session_factory, 2, score=80)
    r = approve(session_factory, setup, n=2)
    assert r.outcome == CommandOutcome.REJECTED and "no prepared application" in r.detail


# ---- submission

class FakeBrowser:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def submit(self, url, book, approved, tag, dry_run=False, code_provider=None):
        self.calls.append((approved, dry_run))
        return self.results.pop(0)


class FakeSend:
    def __init__(self):
        self.sent = []

    def __call__(self, message):
        self.sent.append(message)
        return SentMessage("m", "t")


def outcome(kind, clicked=True, **kw):
    return SubmitResult(outcome=kind, prepared=PrepareResult(outcome="READY", url="u"), clicked=clicked, **kw)


def submitter(factory, setup, *results, send=None):
    return ApplicationSubmitter(factory, setup, FakeBrowser(*results), send, now=lambda: NOW)


def test_confirmed_submission_is_applied(session_factory, setup):
    approve(session_factory, setup)
    send = FakeSend()
    s = submitter(session_factory, setup, outcome(SubmitOutcome.CONFIRMED, confirmation="Thank you for applying!",
                                                 confirmation_number="RC-1"), send=send)
    [report] = s.run()
    assert report.status == ApplicationStatus.APPLIED
    app = app_row(session_factory)
    assert app.confirmation == "Thank you for applying!" and app.confirmation_number == "RC-1" and app.submitted_at
    assert job(session_factory).status == JobStatus.APPLIED
    with session_scope(session_factory) as sess:
        assert sess.scalars(select(ApplicationRequest)).one().status == RequestStatus.COMPLETED
    [msg] = send.sent
    assert msg["Subject"].startswith("Daily Job Hunter – Application submitted:")
    body = msg.get_body(("plain",)).get_content()
    assert "Reference: RC-1" in body and "Next steps" in body
    # The approved snapshot is what the browser verified against:
    approved, dry = s.browser.calls[0]
    assert approved.submit_label == "Submit application" and approved.consent_items == ["I agree"] and not dry


def test_unverified_is_never_applied_or_resubmitted(session_factory, setup):
    approve(session_factory, setup)
    send = FakeSend()
    [report] = submitter(session_factory, setup, outcome(SubmitOutcome.UNVERIFIED, detail="no confirmation"),
                         send=send).run()
    assert report.status == ApplicationStatus.UNVERIFIED
    assert job(session_factory).status == JobStatus.MANUAL_ACTION_REQUIRED
    assert "will NOT be resubmitted" in send.sent[0].get_body(("plain",)).get_content()
    assert submitter(session_factory, setup).run() == []  # nothing left to submit


def test_changed_form_is_requeued_for_a_fresh_review(session_factory, setup):
    approve(session_factory, setup)
    [report] = submitter(session_factory, setup, outcome(SubmitOutcome.CHANGED, clicked=False,
                                                         differences=['new field on the form: "Notice"'])).run()
    assert report.status == ApplicationStatus.SUPERSEDED
    assert job(session_factory).status == JobStatus.APPLICATION_REQUESTED  # prepare-applications picks it up again
    assert app_row(session_factory).submitted_at is None


def test_errors_before_clicking_are_retried_then_given_up(session_factory, setup):
    approve(session_factory, setup)
    failed = lambda: outcome(SubmitOutcome.FAILED, clicked=False, detail="timed out")  # noqa: E731
    for attempt in (1, 2):
        [r] = submitter(session_factory, setup, failed()).run()
        assert r.status == ApplicationStatus.APPROVED and app_row(session_factory).submit_attempts == attempt
    [r] = submitter(session_factory, setup, failed()).run()
    assert r.status == ApplicationStatus.FAILED and job(session_factory).status == JobStatus.FAILED


@pytest.mark.parametrize("kind, app_status, job_status", [
    (SubmitOutcome.REJECTED, ApplicationStatus.FAILED, JobStatus.FAILED),
    (SubmitOutcome.BLOCKED, ApplicationStatus.MANUAL_ACTION_REQUIRED, JobStatus.MANUAL_ACTION_REQUIRED),
])
def test_rejected_and_blocked(session_factory, setup, kind, app_status, job_status):
    approve(session_factory, setup)
    [r] = submitter(session_factory, setup, outcome(kind, detail="x")).run()
    assert r.status == app_status and job(session_factory).status == job_status


def test_dry_run_changes_nothing(session_factory, setup):
    approve(session_factory, setup)
    s = submitter(session_factory, setup, outcome(SubmitOutcome.DRY_RUN_OK, clicked=False))
    [r] = s.run(dry_run=True)
    assert "dry run" in r.status and s.browser.calls[0][1] is True
    assert app_row(session_factory).status == ApplicationStatus.APPROVED


def test_master_switch(session_factory, setup):
    cfg = setup.app_config.model_copy(update={"applications": setup.app_config.applications.model_copy(
        update={"submission_enabled": False})})
    with pytest.raises(ValueError, match="switched off"):
        submitter(session_factory, replace(setup, app_config=cfg)).run()


def test_already_applied_job_is_never_submitted_again(session_factory, setup):
    approve(session_factory, setup)
    with session_scope(session_factory) as s:
        s.get(Job, 1).status = JobStatus.APPLIED
    s = submitter(session_factory, setup)
    assert s.run() == [] and s.browser.calls == []
    assert app_row(session_factory).status == ApplicationStatus.SUPERSEDED
