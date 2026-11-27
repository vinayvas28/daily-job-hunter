import httpx
import pytest

from app.services.job_discovery.http import BoardNotFound, HttpClient, SourceError
from app.services.job_discovery.sources import AshbySource, GreenhouseSource, LeverSource
from tests.discovery_helpers import BOARDS, fixture_http


def test_greenhouse_parsing():
    result = GreenhouseSource(fixture_http()).fetch(BOARDS["greenhouse"])
    assert result.parse_errors == 1  # job 1007 has no title
    first = result.postings[0]
    assert first.external_id == "1001"
    assert first.company == "Example Co"  # from config, not the API
    assert first.locations == ["Bengaluru", "Bengaluru, Karnataka, India"]
    assert "Help customers & partners." in first.description
    assert "alert(1)" not in first.description
    assert first.posted_at.isoformat() == "2026-11-20T14:00:00+00:00"  # -05:00 -> UTC
    assert first.department == "Support"


def test_lever_parsing():
    result = LeverSource(fixture_http()).fetch(BOARDS["lever"])
    a, b = result.postings
    assert a.locations == ["Gurgaon", "India"]
    assert "Requirements\n- 1-3 years of experience" in a.description
    assert a.salary.currency == "INR" and a.salary.min_amount == 600000
    assert a.salary.text == "INR 600,000–900,000 per-year-salary"
    assert a.apply_url.endswith("/apply")
    assert b.is_remote and b.locations == ["Remote"]


def test_ashby_parsing_skips_unlisted():
    result = AshbySource(fixture_http()).fetch(BOARDS["ashby"])
    assert result.unlisted == 1
    titles = [p.title for p in result.postings]
    assert titles == ["Associate Technical Consultant", "GRC Analyst"]
    consultant = result.postings[0]
    assert consultant.locations == ["Pune", "Bengaluru", "India"]
    assert consultant.salary.text == "₹8L – ₹12L"


def test_unexpected_shape_raises():
    http = fixture_http(**{"api.lever.co": httpx.Response(200, json={"not": "a list"})})
    with pytest.raises(SourceError, match="unexpected response shape"):
        LeverSource(http).fetch(BOARDS["lever"])


# ---- HttpClient behaviour


def _client(responses, sleeps=None):
    calls = iter(responses)

    def handler(request):
        item = next(calls)
        if isinstance(item, Exception):
            raise item
        return item

    return HttpClient(transport=httpx.MockTransport(handler), max_retries=2,
                      sleep=(sleeps.append if sleeps is not None else (lambda s: None)))


def test_retries_transient_errors_then_succeeds():
    sleeps = []
    client = _client([httpx.Response(503), httpx.ConnectTimeout("t"), httpx.Response(200, json=[1])], sleeps)
    assert client.get_json("https://x.test/") == [1]
    assert sleeps == [1.0, 2.0]  # exponential backoff


def test_honours_retry_after_capped():
    sleeps = []
    client = _client([httpx.Response(429, headers={"Retry-After": "120"}), httpx.Response(200, json={})], sleeps)
    client.get_json("https://x.test/")
    assert sleeps == [30.0]


def test_gives_up_after_max_retries():
    client = _client([httpx.Response(500)] * 3)
    with pytest.raises(SourceError, match="HTTP 500 after 3 attempts"):
        client.get_json("https://x.test/")


def test_404_is_board_not_found_without_retry():
    client = _client([httpx.Response(404)])
    with pytest.raises(BoardNotFound):
        client.get_json("https://x.test/")


def test_invalid_json():
    client = _client([httpx.Response(200, text="<html>")])
    with pytest.raises(SourceError, match="not valid JSON"):
        client.get_json("https://x.test/")


def test_user_agent_contains_no_personal_data():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(200, json=[])

    HttpClient(transport=httpx.MockTransport(handler)).get_json("https://x.test/")
    assert seen["user-agent"].startswith("DailyJobHunter/")
    assert "@" not in seen["user-agent"]
