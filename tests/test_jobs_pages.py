from app.db import session_scope
from app.models import Job


def _add_job(factory, **overrides):
    fields = dict(
        source="greenhouse", board_token="x", external_id="1", url="https://x.test/1", dedup_key="x|tse",
        company="Example Co", title="Technical Support Engineer", location="Pune, India",
        location_category="india", matched_role="Technical Support Engineer", role_priority="primary",
        description="Plain text", locations=["Pune, India"], alternate_locations=[],
    )
    fields.update(overrides)
    with session_scope(factory) as s:
        job = Job(**fields)
        s.add(job)
        s.flush()
        return job.id


def test_jobs_list_requires_login(client):
    assert client.get("/jobs/").status_code == 302


def test_jobs_list_and_detail(logged_in_client, app):
    job_id = _add_job(app.extensions["db_session_factory"])
    listing = logged_in_client.get("/jobs/")
    assert b"JOB-001" in listing.data and b"Example Co" in listing.data
    detail = logged_in_client.get(f"/jobs/{job_id}")
    assert b"Technical Support Engineer" in detail.data
    assert b'href="https://x.test/1" target="_blank" rel="noopener noreferrer"' in detail.data


def test_untrusted_description_is_escaped(logged_in_client, app):
    job_id = _add_job(app.extensions["db_session_factory"], description="<script>alert('x')</script>")
    html = logged_in_client.get(f"/jobs/{job_id}").data
    assert b"<script>alert" not in html
    assert b"&lt;script&gt;" in html


def test_javascript_url_is_not_rendered_as_link(logged_in_client, app):
    job_id = _add_job(app.extensions["db_session_factory"], apply_url="javascript:alert(1)",
                      url="javascript:alert(2)")
    html = logged_in_client.get(f"/jobs/{job_id}").data
    assert b"javascript:" not in html


def test_missing_job_404(logged_in_client):
    assert logged_in_client.get("/jobs/999").status_code == 404
