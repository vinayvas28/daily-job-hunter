"""Phase 8 dashboard: overview, controls, approval, preferences, configuration, logs."""
import sys
import time
from dataclasses import replace

import pytest
import yaml
from sqlalchemy import select

from app.db import session_scope
from app.models import Application, ApplicationStatus, ExecutionLog, Job, JobStatus
from app.services.scheduler import TaskState
from app.services.task_runner import TaskRunner
from tests.test_email_digest import NOW, add_job

STUB_SCHEDULE = [TaskState("daily-search", True, "Ready", "28-11-2026 09:00:00", "N/A", "not run yet"),
                 TaskState("email-commands", False), TaskState("monitor", False)]


@pytest.fixture
def dash(app, tmp_path, session_factory):
    app.extensions["schedule_status"] = lambda: STUB_SCHEDULE
    app.extensions["task_runner"] = TaskRunner(tmp_path, session_factory, runs_dir=tmp_path / "runs",
                                               prefix=("-c", "import time; time.sleep(30)"))
    yield app
    runner = app.extensions["task_runner"]
    for key in list(runner.all_info()):
        runner.stop(key)


def html(resp):
    return " ".join(resp.get_data(as_text=True).split())


def awaiting(factory, n=1):
    add_job(factory, n, score=85, status=JobStatus.AWAITING_APPROVAL)
    with session_scope(factory) as s:
        app = Application(job_id=n, attempt=1, status=ApplicationStatus.AWAITING_APPROVAL, url="u",
                          submit_label="Submit application", prepared_at=NOW, consent_items=["I agree to the policy"],
                          fields=[{"page": 1, "label": "First Name", "action": "FILL", "value": "Sam", "shown": "Sam",
                                   "source": "profile"}])
        s.add(app)
        s.flush()
        return app.id


def test_pages_require_login(client):
    for url in ("/", "/settings", "/logs", "/profile/preferences", "/tasks/monitor"):
        assert client.get(url).status_code == 302, url
    assert client.post("/tasks/monitor/start").status_code == 302


def test_overview_shows_pipeline_needs_you_schedule_and_controls(logged_in_client, dash, session_factory):
    awaiting(session_factory)
    page = html(logged_in_client.get("/"))
    assert "Needs you" in page and "JOB-001" in page and "review &amp; approve" in page
    assert "next 28-11-2026 09:00:00" in page and "not installed" in page
    for label in ("Daily search + email", "Prepare applications", "Submit approved", "Monitor + recover"):
        assert label in page


def test_start_and_stop_from_the_dashboard(logged_in_client, dash):
    assert logged_in_client.get("/tasks/monitor/start").status_code == 405       # POST only
    r = logged_in_client.post("/tasks/monitor/start", data={"next": "//evil.example/x"})
    assert r.status_code == 302 and r.headers["Location"] == "/"                # no open redirect
    assert dash.extensions["task_runner"].info("monitor").running
    assert "Running…" in html(logged_in_client.get("/"))
    assert "Stop" in html(logged_in_client.get("/tasks/monitor"))
    logged_in_client.post("/tasks/monitor/stop")
    time.sleep(0.3)
    assert not dash.extensions["task_runner"].info("monitor").running
    assert logged_in_client.post("/tasks/format-c/start").status_code == 404     # allow-list only


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process control")
def test_second_browser_task_is_refused_with_a_message(logged_in_client, dash):
    logged_in_client.post("/tasks/prepare/start")
    page = html(logged_in_client.post("/tasks/submit/start", follow_redirects=True))
    assert "only one browser/AI task at a time" in page


def test_dashboard_approval_requires_confirmation_and_the_shown_attempt(logged_in_client, dash, session_factory):
    app_id = awaiting(session_factory)
    page = html(logged_in_client.get("/applications/1"))
    assert "Review and approve" in page and "I agree to the policy" in page and "First Name" in page
    no_tick = html(logged_in_client.post("/applications/1/approve", data={"application_id": app_id},
                                         follow_redirects=True))
    assert "Tick the box" in no_tick
    stale = html(logged_in_client.post("/applications/1/approve", data={"application_id": app_id + 99,
                                                                       "confirm": "yes"}, follow_redirects=True))
    assert "a newer version was prepared" in stale
    with session_scope(session_factory) as s:
        assert s.get(Application, app_id).status == ApplicationStatus.AWAITING_APPROVAL
    ok = html(logged_in_client.post("/applications/1/approve", data={"application_id": app_id, "confirm": "yes",
                                                                    "submit_now": "no"}, follow_redirects=True))
    assert "approved." in ok and "Submission is pending" in ok
    with session_scope(session_factory) as s:
        app = s.get(Application, app_id)
        assert app.status == ApplicationStatus.APPROVED and "Approved via dashboard" in app.notes[-1]
    assert not dash.extensions["task_runner"].info("submit")                      # "submit now" wasn't asked


def test_approve_and_submit_now_starts_the_submitter(logged_in_client, dash, session_factory):
    app_id = awaiting(session_factory)
    logged_in_client.post("/applications/1/approve", data={"application_id": app_id, "confirm": "yes",
                                                         "submit_now": "yes"})
    assert dash.extensions["task_runner"].info("submit").running


def test_preferences_form_round_trip(logged_in_client, dash, tmp_path, profile_dict):
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(profile_dict, sort_keys=False), encoding="utf-8")
    dash.extensions["settings"] = replace(dash.extensions["settings"], profile_path=path)
    form_page = html(logged_in_client.get("/profile/preferences"))
    assert "Save preferences" in form_page
    bad = logged_in_client.post("/profile/preferences", data={"primary_roles": "", "max_experience_years": "2",
                                                              "min_experience_years": "0",
                                                              "hard_max_experience_years": "3"})
    assert bad.status_code == 400 and "Not saved" in html(bad)
    good = logged_in_client.post("/profile/preferences", data={
        "primary_roles": "Technical Support Engineer\nSolutions Engineer", "secondary_roles": "",
        "locations": "Gurugram\nPune", "excluded_title_keywords": "Senior", "remote_allowed": "on",
        "remote_eligibility_country": "India", "min_experience_years": "0", "max_experience_years": "2",
        "hard_max_experience_years": "3", "seniority_entry": "on", "seniority_junior": "on"}, follow_redirects=True)
    assert "Preferences saved" in html(good) and "Solutions Engineer" in html(good)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))["preferences"]
    assert saved["locations"] == ["Gurugram", "Pune"] and saved["seniority_levels"] == ["entry", "junior"]


def test_configuration_page_shows_settings_but_never_secrets(logged_in_client, dash):
    settings = dash.extensions["settings"]
    page = html(logged_in_client.get("/settings"))
    assert "Setup checks" in page and "submission_enabled" in page and "daily_time" in page
    assert settings.secret_key not in page and (settings.dashboard_password_hash or "@@") not in page


def test_logs_pages(logged_in_client, dash, session_factory):
    with session_scope(session_factory) as s:
        s.add_all([ExecutionLog(task_name="discover_jobs", status="SUCCESS", message="12 new jobs"),
                   ExecutionLog(task_name="submit_approved", status="FAILED", message="boom",
                                details={"traceback": "Traceback: KeyError"})])
    page = html(logged_in_client.get("/logs"))
    assert "12 new jobs" in page and "Application log" in page
    only_failed = html(logged_in_client.get("/logs?status=FAILED"))
    assert "boom" in only_failed and "12 new jobs" not in only_failed
    with session_scope(session_factory) as s:
        run_id = s.scalars(select(ExecutionLog.id).where(ExecutionLog.status == "FAILED")).one()
    assert "Traceback: KeyError" in html(logged_in_client.get(f"/logs/{run_id}"))
    assert logged_in_client.get("/logs/999").status_code == 404


def test_jobs_shortlisted_filter(logged_in_client, dash, session_factory):
    add_job(session_factory, 1, score=80)
    add_job(session_factory, 2, score=80, status=JobStatus.EMAILED)
    with session_scope(session_factory) as s:
        s.get(Job, 2).shortlisted_at = NOW
    page = html(logged_in_client.get("/jobs/?stage=shortlisted"))
    assert "JOB-002" in page and "JOB-001" not in page
