import pytest

from app.services.job_discovery.location import LocationCategory as C
from app.services.job_discovery.location import assess_location

PREF = ["Gurugram", "Delhi NCR", "Bengaluru", "Hyderabad", "Pune"]


@pytest.mark.parametrize(
    "locations, remote, category, rank",
    [
        (["Bengaluru"], False, C.INDIA, 2),
        (["Bangalore, Karnataka"], False, C.INDIA, 2),
        (["Gurgaon"], False, C.INDIA, 0),
        (["Noida, Uttar Pradesh, India"], False, C.INDIA, 1),      # Noida counts as Delhi NCR
        (["Mohali, Punjab, India"], False, C.INDIA, None),           # India, not a preferred city
        (["New York City", "Bengaluru, Karnataka, India"], False, C.INDIA, 2),
        (["Remote - India"], True, C.REMOTE_INDIA, None),
        (["Remote", "APAC"], True, C.REMOTE_GLOBAL, None),
        (["Anywhere"], True, C.REMOTE_GLOBAL, None),
        (["Remote"], True, C.REMOTE_UNSPECIFIED, None),
        (["Remote - US"], True, C.REMOTE_OTHER, None),
        (["Remote", "United States"], True, C.REMOTE_OTHER, None),
        (["Remote (EMEA)"], False, C.REMOTE_OTHER, None),            # "remote" in text counts
        # Regressions from the real-data audit: places a country list would miss.
        (["Remote - CA; Remote - Chicago; Remote - Houston", "Remote - CA"], True, C.REMOTE_OTHER, None),
        (["Bulgaria"], True, C.REMOTE_OTHER, None),
        (["UK - Remote Zone 1 (Job Requisitions Only)"], True, C.REMOTE_OTHER, None),
        (["Remote-Jakarta", "Indonesia"], True, C.REMOTE_OTHER, None),
        (["Remote - USA", "Office - Hyderabad, India"], True, C.REMOTE_INDIA, 3),
        (["Fully Remote"], True, C.REMOTE_UNSPECIFIED, None),
        (["San Francisco, California", "United States"], False, C.OTHER, None),
        (["Singapore"], False, C.OTHER, None),
        ([], False, C.OTHER, None),
    ],
)
def test_assess_location(locations, remote, category, rank):
    result = assess_location(locations, remote, PREF)
    assert result.category == category
    assert result.preferred_rank == rank
    assert result.eligible == (category not in {C.OTHER, C.REMOTE_OTHER})


def test_word_boundaries_avoid_false_matches():
    # "Indianapolis" contains "india"; "Pune" must not match inside other words.
    assert assess_location(["Indianapolis, IN"], False, PREF).category == C.OTHER


def test_remote_not_allowed():
    assert not assess_location(["Remote - India"], True, PREF, remote_allowed=False).eligible
    assert assess_location(["Pune"], False, PREF, remote_allowed=False).eligible
