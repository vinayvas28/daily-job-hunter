"""Deterministic requirement extraction from postings (no model involved)."""
import pytest

from app.services.ai_analysis.requirements import (
    Importance,
    Section,
    classify_heading,
    extract_requirements,
    split_sections,
)
from app.services.ai_analysis.skills import SkillsConfigError, load_skill_matcher
from app.settings import PROJECT_ROOT

MATCHER, _ = load_skill_matcher(PROJECT_ROOT / "config" / "skills.yaml")


# ---- headings (styles seen in the 16 real postings, 2026-11-27)

@pytest.mark.parametrize("heading, section", [
    ("What you’ll bring", Section.REQUIRED), ("Who You Are:", Section.REQUIRED),
    ("WHAT WE'RE LOOKING FOR", Section.REQUIRED), ("Some of the things we look for:", Section.REQUIRED),
    ("The Qualifications You Need", Section.REQUIRED), ("Minimum requirements", Section.REQUIRED),
    ("*Required:", Section.REQUIRED), ("SKILLS YOU'LL NEED TO BRING:", Section.REQUIRED),
    ("Experience & Qualifications:", Section.REQUIRED), ("We’d love to hear from you if you have:", Section.REQUIRED),
    ("Nice to have", Section.PREFERRED), ("Desired:", Section.PREFERRED), ("NICE TO HAVES:", Section.PREFERRED),
    ("You will also likely have (not required)", Section.PREFERRED),
    ("What Will Make You Stand Out (Preferred Qualifications)", Section.PREFERRED),
    ("What you’ll do", Section.RESPONSIBILITIES), ("Responsibilities:", Section.RESPONSIBILITIES),
    ("What you’ll do (Role Expectations)", Section.RESPONSIBILITIES), ("About the Role:", Section.RESPONSIBILITIES),
    ("WHAT YOU'LL ACHIEVE:", Section.RESPONSIBILITIES), ("The Work You’ll Do", Section.RESPONSIBILITIES),
    ("About Us", Section.IGNORED), ("About Datadog:", Section.IGNORED), ("Who we are", Section.IGNORED),
    ("Benefits and Growth:", Section.IGNORED), ("Equal Opportunity at Datadog:", Section.IGNORED),
    ("How GitLab Supports Full-Time Employees", Section.IGNORED), ("What Celonis can offer you:", Section.IGNORED),
    ("Pay Transparency", Section.IGNORED), ("Compensation :", Section.IGNORED),
])
def test_real_heading_styles(heading, section):
    assert classify_heading(heading) == section


@pytest.mark.parametrize("line", [
    "- Strong SQL skills and a passion for customers.",           # bullet
    "You will work closely with engineering teams every day.",     # sentence
    "Customer Support & Issue Resolution",                         # unknown sub-heading
])
def test_non_headings(line):
    assert classify_heading(line) is None


def test_unknown_subheading_keeps_current_section():
    lines = split_sections("Responsibilities:\nLog Analysis & Root Cause Investigation\n- Analyse logs daily")
    assert [l.section for l in lines] == [Section.RESPONSIBILITIES, Section.RESPONSIBILITIES]


def test_inline_heading():
    [line] = split_sections("Requirements: Python and SQL")
    assert line.section == Section.REQUIRED and line.text == "Python and SQL"


# ---- skills

POSTING = """Acme is the leading platform for Kubernetes and Salesforce teams.
About the role
- Resolve customer tickets using Jira and analyse logs.
What you'll bring
- Strong SQL and Python skills.
- Experience with ServiceNow is a plus.
Nice to have
- AWS
About Acme
- We use Tableau everywhere and love Kubernetes.
"""


def _skills(posting=POSTING, title="Support Engineer"):
    return {r.name: r for r in extract_requirements(title, posting, MATCHER).skills}


def test_skill_importance_follows_sections():
    s = _skills()
    assert s["SQL"].importance == Importance.REQUIRED and s["SQL"].confidence == 0.9
    assert s["Python"].importance == Importance.REQUIRED
    assert s["ServiceNow"].importance == Importance.PREFERRED      # inline "is a plus"
    assert s["AWS"].importance == Importance.PREFERRED            # "Nice to have" section
    assert s["Jira"].importance == Importance.MENTIONED           # duties only
    assert s["Log analysis"].importance == Importance.MENTIONED
    assert s["SQL"].source == "job posting: requirements section"


def test_ignored_sections_never_create_requirements():
    s = _skills()
    assert "Tableau" not in s  # only in "About Acme"
    # Kubernetes appears in the untitled intro (mentioned) AND "About Acme" (ignored): only the intro counts.
    assert s["Kubernetes"].importance == Importance.MENTIONED and s["Kubernetes"].confidence == 0.5


def test_every_requirement_is_quoted_from_the_posting():
    """Never invent requirements: each one's evidence is a substring of the posting (or title)."""
    reqs = extract_requirements("Support Engineer", POSTING, MATCHER)
    for r in [*reqs.skills, reqs.experience, reqs.education]:
        if r is not None:
            assert r.evidence in POSTING or r.evidence == "Support Engineer", r


def test_skill_in_title_is_required():
    assert _skills("Duties: help people", "ServiceNow Platform Support")["ServiceNow"].source == "job title"


@pytest.mark.parametrize("text, absent", [
    ("Work with GitLab daily", "Version control (Git)"),         # whole-word: Git != GitLab
    ("We react quickly to customer issues", "React"),           # English word, not the library
    ("Node.js services", "JavaScript"),                          # no "js" alias
    ("Please express interest", "Express"),
    ("You will excel at customer care", "Excel"),
])
def test_whole_word_and_case_rules(text, absent):
    assert absent not in _skills(f"Requirements:\n- {text}")


# ---- experience

def test_experience_not_specified_when_no_years():
    reqs = extract_requirements("CSE", "What you'll bring\n- Hands-on technical background, or equivalent practical experience.", MATCHER)
    assert reqs.experience is None


def test_experience_uses_heading_context():
    reqs = extract_requirements("Analyst", "Experience:\n2-4 years\nSkills:\n- SQL", MATCHER)
    assert reqs.experience.details == {"min_years": 2.0, "max_years": 4.0}
    assert reqs.experience.evidence == "2-4 years"


def test_experience_in_company_blurb_is_ignored():
    posting = "About Us\nWith 20+ years of experience serving banks, we lead the market.\nRequirements\n- SQL"
    assert extract_requirements("Analyst", posting, MATCHER).experience is None


def test_smallest_stated_experience_wins():
    posting = "Requirements\n- 5+ years of experience in sales\n- 1+ years of experience with SQL"
    assert extract_requirements("Analyst", posting, MATCHER).experience.details["min_years"] == 1.0


def test_years_in_requirements_list_without_the_word_experience():
    """Real Notion posting (2026-11-27 audit): '3-5 years in a support capacity' was missed."""
    posting = "SKILLS YOU'LL NEED TO BRING:\n- 3-5 years in a support capacity focusing on escalated issues"
    exp = extract_requirements("Product Support Specialist", posting, MATCHER).experience
    assert exp.details == {"min_years": 3.0, "max_years": 5.0}
    assert exp.evidence == "3-5 years in a support capacity focusing on escalated issues"


def test_years_outside_requirement_sections_still_need_context():
    posting = "Responsibilities\n- Own a 2 years roadmap for the support tooling"
    assert extract_requirements("Support Engineer", posting, MATCHER).experience is None


def test_evidence_snippets_cut_at_word_boundaries():
    long_line = ("We support customers across APJ, delivering workshops, demos and best-practice guidance, "
                 "while keeping our internal documentation current and accurate for every product team. " * 3)
    [req] = [r for r in extract_requirements("X", f"Requirements\n- {long_line}", MATCHER).skills
             if r.name == "Technical documentation"]
    assert req.evidence in long_line and len(req.evidence) <= 240
    assert long_line[long_line.index(req.evidence) - 1] == " " or req.evidence == long_line[:len(req.evidence)]
    assert "documentation" in req.evidence


def test_first_figure_in_a_line_is_the_requirement():
    """Real Zeta posting (2026-11-27 audit): '3+ years ... with at least 1+ year ...' was read as 1."""
    posting = ("Experience & Qualifications:\n- 3+ years of overall experience in technical support, "
               "with at least 1+ year supporting enterprise-level SaaS products.")
    assert extract_requirements("TSE", posting, MATCHER).experience.details["min_years"] == 3.0


def test_benefits_heading_variants_are_ignored():
    """Real Elastic posting: benefits under 'Additional Information - We Take Care of Our People'."""
    assert classify_heading("Additional Information - We Take Care of Our People") == Section.IGNORED


# ---- education

def test_degree_alternatives_need_only_the_lowest_level():
    """Real HighRadius posting: 'BE/B.Tech/B.Sc/BCA/M.Sc/MCA/M.Tech' was read as Master's required."""
    edu = _edu("BE/B.Tech/B.Sc/BCA/M.Sc/MCA/M.Tech")
    assert edu.details["level"] == 1 and "engineering" in edu.details["specific_degrees"]


def test_education_comes_from_requirements_not_program_blurbs():
    """Real Celonis posting: the 'Galaxy Graduate Program' duties paragraph was taken as the requirement."""
    posting = ("The Role\n- As an Associate Engineer within the Galaxy Graduate Program, you will support customers.\n"
               "The Qualifications You Need\n- Academic Background: A recent graduate with a degree in Computer "
               "Science, Data Science, Engineering, or a related technical field.")
    edu = extract_requirements("Associate Engineer", posting, MATCHER).education
    assert "Computer Science" in edu.evidence and "computer science" in edu.details["fields"]

def _edu(line):
    return extract_requirements("X", f"Requirements\n- {line}", MATCHER).education


@pytest.mark.parametrize("line", [
    "You will be responsible for customer success.",   # "be" is not B.E.
    "Comfortable with a high degree of ambiguity.",     # "degree of" is not a degree
    "Explain it clearly to customers.",                  # "it"
    "Hands-on background in software development or systems engineering.",
])
def test_not_education_requirements(line):
    assert _edu(line) is None


def test_bachelors_with_fields():
    edu = _edu("Bachelor's degree in Computer Science, IT, or a related field")
    assert edu.name == "Bachelor's degree" and edu.details["level"] == 1
    assert {"computer science", "it", "related"} <= set(edu.details["fields"])


def test_it_pronoun_is_not_a_field():
    edu = _edu("Degree in Finance; we value it highly")
    assert "it" not in edu.details["fields"] and "finance" in edu.details["fields"]


def test_masters_and_equivalence():
    edu = _edu("Master's degree in Information Systems or equivalent experience")
    assert edu.details["level"] == 2 and edu.details["equivalent_ok"]


def test_only_specific_degrees():
    edu = _edu("Only BCA/BBA/B.Com/B.Sc graduates")
    assert edu.details["only_specific"] and set(edu.details["specific_degrees"]) == {
        "business", "commerce", "computer applications", "science"}


def test_education_preferred_inline():
    assert _edu("A bachelor's degree is preferred").importance == Importance.PREFERRED


# ---- taxonomy file

def test_skills_file_validation(tmp_path):
    bad = tmp_path / "skills.yaml"
    bad.write_text("skills:\n  - {name: SQL, group: db, aliases: [sql]}\n  - {name: sql, group: db, aliases: [x]}\n")
    with pytest.raises(SkillsConfigError, match="duplicate"):
        load_skill_matcher(bad)
    with pytest.raises(SkillsConfigError, match="not found"):
        load_skill_matcher(tmp_path / "missing.yaml")
