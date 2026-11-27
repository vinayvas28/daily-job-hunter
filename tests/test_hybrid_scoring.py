"""Evaluation statuses and the configurable Python score."""
import pytest

from app.services.ai_analysis.facts import CandidateFacts, Fact
from app.services.ai_analysis.requirements import Importance, extract_requirements
from app.services.ai_analysis.scoring import JobFacts, Status, compute_score, evaluate, strengths_and_concerns
from app.services.ai_analysis.skills import load_skill_matcher
from app.settings import PROJECT_ROOT, ScoringSection

MATCHER, _ = load_skill_matcher(PROJECT_ROOT / "config" / "skills.yaml")
CFG = ScoringSection()


def facts(**over) -> CandidateFacts:
    skills = over.pop("skills", ["SQL", "Python", "Azure", "ServiceNow"])
    f = CandidateFacts(
        skills={s: Fact(f"resume line with {s}", "resume") for s in skills},
        total_years=1.7, degree="B.Tech", degree_field="Artificial Intelligence and Analytics",
        degree_level=1, degree_family="engineering", preferred_locations=["Gurugram", "Bengaluru"],
        remote_allowed=True, target_roles={"Technical Support Engineer": "primary"},
    )
    for name in f.skills:
        f.groups.setdefault(MATCHER.group_of(name), []).append(name)
    for k, v in over.items():
        setattr(f, k, v)
    return f


def job(**over) -> JobFacts:
    base = dict(title="Technical Support Engineer", description="", location="Bengaluru, India",
                location_category="india", preferred_location_rank=1,
                matched_role="Technical Support Engineer", role_priority="primary")
    base.update(over)
    return JobFacts(**base)


def run(posting, f=None, j=None, cfg=CFG):
    j = j or job(description=posting)
    items = evaluate(extract_requirements(j.title, posting, MATCHER), j, f or facts(), MATCHER, cfg)
    return items, compute_score(items, cfg)


def by_req(items):
    return {i.requirement: i for i in items}


def test_resume_category_labels_are_not_claimed_skills():
    """Real resume (2026-11-27 audit): 'Cloud & DevOps:' made DevSecOps a MATCH."""
    from types import SimpleNamespace

    from app.services.ai_analysis.facts import build_candidate_facts

    profile = SimpleNamespace(total_experience_years=1.7, skills=[], education=[], preferences=None)
    resume = "Cloud & DevOps: Azure, Docker, Git/GitHub\nTroubleshooting & Support: log analysis, debugging"
    f = build_candidate_facts(profile, resume, MATCHER)
    assert "DevOps / DevSecOps" not in f.skills
    assert {"Azure", "Docker", "Version control (Git)", "Log analysis", "Troubleshooting"} <= set(f.skills)
    # ...so a DevSecOps requirement is only PARTIAL (related devops tools), not MATCHED:
    f.groups = {}
    for name in f.skills:
        f.groups.setdefault(MATCHER.group_of(name), []).append(name)
    items, _ = run("Requirements\n- Familiarity with DevSecOps workflows", f=f)
    assert by_req(items)["DevOps / DevSecOps"].status == Status.PARTIAL


def test_bi_tools_are_not_related_to_requirements_gathering():
    """Real Stripe posting (2026-11-27 audit): Tableau was PARTIAL via 'Requirements gathering'."""
    items, _ = run("Requirements\n- Tableau", f=facts(skills=["Requirements gathering", "SQL"]))
    assert by_req(items)["Tableau"].status == Status.MISSING


def test_statuses_for_skills():
    items, _ = run("Requirements\n- SQL\n- AWS\n- Kubernetes")
    s = by_req(items)
    assert s["SQL"].status == Status.MATCHED and s["SQL"].candidate_evidence == "resume line with SQL"
    assert s["AWS"].status == Status.PARTIAL and "Azure" in s["AWS"].notes      # same group: cloud
    assert s["Kubernetes"].status == Status.MISSING


def test_unstated_criteria_are_not_specified_and_not_scored():
    items, score = run("Requirements\n- SQL")
    s = by_req(items)
    assert s["Years of experience"].status == Status.NOT_SPECIFIED
    assert s["Degree"].status == Status.NOT_SPECIFIED
    assert not score.components["experience"].included and not score.components["education"].included
    assert not score.components["preferred_skills"].included
    # required 35 + location 10 + role 15 = 60 of 100 weight evaluated
    assert score.coverage == pytest.approx(0.60)
    assert score.overall == 100  # everything that *was* stated is matched


def test_unstated_criteria_never_lower_the_score():
    _, stated_nothing = run("Requirements\n- SQL")
    _, stated_more = run("Requirements\n- SQL\n- Bachelor's degree in Computer Science")
    assert stated_nothing.overall == stated_more.overall == 100


@pytest.mark.parametrize("years_line, status", [
    ("1+ years of experience", Status.MATCHED),
    ("2+ years of experience", Status.PARTIAL),     # 0.3 short, within 1-year gap
    ("4+ years of experience", Status.MISSING),
])
def test_experience(years_line, status):
    items, _ = run(f"Requirements\n- {years_line}")
    assert by_req(items)[next(i.requirement for i in items if i.category == "experience")].status == status


@pytest.mark.parametrize("line, status", [
    ("Bachelor's degree in Computer Science, Engineering or related field", Status.MATCHED),
    ("B.Tech or BE in any discipline", Status.MATCHED),
    ("Bachelor's degree in Finance or Accounting", Status.PARTIAL),
    ("Master's degree in Information Systems", Status.MISSING),
    ("Master's degree or equivalent experience", Status.PARTIAL),
    ("Only BCA/BBA/B.Com/B.Sc graduates", Status.MISSING),
    ("BE/B.Tech/B.Sc/BCA/M.Sc/MCA/M.Tech", Status.MATCHED),       # real HighRadius line
])
def test_education(line, status):
    items, _ = run(f"Requirements\n- {line}")
    assert by_req(items)[next(i.requirement for i in items if i.category == "education")].status == status


@pytest.mark.parametrize("category, rank, status", [
    ("india", 0, Status.MATCHED), ("india", None, Status.PARTIAL), ("remote_india", None, Status.MATCHED),
    ("remote_global", None, Status.MATCHED), ("remote_unspecified", None, Status.PARTIAL), ("other", None, Status.MISSING),
])
def test_location(category, rank, status):
    items, _ = run("", j=job(location_category=category, preferred_location_rank=rank))
    assert by_req(items)["Work location"].status == status


def test_role_alignment():
    items, _ = run("", j=job(role_priority="secondary", matched_role="GRC Analyst"))
    assert by_req(items)["Target role"].status == Status.PARTIAL


def test_score_arithmetic_with_weights():
    # required: SQL MATCHED, Kubernetes MISSING -> credit 0.5; location MATCHED; role MATCHED
    _, score = run("Requirements\n- SQL\n- Kubernetes")
    expected = (35 * 0.5 + 10 * 1 + 15 * 1) / 60 * 100
    assert score.overall == round(expected)
    assert sum(c.points for c in score.components.values()) == pytest.approx(expected)


def test_mentioned_skills_count_at_reduced_weight():
    # SQL required (MATCHED), Kubernetes only in duties (MISSING, weight 0.5) -> credit 1/1.5
    _, score = run("Responsibilities\n- Operate Kubernetes\nRequirements\n- SQL")
    assert score.components["required_skills"].credit == pytest.approx(1 / 1.5)


def test_weights_and_credit_are_configurable():
    cfg = ScoringSection(weights={"required_skills": 50, "preferred_skills": 0, "experience": 0,
                                  "education": 0, "location": 0, "role_alignment": 50},
                         status_credit={"MATCHED": 1.0, "PARTIAL": 0.8, "MISSING": 0.0})
    _, score = run("Requirements\n- AWS", cfg=cfg)  # AWS PARTIAL via Azure
    assert score.overall == round((50 * 0.8 + 50 * 1) / 100 * 100)


def test_scoring_is_deterministic():
    posting = "Requirements\n- SQL\n- AWS\n- 2+ years of experience\n- Bachelor's degree in IT"
    assert len({run(posting)[1].overall for _ in range(5)}) == 1


@pytest.mark.parametrize("bad", [
    {"weights": {"required_skills": 10}},
    {"weights": {**ScoringSection().weights, "vibes": 5}},
    {"weights": {k: 0 for k in ScoringSection().weights}},
    {"status_credit": {"MATCHED": 0.5, "PARTIAL": 0.9, "MISSING": 0}},
    {"status_credit": {"MATCHED": 1, "PARTIAL": 0.5}},
])
def test_invalid_scoring_config(bad):
    with pytest.raises(ValueError):
        ScoringSection(**bad)


def test_strengths_and_concerns_come_only_from_evidence():
    items, _ = run("Requirements\n- SQL\n- Kubernetes\n- 4+ years of experience")
    strengths, missing, concerns = strengths_and_concerns(items)
    assert strengths == ["SQL (required)"] and missing == ["Kubernetes"]
    assert any("Kubernetes" in c for c in concerns) and any("years short" in c for c in concerns)
