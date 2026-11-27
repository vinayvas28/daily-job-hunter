import pytest

from app.services.job_discovery.experience import extract_experience


@pytest.mark.parametrize(
    "description, lo, hi",
    [
        ("We need 2+ years of experience in support.", 2, None),
        ("Experience: 1-3 years", 1, 3),
        ("1–3 yrs of relevant experience", 1, 3),
        ("0 to 2 years of experience", 0, 2),
        ("Minimum 3 years of experience with SQL", 3, None),
        ("at least two years of professional experience", 2, None),
        ("Two (2) years of experience in IT", 2, None),
        ("three to five years of experience", 3, 5),
        ("5+ years of experience in sales; 2+ years experience with SQL", 2, None),  # lenient: smallest
        ("Freshers are welcome to apply", 0, None),
    ],
)
def test_extracts(description, lo, hi):
    req = extract_experience("Support Engineer", description)
    assert req.min_years == lo
    assert req.max_years == hi


@pytest.mark.parametrize(
    "description",
    [
        "Founded 10 years ago, we serve 2,000 customers.",   # no 'experience' nearby
        "We have grown 300% in 3 years.",
        "Our 100 years of history",
        "",
    ],
)
def test_ignores_non_requirements(description):
    assert extract_experience("Support Engineer", description).min_years is None


def test_title_requirement_without_context_word():
    req = extract_experience("Senior Customer Success Manager - (4 to 8 years)", "")
    assert (req.min_years, req.max_years) == (4, 8)


def test_snippet_recorded():
    req = extract_experience("X", "Requirements: 2+ years of experience in technical support roles.")
    assert "2+ years" in req.text
