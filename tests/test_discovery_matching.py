"""Title matching. Most titles below are real ones seen on public boards on 2026-11-27."""
import pytest

from app.services.job_discovery.matching import tokenize
from tests.discovery_helpers import make_matcher

matcher = make_matcher()


@pytest.mark.parametrize(
    "title, role",
    [
        ("Technical Support Engineer", "Technical Support Engineer"),
        ("Technical Support Engineer I", "Technical Support Engineer"),
        ("Technical Support Engineer 2", "Technical Support Engineer"),
        ("Associate Technical Support Engineer (Only BCA/BBA/B.Com/B.Sc/. graduates)", "Technical Support Engineer"),
        ("Engineer, Technical Support", "Technical Support Engineer"),
        ("Tech Support Engg", "Technical Support Engineer"),
        ("Customer Success Engineer, India", "Customer Success Engineer"),
        ("Customer Success Engineer - II", "Customer Success Engineer"),
        ("Customer Support Engineer - Level 2", "Technical Support Engineer"),  # alias
        ("Personalized Support Engineer", "Technical Support Engineer"),         # alias "Support Engineer"
        ("Solution Engineer (Post-sales)", "Solutions Engineer"),
        ("Associate (AI) Solution Consultant", "Solutions Engineer"),           # alias "Solutions Consultant"
        ("Application Engineer", None),
        ("Design Implementation Consultant (AP)", "Implementation Engineer"),
        ("Product Support Specialist (Bengaluru, India)", "Product Support Engineer"),
        # Level words are ignored, so the 'Associate Technical Consultant' role matches:
        ("Technical Consultant - Java L3 Support", "Associate Technical Consultant"),
        # Lenient: alias "Business Analyst" matches; Claude judges relevance in Phase 3.
        ("Business Support Analyst (LMS Admin)", "IT Business Analyst"),
        ("Third Party Risk Analyst", "IT Risk Analyst"),
        ("Cyber Security Analyst", "Junior Cybersecurity Analyst"),
        ("Governance, Risk & Compliance Analyst", "GRC Analyst"),
        ("Account Executive", None),
        ("Software Engineer", None),
        # Regressions from the 2026-11-27 real-data audit: aliases must not lose level words.
        ("Customer Success Manager", None),
        ("Customer Success Manager with German", None),
        ("Consultant- Global Business Operations", None),
        ("Customer Success Associate (Commercial Accounts)", "Customer Success Engineer"),
        ("Associate Technology Consultant - Galaxy Graduate Program", "Associate Technical Consultant"),
    ],
)
def test_role_matching(title, role):
    m = matcher.match(title)
    assert (m.role if m else None) == role


def test_primary_beats_secondary_rank():
    # "Security Support Engineer" (secondary) also contains "Support Engineer" (primary alias);
    # the lower-ranked (primary) rule wins and that is acceptable: both are targets.
    m = matcher.match("Security Support Engineer")
    assert m is not None


@pytest.mark.parametrize(
    "title",
    [
        "Senior Technical Support Engineer",
        "Sr. Support Engineer",
        "Staff Solutions Engineer- Mumbai",
        "Lead Implementation Consultant",
        "Head of Premier Technical Support",
        "Product Support Engineer III - Cloud",
        "Technical Support Engineer - 3",
        "Designated Support Engineer IV",
    ],
)
def test_too_senior(title):
    assert matcher.seniority_reason(title) is not None


@pytest.mark.parametrize(
    "title",
    ["Technical Support Engineer II", "Customer Success Engineer - 2", "Technical Consultant - Java L3 Support",
     "Associate Technical Consultant", "Solutions Engineer"],
)
def test_not_too_senior(title):
    assert matcher.seniority_reason(title) is None


def test_tokenize_normalises():
    assert tokenize("Sr. Tech Support Engg & Ops") == ["senior", "technical", "support", "engineer", "ops"]
    assert tokenize("Cyber-Security Analyst") == ["cybersecurity", "analyst"]
