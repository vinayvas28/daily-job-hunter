import pytest

from app.services.profile import ProfileError, check_profile, load_profile_file
from app.settings import PROJECT_ROOT


def test_valid_profile_loads(profile_dict, write_profile):
    data = load_profile_file(write_profile(profile_dict))
    assert data.personal.full_name == "Test Candidate"
    assert data.preferences.hard_max_experience_years == 3  # default
    assert data.preferences.seniority_levels == ["entry", "associate", "junior"]


def test_missing_file_gives_helpful_message(tmp_path):
    with pytest.raises(ProfileError, match="profile.example.yaml"):
        load_profile_file(tmp_path / "nope.yaml")


def test_non_mapping_yaml_rejected(tmp_path):
    path = tmp_path / "p.yaml"
    path.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ProfileError, match="mapping"):
        load_profile_file(path)


@pytest.mark.parametrize(
    "mutate, expected_fragment",
    [
        (lambda d: d["personal"].update(full_name=""), "personal.full_name"),
        (lambda d: d["personal"].update(email="not-an-email"), "personal.email"),
        (lambda d: d.update(skils={}), "skils"),  # typo'd key rejected
        (lambda d: d["preferences"].update(primary_roles=[]), "preferences.primary_roles"),
        (lambda d: d["preferences"].update(min_experience_years=3, max_experience_years=1), "max_experience_years"),
        (lambda d: d["preferences"].update(max_experience_years=4), "hard_max_experience_years"),
        (lambda d: d["preferences"].update(secondary_roles=["solutions engineer"]), "both primary and secondary"),
        (lambda d: d["skills"].update(Tools=["python"]), "appears in both"),
        (lambda d: d["experience"][0].update(end_date="2020-01-01"), "end_date is before start_date"),
        (lambda d: d["preferences"].update(seniority_levels=["senior"]), "seniority_levels"),
    ],
)
def test_invalid_profiles_rejected_with_field_path(profile_dict, write_profile, mutate, expected_fragment):
    mutate(profile_dict)
    with pytest.raises(ProfileError) as excinfo:
        load_profile_file(write_profile(profile_dict))
    assert expected_fragment in str(excinfo.value)


def test_check_warns_about_missing_resume(profile_dict, write_profile):
    data = load_profile_file(write_profile(profile_dict))
    warnings = check_profile(data, PROJECT_ROOT).warnings
    assert any("Resume not found" in w for w in warnings)


def test_check_warns_resume_outside_private_dir(profile_dict, write_profile):
    profile_dict["resume_path"] = "C:/somewhere/else/resume.pdf"
    data = load_profile_file(write_profile(profile_dict))
    assert any("outside data/private" in w for w in check_profile(data, PROJECT_ROOT).warnings)


def test_example_profile_template_is_valid():
    load_profile_file(PROJECT_ROOT / "config" / "profile.example.yaml")
