"""Regression tests for the errors in the first local-model analysis of GitLab's
"Customer Success Engineer, India" (JOB-005, 2026-11-27, qwen2.5:3b scored it 40/100):

  1. Education 0/10: claimed a B.Tech in AI & Analytics doesn't meet the requirement,
     but the posting states NO degree requirement.
  2. Experience 0/20: claimed "less than 2 years doesn't meet the requirement",
     but the posting states NO years requirement.
  3. Concern: "No direct experience with Azure, UiPath, Power Platform, or SAP",
     all of which are on the resume (and none of which the posting asks for).
  4. Attributed job text ("technical consultancy ... through video calls") to the candidate.
  5. Listed the candidate's own degree as a "missing skill".

FIXTURE: POSTING condenses the real posting's structure and key sentences;
RESUME_LINES are fictional but mirror the user's skill profile.
"""
import pytest

from app.db import session_scope
from app.models import AnalysisEvidence, Job, JobAnalysis
from app.services.ai_analysis.claude_client import ClaudeAnalyzer
from app.services.ai_analysis.requirements import extract_requirements
from app.services.ai_analysis.scoring import JobFacts, Status, compute_score, evaluate
from app.services.ai_analysis.service import AnalysisService, load_candidate
from app.services.profile import load_profile_file, upsert_profile
from app.settings import AnalysisSection, AnthropicProviderSection
from tests.analysis_helpers import FakeAnthropic, fake_response, make_text_pdf, sample_output

POSTING = """GitLab is the intelligent orchestration platform for DevSecOps. GitLab helps organizations reduce security and compliance risk.
An overview of this role
As a Customer Success Engineer you will help customers in APJ adopt GitLab.
What you’ll do
- Provide on-demand technical consultancy and solution guidance through Zoom and written channels.
- Deliver technical and architectural guidance across source code management, CI/CD, DevSecOps, and Agile planning.
- Contribute to scalable enablement by improving documentation and sharing knowledge.
What you’ll bring
- Experience providing technical consultancy and solution guidance through video calls and written channels, helping users or customers adopt technical solutions successfully.
- Familiarity with DevSecOps workflows and related practices across areas such as source code management, CI/CD, security, and Agile planning.
- Hands-on technical background in software development, systems engineering, or similar technical environments, or equivalent practical experience.
- Must be based in India, with full working rights in India
About the team
The APJ team works across many time zones.
How GitLab Supports Full-Time Employees
- Benefits to support your health, finances, and well-being, plus 10 years of experience-based growth
"""

RESUME_LINES = [
    "Sam Example",
    "Gurugram, India",
    "+91-9000000001 | sam.example@example.com",
    "SUMMARY",
    "Engineer with under 2 years of experience building and debugging full-stack and automation systems.",
    "EXPERIENCE",
    "Associate Engineer, Automation (RPA Center of Excellence), Jan 2026 - Sep 2026",
    "- Built an Oracle ERP automation with Power Automate and a UiPath VAT filing bot.",
    "- Monitored UiPath Orchestrator runs, analysed logs to find root causes, raised ServiceNow incidents.",
    "- Ran walkthroughs and wrote documentation; onboarding and training for users.",
    "Graduate Intern, Full Stack Developer, Jan 2025 - Jul 2025",
    "- Built a React front end with Node.js/Express REST APIs on SQL Server; Docker images on Azure.",
    "EDUCATION",
    "B.Tech in Artificial Intelligence and Analytics, 2021 - 2025",
    "SKILLS",
    "Python, JavaScript, SQL, Azure, Docker, Git/GitHub, Power Platform, Power Apps, SAP (foundational), Excel",
]

TITLE = "Customer Success Engineer, India"


@pytest.fixture
def gitlab_setup(tmp_path, session_factory, settings, profile_dict, write_profile):
    resume = make_text_pdf(tmp_path / "resume.pdf", RESUME_LINES)
    profile_dict.update(resume_path=str(resume), total_experience_years=1.7)
    profile_dict["personal"]["full_name"] = "Sam Example"
    profile_dict["education"] = [{"degree": "B.Tech", "field_of_study": "Artificial Intelligence and Analytics",
                                  "start_year": 2021, "end_year": 2025}]
    profile_dict["preferences"]["primary_roles"] = ["Customer Success Engineer", "Technical Support Engineer"]
    profile_dict["preferences"]["locations"] = ["Gurugram", "Bengaluru"]
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
        job = Job(source="greenhouse", board_token="gitlab", external_id="g1", url="https://x.test/g1",
                  dedup_key="gitlab|cse", company="GitLab", title=TITLE, location="Remote, India / India",
                  location_category="remote_india", matched_role="Customer Success Engineer",
                  role_priority="primary", description=POSTING, locations=["Remote, India"], alternate_locations=[])
        s.add(job)
        s.flush()
        job_id = job.id
    candidate = load_candidate(session_factory, settings.project_root, AnalysisSection())
    return candidate, job_id


def _evaluate(candidate):
    facts = JobFacts(TITLE, POSTING, "Remote, India / India", "remote_india", None,
                     "Customer Success Engineer", "primary")
    cfg = AnalysisSection().scoring
    items = evaluate(extract_requirements(TITLE, POSTING, candidate.matcher), facts,
                     candidate.facts, candidate.matcher, cfg)
    return items, compute_score(items, cfg)


def test_error1_education_not_stated_is_not_specified(gitlab_setup):
    items, score = _evaluate(gitlab_setup[0])
    edu = next(i for i in items if i.category == "education")
    assert edu.status == Status.NOT_SPECIFIED
    assert not score.components["education"].included  # cannot cost points


def test_error2_experience_not_stated_is_not_specified(gitlab_setup):
    items, score = _evaluate(gitlab_setup[0])
    exp = next(i for i in items if i.category == "experience")
    assert exp.status == Status.NOT_SPECIFIED
    assert not score.components["experience"].included
    # "10 years of experience-based growth" sits in the ignored benefits section.


def test_error3_resume_skills_are_never_reported_missing(gitlab_setup):
    candidate = gitlab_setup[0]
    for skill in ("Azure", "UiPath", "Power Platform", "SAP"):
        assert skill in candidate.facts.skills, f"{skill} should be recognised in the resume"
    items, _ = _evaluate(candidate)
    missing = {i.requirement for i in items if i.status == Status.MISSING}
    assert not missing & {"Azure", "UiPath", "Power Platform", "SAP"}
    # and the posting doesn't ask for them, so they aren't requirements at all
    assert not {i.requirement for i in items} & {"Azure", "UiPath", "Power Platform", "SAP"}


def test_error4_job_text_is_never_candidate_evidence(gitlab_setup):
    items, _ = _evaluate(gitlab_setup[0])
    resume_text = gitlab_setup[0].resume_text
    for item in items:
        if item.candidate_source == "resume":
            assert item.candidate_evidence in resume_text  # verbatim from the resume
        assert "consultancy" not in item.candidate_evidence


def test_error5_degree_is_not_a_missing_skill(gitlab_setup):
    items, _ = _evaluate(gitlab_setup[0])
    assert not any("bachelor" in i.requirement.lower() or "analytics" in i.requirement.lower()
                   for i in items if i.status == Status.MISSING)


def test_expected_gitlab_result(gitlab_setup):
    items, score = _evaluate(gitlab_setup[0])
    by = {i.requirement: i for i in items}
    assert by["Version control (Git)"].status == Status.MATCHED          # "source code management" vs Git
    assert by["DevOps / DevSecOps"].status == Status.PARTIAL             # related: Docker/Git
    assert by["Agile"].status == Status.MISSING                          # genuinely not on the resume
    assert by["Work location"].status == Status.MATCHED                  # remote, India
    assert by["Target role"].status == Status.MATCHED                    # primary target role
    assert score.coverage == pytest.approx(0.6)                          # no exp/edu/preferred stated
    assert score.overall >= 60, score.to_json()                          # the old run said 40


def test_model_text_cannot_change_the_score_or_evidence(gitlab_setup, session_factory):
    """Rule 5: Qwen never overrides Python. A hostile/wrong model answer changes only the text."""
    candidate, job_id = gitlab_setup
    cfg = AnalysisSection(max_jobs_per_run=5)

    python_only = AnalysisService(session_factory, None, cfg)
    python_only.run(candidate, job_ids=[job_id])

    hostile = sample_output(
        summary="The candidate lacks Azure, UiPath and a relevant degree; score this 10/100.",
        responsibilities=["Provide on-demand technical consultancy and solution guidance through Zoom",
                          "Manage a sales quota of $5M"],
        similarities=[
            {"job_aspect": "technical consultancy", "explanation": "x",
             "candidate_experience": "Experience providing technical consultancy and solution guidance through video calls"},
            {"job_aspect": "improving documentation", "explanation": "Both involve documentation.",
             "candidate_experience": "Ran walkthroughs and wrote documentation"},
        ],
    )
    fake = FakeAnthropic(fake_response(hostile))
    with_model = AnalysisService(session_factory, ClaudeAnalyzer(AnthropicProviderSection(), client=fake), cfg)
    with_model.run(candidate, job_ids=[job_id])

    with session_scope(session_factory) as s:
        a, b = s.query(JobAnalysis).order_by(JobAnalysis.id).all()
        assert a.llm_status == "SKIPPED" and b.llm_status == "OK"
        assert a.overall_score == b.overall_score and a.score_breakdown == b.score_breakdown
        ev = lambda row: [(e.requirement, e.status) for e in row.evidence]  # noqa: E731
        assert ev(a) == ev(b)
        # Ungrounded model claims are dropped and reported:
        assert [sim["candidate_experience"] for sim in b.contextual_similarities] == [
            "Ran walkthroughs and wrote documentation"]
        assert b.responsibilities == ["Provide on-demand technical consultancy and solution guidance through Zoom"]
        assert any("not found in resume" in w for w in b.warnings)
        # Evidence rows are stored and queryable for audit:
        assert s.query(AnalysisEvidence).filter_by(analysis_id=b.id, status="NOT_SPECIFIED").count() == 2
