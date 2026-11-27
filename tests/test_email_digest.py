"""Shortlisting (Module D) and the daily digest (rendering, sending, delivery records).

DEVELOPMENT TEST DATA ONLY: fictional jobs/analyses; the Gmail sender is faked.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from app.cli import Context, cli
from app.db import session_scope
from app.models import AnalysisEvidence, EmailMessage, Job, JobAnalysis, JobStatus
from app.services.email import DailyDigestService, GmailAuthError, GmailTemporaryError, SentMessage
from app.services.email.compose import render
from app.services.email.digest import COMMANDS, digest_subject
from app.services.shortlist import select_shortlist
from app.template_filters import make_localtime

NOW = datetime(2026, 11, 28, 3, 30, tzinfo=timezone.utc)  # 09:00 IST
LOCALTIME = make_localtime("Asia/Kolkata")


def add_job(factory, n, score=None, status=JobStatus.DISCOVERED, active=True, emailed=False, posted_days_ago=1,
            title=None, apply_url=None, llm_ok=True, legacy=False):
    with session_scope(factory) as s:
        job = Job(source="greenhouse", board_token="x", external_id=f"e{n}", url=f"https://x.test/{n}",
                  apply_url=apply_url or f"https://x.test/{n}/apply", dedup_key=f"x|{n}",
                  company=f"Company {n}", title=title or f"Support Engineer {n}", location="Pune, India",
                  location_category="india", matched_role="Technical Support Engineer", role_priority="primary",
                  description="Help customers fix problems. Work with engineering. Write docs.",
                  locations=["Pune, India"], alternate_locations=[], status=status, is_active=active,
                  posted_at=NOW - timedelta(days=posted_days_ago), salary_text="INR 6-9L" if n % 2 else None,
                  emailed_at=NOW if emailed else None)
        s.add(job)
        s.flush()
        if score is not None:
            s.add(JobAnalysis(
                job_id=job.id, status="OK", model="python-only", rubric_version="t", candidate_hash="h",
                scoring_version=None if legacy else "hybrid-test", overall_score=score, coverage=0.8,
                score_breakdown={}, summary="Front-line support for SaaS customers." if llm_ok else None,
                llm_status="OK" if llm_ok else "SKIPPED", required_skills=["SQL", "Linux"],
                preferred_qualifications=["AWS"], required_experience="2+ years of experience",
                concerns=["2+ years experience: 0.3 years short of 2"], missing_skills=["Linux"],
                strengths=["SQL (required)"], warnings=[], contextual_similarities=[],
                evidence=[
                    AnalysisEvidence(component="required_skills", category="skill", requirement="SQL",
                                     importance="required", status="MATCHED", job_evidence="SQL",
                                     job_source="job posting", confidence=0.9),
                    AnalysisEvidence(component="required_skills", category="skill", requirement="Linux",
                                     importance="required", status="MISSING", job_evidence="Linux",
                                     job_source="job posting", confidence=0.9),
                    AnalysisEvidence(component="preferred_skills", category="skill", requirement="AWS",
                                     importance="preferred", status="PARTIAL", job_evidence="AWS",
                                     job_source="job posting", confidence=0.9),
                ]))
        return job.id


class FakeSender:
    def __init__(self, error=None):
        self.error, self.messages = error, []

    def __call__(self, message):
        self.messages.append(message)
        if self.error:
            raise self.error
        return SentMessage("msg-1", "thread-1")


def service(factory, settings, sender=None, connect_error=None, **settings_changes):
    settings = replace(settings, authorised_email="me@example.com", **settings_changes)

    def connect():
        if connect_error:
            raise connect_error
        return sender

    return DailyDigestService(factory, settings, connect_sender=connect, now=lambda: NOW)


def jobs_by_id(factory):
    with session_scope(factory) as s:
        return {j.id: j for j in s.scalars(select(Job))}


def emails(factory):
    with session_scope(factory) as s:
        return s.scalars(select(EmailMessage).order_by(EmailMessage.id)).all()


# ---- shortlist

def test_shortlist_ranks_by_score_then_newest_and_respects_size(session_factory):
    a = add_job(session_factory, 1, score=70, posted_days_ago=5)
    b = add_job(session_factory, 2, score=90)
    c = add_job(session_factory, 3, score=70, posted_days_ago=1)
    add_job(session_factory, 4, score=60)
    with session_scope(session_factory) as s:
        result = select_shortlist(s, size=3, min_score=50)
        assert [j.id for j, _ in result.picks] == [b, c, a]


def test_shortlist_excludes_ineligible_and_reports_counts(session_factory):
    good = add_job(session_factory, 1, score=80)
    add_job(session_factory, 2, score=40)                                # below min score
    add_job(session_factory, 3, score=95, emailed=True, status=JobStatus.EMAILED)
    add_job(session_factory, 4, score=95, status=JobStatus.SHORTLISTED)  # in a pending email
    add_job(session_factory, 5, score=95, active=False)                  # closed posting
    add_job(session_factory, 6)                                          # never analysed
    add_job(session_factory, 7, score=99, legacy=True)                   # pre-hybrid LLM score: ignored
    with session_scope(session_factory) as s:
        result = select_shortlist(s, size=3, min_score=50)
        assert [j.id for j, _ in result.picks] == [good]
        assert result.below_min_score == 1
        assert result.not_analysed == 2  # job 6 and job 7 (legacy rows don't count as analysed)


# ---- rendering

def test_subject_wording():
    assert digest_subject(3, NOW, LOCALTIME) == "Daily Job Hunter – 3 New Opportunities – 28 Nov 2026"
    assert digest_subject(1, NOW, LOCALTIME) == "Daily Job Hunter – 1 New Opportunity – 28 Nov 2026"
    assert digest_subject(0, NOW, LOCALTIME) == "Daily Job Hunter – No New Opportunities – 28 Nov 2026"


def _render_one(factory, **job_kwargs):
    from app.services.email.digest import build_digest_job

    job_id = add_job(factory, 1, score=82, **job_kwargs)
    with session_scope(factory) as s:
        job = s.get(Job, job_id)
        analysis = s.scalars(select(JobAnalysis)).one()
        item = build_digest_job(job, analysis, LOCALTIME)
    return item, render("daily_digest", "Asia/Kolkata", jobs=[item], target=3, min_score=50, below_min_score=2,
                        not_analysed=1, commands=COMMANDS, commands_enabled=False, generated_at=NOW)


def test_digest_contains_every_required_field(session_factory):
    item, (html, text) = _render_one(session_factory)
    for body in (html, text):
        for expected in ("JOB-001", "Support Engineer 1", "Company 1", "Pune, India", "82/100",
                         "2+ years of experience", "INR 6-9L", "Front-line support for SaaS customers.",
                         "SQL, Linux", "AWS", "Linux", "https://x.test/1/apply", "APPLY JOB-001",
                         "DETAILS JOB-002", "SHOW REQUIREMENTS JOB-001", "UPDATE PROFILE",
                         "Only 1 of the usual 3", "2 other new job", "not active yet"):
            assert expected in body, (expected, body[:200])
    assert item.matched == ["SQL"] and item.missing == ["Linux"] and item.partial == ["AWS"]
    assert item.posted == "27 Nov 2026"


def test_untrusted_text_is_escaped_and_bad_links_dropped(session_factory):
    item, (html, _) = _render_one(session_factory, title="<script>alert(1)</script>Engineer",
                                  apply_url="javascript:alert(2)")
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html
    assert "javascript:" not in html
    assert item.link == "https://x.test/1"  # fell back to the posting's own http(s) URL


def test_fallback_summary_quotes_the_role_not_the_company_blurb():
    """Real Celonis/Zscaler postings open with marketing copy; the role section is what matters."""
    from app.services.email.digest import _posting_summary

    posting = ("Acme is the trusted platform to industrialize Enterprise AI.\n"
               "The Role\n- You will onboard new customers and resolve their technical issues.\n"
               "About Us\n- We are great.")
    assert _posting_summary(posting) == "You will onboard new customers and resolve their technical issues."
    assert _posting_summary("No headings here. Just text.") == "No headings here. Just text."


def test_summary_falls_back_to_quoting_the_posting(session_factory):
    item, (html, _) = _render_one(session_factory, llm_ok=False)
    assert item.summary_source == "posting" and item.summary.startswith("Help customers fix problems.")
    assert "From the posting:" in html


# ---- sending and records

def test_dry_run_writes_preview_and_changes_nothing(session_factory, settings, tmp_path):
    add_job(session_factory, 1, score=80)
    svc = service(session_factory, settings, sender=FakeSender(), connect_error=AssertionError("must not connect"),
                  project_root=tmp_path)
    report = svc.run(dry_run=True)
    assert [p.suffix for p in report.preview_paths] == [".html", ".txt"]
    assert "JOB-001" in report.preview_paths[0].read_text(encoding="utf-8")
    assert emails(session_factory) == [] and jobs_by_id(session_factory)[1].status == JobStatus.DISCOVERED


def test_successful_send_records_everything(session_factory, settings):
    ids = [add_job(session_factory, n, score=90 - n) for n in range(1, 5)]
    sender = FakeSender()
    report = service(session_factory, settings, sender).run()
    assert report.sent and report.public_ids == ["JOB-001", "JOB-002", "JOB-003"]
    [msg] = sender.messages
    assert msg["To"] == "me@example.com" and msg["Subject"] == "Daily Job Hunter – 3 New Opportunities – 28 Nov 2026"
    [row] = emails(session_factory)
    assert (row.status, row.gmail_message_id, row.gmail_thread_id) == ("SENT", "msg-1", "thread-1")
    assert row.job_ids == ids[:3] and row.kind == "DAILY_DIGEST"
    jobs = jobs_by_id(session_factory)
    assert all(jobs[i].status == JobStatus.EMAILED and jobs[i].emailed_at for i in ids[:3])
    assert jobs[ids[3]].status == JobStatus.DISCOVERED


def test_jobs_are_never_emailed_twice(session_factory, settings):
    for n in range(1, 5):
        add_job(session_factory, n, score=90 - n)
    service(session_factory, settings, FakeSender()).run()
    second = service(session_factory, settings, FakeSender()).run()
    assert second.public_ids == ["JOB-004"]


def test_send_failure_is_recorded_and_jobs_stay_eligible(session_factory, settings):
    job_id = add_job(session_factory, 1, score=80)
    report = service(session_factory, settings, FakeSender(error=GmailTemporaryError("Gmail 503"))).run()
    assert not report.sent and "503" in report.error
    [row] = emails(session_factory)
    assert row.status == "FAILED" and "503" in row.error
    job = jobs_by_id(session_factory)[job_id]
    assert job.status == JobStatus.DISCOVERED and job.shortlisted_at is None and job.emailed_at is None
    assert service(session_factory, settings, FakeSender()).run().sent  # retried next run


def test_auth_failure_records_nothing(session_factory, settings):
    add_job(session_factory, 1, score=80)
    with pytest.raises(GmailAuthError):
        service(session_factory, settings, connect_error=GmailAuthError("run gmail-auth")).run()
    assert emails(session_factory) == [] and jobs_by_id(session_factory)[1].status == JobStatus.DISCOVERED


def test_requires_authorised_recipient(session_factory, settings):
    add_job(session_factory, 1, score=80)
    svc = DailyDigestService(session_factory, settings, connect_sender=lambda: FakeSender(), now=lambda: NOW)
    with pytest.raises(Exception, match="AUTHORISED_EMAIL"):
        svc.run()


def test_empty_day_sends_short_note_or_nothing(session_factory, settings):
    add_job(session_factory, 1, score=20)
    sender = FakeSender()
    report = service(session_factory, settings, sender).run()
    assert report.sent and report.subject.startswith("Daily Job Hunter – No New Opportunities")
    assert "No new job met today's bar" in sender.messages[0].get_body(("plain",)).get_content()

    quiet_cfg = settings.app_config.model_copy(update={"email": settings.app_config.email.model_copy(
        update={"send_when_empty": False})})
    sender2 = FakeSender()
    report = service(session_factory, settings, sender2, app_config=quiet_cfg).run()
    assert not report.sent and report.skipped_reason and sender2.messages == []


# ---- CLI

def _ctx(settings, factory):
    c = Context(settings)
    c._factory = factory
    return c


def test_cli_dry_run_needs_no_gmail(settings, session_factory, tmp_path):
    add_job(session_factory, 1, score=80)
    s = replace(settings, project_root=tmp_path)
    result = CliRunner().invoke(cli, ["send-daily-digest", "--dry-run"], obj=_ctx(s, session_factory))
    assert result.exit_code == 0, result.output
    assert "Daily Job Hunter – 1 New Opportunity" in result.output and "Preview:" in result.output


def test_cli_send_without_recipient_fails_clearly(settings, session_factory):
    result = CliRunner().invoke(cli, ["send-test-email"], obj=_ctx(settings, session_factory))
    assert result.exit_code == 1 and "AUTHORISED_EMAIL" in result.output


def test_settings_validation(tmp_path):
    from app.settings import ConfigError, GmailSection, load_settings

    with pytest.raises(ConfigError, match="AUTHORISED_EMAIL"):
        load_settings(env_file=tmp_path / "x", overrides={"APP_ENV": "testing", "AUTHORISED_EMAIL": "not-an-email",
                                                          "LOG_DIR": str(tmp_path)})
    s = load_settings(env_file=tmp_path / "x", overrides={"APP_ENV": "testing", "AUTHORISED_EMAIL": "Me@Example.com",
                                                          "LOG_DIR": str(tmp_path)})
    assert s.authorised_email == "me@example.com"
    with pytest.raises(ValueError, match="Gmail scopes"):
        GmailSection(scopes=["https://www.googleapis.com/auth/drive"])
