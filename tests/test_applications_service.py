"""Preparing queued applications: records, statuses and review emails (fake browser and sender)."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Application, ApplicationRequest, EmailMessage, Job, JobStatus, RequestStatus
from app.services.applications import ApplicationPreparer, form_url
from app.services.applications.blockers import Blocker
from app.services.applications.browser import FilledField, Outcome, PrepareResult
from app.services.email import SentMessage
from app.services.profile import load_profile_file, upsert_profile
from tests.analysis_helpers import make_text_pdf
from tests.test_email_digest import add_job

NOW = datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)


class FakeBrowser:
    def __init__(self, result):
        self.result, self.calls = result, []

    def prepare(self, url, book, tag):
        self.calls.append((url, tag, book))
        return self.result


class FakeSend:
    def __init__(self):
        self.sent = []

    def __call__(self, message):
        self.sent.append(message)
        return SentMessage("m1", "t1")


def result(outcome=Outcome.READY, tmp_path=None, **kw):
    shots = []
    if tmp_path:
        for i in (1, 2, 3):
            p = tmp_path / f"shot{i}.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nfake")
            shots.append(str(p))
    base = dict(outcome=outcome, url="https://x.test/form", final_url="https://x.test/form", pages=1,
                screenshots=shots, submit_label="Submit application", fields=[
                    FilledField(1, "First Name", "FILL", "Sam", "Sam", "profile", True),
                    FilledField(1, "Resume/CV", "UPLOAD", "C:/r.pdf", "resume.pdf", "resume file", True),
                    FilledField(1, "Expected salary", "NEEDS_INPUT" if outcome == Outcome.NEEDS_INPUT else "FILL",
                                None if outcome == Outcome.NEEDS_INPUT else "6 LPA",
                                "" if outcome == Outcome.NEEDS_INPUT else "6 LPA", "your answers", True,
                                "only you can answer this: add it to data/private/answers.yaml (salary_expectation)"
                                if outcome == Outcome.NEEDS_INPUT else ""),
                    FilledField(1, "I agree to the Privacy Policy", "CONSENT_ON_APPROVAL", None, "", "", True,
                                "legal declaration"),
                    FilledField(1, "Gender", "LEAVE_BLANK", None, "", "", False, "voluntary: left blank"),
                ])
    base.update(kw)
    return PrepareResult(**base)


@pytest.fixture
def setup(tmp_path, session_factory, settings, profile_dict, write_profile):
    profile_dict["resume_path"] = str(make_text_pdf(tmp_path / "resume.pdf"))
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    job_id = add_job(session_factory, 1, score=85, status=JobStatus.APPLICATION_REQUESTED)
    with session_scope(session_factory) as s:
        s.add(ApplicationRequest(job_id=job_id, status=RequestStatus.REQUESTED, requested_at=NOW))
    s2 = replace(settings, authorised_email="sam@example.com", project_root=tmp_path)
    return s2


def run(factory, settings, browser, send=None, job_ids=None):
    return ApplicationPreparer(factory, settings, browser, send, now=lambda: NOW).run(job_ids)


def rows(factory, model):
    with session_scope(factory) as s:
        return s.scalars(select(model).order_by(model.id)).all()


def job_status(factory, n=1):
    with session_scope(factory) as s:
        return s.get(Job, n).status


def test_ready_form_awaits_approval_and_is_emailed(session_factory, setup, tmp_path):
    browser, send = FakeBrowser(result(tmp_path=tmp_path)), FakeSend()
    [report] = run(session_factory, setup, browser, send)
    assert report.status == "AWAITING_APPROVAL" and report.filled == 3 and report.emailed
    assert job_status(session_factory) == JobStatus.AWAITING_APPROVAL
    [app] = rows(session_factory, Application)
    assert app.consent_items == ["I agree to the Privacy Policy"] and app.attempt == 1
    assert [f["label"] for f in app.fields][:2] == ["First Name", "Resume/CV"]
    [msg] = send.sent
    assert msg["Subject"].startswith("Daily Job Hunter – Review application:")
    body = msg.get_body(("plain",)).get_content()
    assert "WAS NOT SUBMITTED" in body and "First Name: Sam   [profile]" in body
    assert "NOT ticked" in body and "I agree to the Privacy Policy" in body
    attachments = [p.get_filename() for p in msg.iter_attachments()]
    assert attachments == ["shot1.png", "shot3.png"]  # first + last page, capped at 2
    assert rows(session_factory, EmailMessage)[-1].kind == "APPLICATION_REVIEW"
    # The browser was given the answer book and a per-attempt screenshot tag
    assert browser.calls[0][1] == "JOB-001-attempt1"


def test_needs_input_keeps_job_in_progress_and_asks(session_factory, setup):
    send = FakeSend()
    [report] = run(session_factory, setup, FakeBrowser(result(Outcome.NEEDS_INPUT)), send)
    assert report.status == "NEEDS_INPUT" and report.needs_input == ["Expected salary"]
    assert job_status(session_factory) == JobStatus.IN_PROGRESS
    body = send.sent[0].get_body(("plain",)).get_content()
    assert "Expected salary: only you can answer this" in body and "Nothing was guessed" in body


def test_needs_input_is_retried_after_answers_file_changes(session_factory, setup):
    run(session_factory, setup, FakeBrowser(result(Outcome.NEEDS_INPUT)))
    assert run(session_factory, setup, FakeBrowser(result())) == []   # unchanged answers: not retried
    answers = setup.project_root / setup.app_config.applications.answers_file
    answers.parent.mkdir(parents=True, exist_ok=True)
    answers.write_text("salary_expectation: 6 LPA\n", encoding="utf-8")
    import os

    later = NOW.timestamp() + 60  # the test clock is fixed: date the edit after the last attempt
    os.utime(answers, (later, later))
    [report] = run(session_factory, setup, FakeBrowser(result()))
    assert report.status == "AWAITING_APPROVAL"
    assert [a.attempt for a in rows(session_factory, Application)] == [1, 2]


@pytest.mark.parametrize("outcome, kwargs, app_status, job_st, subject", [
    (Outcome.BLOCKED, {"blocker": Blocker("captcha", "The page shows a CAPTCHA")},
     "MANUAL_ACTION_REQUIRED", JobStatus.MANUAL_ACTION_REQUIRED, "Please apply manually"),
    (Outcome.NO_FORM, {}, "MANUAL_ACTION_REQUIRED", JobStatus.MANUAL_ACTION_REQUIRED, "Please apply manually"),
    (Outcome.FAILED, {"error": "timed out"}, "FAILED", JobStatus.FAILED, "Could not prepare"),
])
def test_unpreparable_outcomes(session_factory, setup, outcome, kwargs, app_status, job_st, subject):
    send = FakeSend()
    [report] = run(session_factory, setup, FakeBrowser(result(outcome, fields=[], **kwargs)), send)
    assert report.status == app_status and job_status(session_factory) == job_st
    assert subject in send.sent[0]["Subject"]
    # Manual link = the hosted Greenhouse form for this job (fixture jobs are Greenhouse, board "x", id "e1")
    assert "https://job-boards.greenhouse.io/x/jobs/e1" in send.sent[0].get_body(("plain",)).get_content()


def test_only_queued_requests_are_prepared(session_factory, setup):
    add_job(session_factory, 2, score=80)  # no APPLY request
    assert len(run(session_factory, setup, FakeBrowser(result()))) == 1
    assert run(session_factory, setup, FakeBrowser(result()), job_ids=[2]) == []


def test_no_email_mode(session_factory, setup):
    [report] = run(session_factory, setup, FakeBrowser(result()))
    assert not report.emailed and rows(session_factory, EmailMessage) == []


def test_form_url_prefers_greenhouse_hosted_form():
    gh = Job(source="greenhouse", board_token="zscaler", external_id="5261002007", url="https://careers.x.test/job?gh_jid=1")
    assert form_url(gh) == "https://job-boards.greenhouse.io/zscaler/jobs/5261002007"
    lever = Job(source="lever", board_token="x", external_id="abc", url="https://jobs.lever.co/x/abc",
                apply_url="https://jobs.lever.co/x/abc/apply")
    assert form_url(lever) == "https://jobs.lever.co/x/abc/apply"


def test_attachments_must_be_png(tmp_path):
    from app.services.email import build_message

    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"%PDF")
    with pytest.raises(ValueError, match="PNG"):
        build_message("a@b.co", "s", "t", attachments=[bad])
