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


def _add_analysis(factory, job_id, overall, status="OK"):
    from app.models import JobAnalysis

    from app.models import AnalysisEvidence
    from app.settings import SCORE_COMPONENTS

    components = {name: {"weight": 10, "included": name != "education", "credit": 1.0, "points": 20.0,
                         "counts": {"MATCHED": 1, "PARTIAL": 0, "MISSING": 0, "NOT_SPECIFIED": 0}}
                  for name in SCORE_COMPONENTS}
    with session_scope(factory) as s:
        s.add(JobAnalysis(
            job_id=job_id, status=status, model="ollama:qwen2.5:3b", rubric_version="t", candidate_hash="h",
            scoring_version="hybrid-test", overall_score=overall if status == "OK" else None, coverage=0.8,
            score_breakdown={"overall": overall, "coverage": 0.8, "components": components},
            summary="<i>A support role.</i>", score_explanation="Decent fit.", strengths=["SQL (required)"],
            missing_skills=["Linux"], concerns=[], required_skills=["SQL"], mandatory_qualifications=[],
            preferred_qualifications=[], responsibilities=["Help customers"], warnings=[],
            contextual_similarities=[{"job_aspect": "Help customers", "candidate_experience": "Resolved incidents",
                                      "explanation": "Both support users."}],
            required_experience="2+ years", education_requirements="Not specified", llm_status="OK",
            evidence=[
                AnalysisEvidence(component="required_skills", category="skill", requirement="SQL",
                                 importance="required", status="MATCHED", job_evidence="<b>SQL</b> required",
                                 job_source="job posting: requirements section", candidate_evidence="SQL, Python",
                                 candidate_source="resume", confidence=0.9),
                AnalysisEvidence(component="required_skills", category="skill", requirement="Linux",
                                 importance="required", status="MISSING", job_evidence="Linux admin",
                                 job_source="job posting: requirements section", confidence=0.9,
                                 notes="no evidence in resume or profile"),
            ],
        ))


def test_jobs_sorted_by_score_and_unanalysed_last(logged_in_client, app):
    f = app.extensions["db_session_factory"]
    low = _add_job(f, external_id="1", url="https://x.test/1", dedup_key="a", title="Low Match Role")
    high = _add_job(f, external_id="2", url="https://x.test/2", dedup_key="b", title="High Match Role")
    _add_job(f, external_id="3", url="https://x.test/3", dedup_key="c", title="Unscored Role")
    _add_analysis(f, low, 41)
    _add_analysis(f, high, 88)
    _add_analysis(f, low, None, status="FAILED")  # a later failure must not hide the OK score
    html = logged_in_client.get("/jobs/").data.decode()
    assert html.index("High Match Role") < html.index("Low Match Role") < html.index("Unscored Role")
    assert ">88<" in html and ">41<" in html


def test_detail_shows_analysis_escaped(logged_in_client, app):
    f = app.extensions["db_session_factory"]
    job_id = _add_job(f)
    _add_analysis(f, job_id, 72)
    html = logged_in_client.get(f"/jobs/{job_id}").data.decode()
    assert "72/100" in html and "Decent fit." in html and "verified by Python" in html
    assert "MISSING" in html and "Linux" in html and "no evidence in resume or profile" in html
    assert "It does not affect the score" in html and "Both support users." in html
    assert "&lt;b&gt;SQL&lt;/b&gt;" in html          # posting evidence is untrusted: escaped
    assert "&lt;i&gt;A support role.&lt;/i&gt;" in html  # model text too


def test_legacy_rows_are_not_shown_as_scores(logged_in_client, app):
    from app.models import JobAnalysis

    f = app.extensions["db_session_factory"]
    job_id = _add_job(f)
    with session_scope(f) as s:
        s.add(JobAnalysis(job_id=job_id, status="OK", model="ollama:qwen2.5:3b", rubric_version="old",
                          candidate_hash="h", overall_score=40))  # pre-hybrid row: no scoring_version
    assert ">40<" not in logged_in_client.get("/jobs/").data.decode()
    assert "Not analysed yet" in logged_in_client.get(f"/jobs/{job_id}").data.decode()


def test_missing_job_404(logged_in_client):
    assert logged_in_client.get("/jobs/999").status_code == 404
