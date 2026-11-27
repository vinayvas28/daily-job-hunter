"""Applications pages (read-only, Phase 7)."""
from dataclasses import replace

from app.db import session_scope
from app.models import Application, ApplicationRequest, ApplicationStatus, Job, JobStatus, set_status
from tests.test_email_digest import NOW, add_job

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def seed(app, tmp_path):
    factory = app.extensions["db_session_factory"]
    add_job(factory, 1, score=80, status=JobStatus.MANUAL_ACTION_REQUIRED)
    add_job(factory, 2, score=70)                                  # never requested: not listed
    add_job(factory, 3, score=75, status=JobStatus.APPLIED, title="<script>alert(1)</script>")
    shots = tmp_path / "data" / "private" / "screenshots"
    shots.mkdir(parents=True)
    (shots / "a.png").write_bytes(PNG)
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    with session_scope(factory) as s:
        s.add_all([ApplicationRequest(job_id=1, status="REQUESTED", requested_at=NOW),
                   ApplicationRequest(job_id=3, status="COMPLETED", requested_at=NOW)])
        s.add(Application(job_id=1, attempt=1, status=ApplicationStatus.UNVERIFIED, url="u", submitted_at=NOW,
                          error="no confirmation message", screenshots=[str(shots / "a.png"), str(outside)]))
        s.add(Application(job_id=3, attempt=1, status=ApplicationStatus.APPLIED, url="u", submitted_at=NOW,
                          confirmation="Thank you for applying!", confirmation_number="RC-9"))
    with session_scope(factory) as s:
        set_status(s.get(Job, 1), JobStatus.MANUAL_ACTION_REQUIRED)
        s.get(Job, 1).status = JobStatus.FAILED
    with session_scope(factory) as s:
        set_status(s.get(Job, 1), JobStatus.MANUAL_ACTION_REQUIRED, "submit clicked once; no confirmation")
    app.extensions["settings"] = replace(app.extensions["settings"], project_root=tmp_path)


def test_requires_login(client):
    assert client.get("/applications/").status_code == 302


def test_list_and_filters(logged_in_client, app, tmp_path):
    seed(app, tmp_path)
    html = logged_in_client.get("/applications/").get_data(as_text=True)
    assert "JOB-001" in html and "JOB-003" in html and "JOB-002" not in html
    assert "Thank you for applying!" in html and "no confirmation message" in html
    assert "<script>alert(1)</script>" not in html  # job titles come from websites: escaped
    applied = logged_in_client.get("/applications/?group=applied").get_data(as_text=True)
    assert "JOB-003" in applied and "JOB-001" not in applied
    assert 'href="/applications/"' in logged_in_client.get("/jobs/").get_data(as_text=True)  # nav link enabled


def test_detail_shows_tracking_and_timeline(logged_in_client, app, tmp_path):
    seed(app, tmp_path)
    html = " ".join(logged_in_client.get("/applications/1").get_data(as_text=True).split())
    assert "will <strong>not</strong> be resubmitted" in html and "record-manual-application JOB-001" in html
    assert "submit clicked once; no confirmation" in html                     # audit reason
    assert "failed → <strong>manual action required</strong>" in html          # transition shown
    assert logged_in_client.get("/applications/99").status_code == 404


def test_screenshot_route_serves_only_recorded_files_inside_the_folder(logged_in_client, app, tmp_path):
    seed(app, tmp_path)
    ok = logged_in_client.get("/applications/1/screenshot/1/0")
    assert ok.status_code == 200 and ok.mimetype == "image/png" and "no-store" in ok.headers["Cache-Control"]
    assert logged_in_client.get("/applications/1/screenshot/1/1").status_code == 404   # recorded, but outside folder
    assert logged_in_client.get("/applications/1/screenshot/1/5").status_code == 404   # not recorded
    assert logged_in_client.get("/applications/3/screenshot/1/0").status_code == 404   # wrong job
