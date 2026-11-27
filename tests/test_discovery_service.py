"""End-to-end discovery over fixture boards (fake HTTP, temp DB)."""
from datetime import timedelta

import httpx
from sqlalchemy import select

from app.db import session_scope
from app.models import Job
from app.services.job_discovery.evaluation import SkipReason
from app.services.job_discovery.service import DiscoveryService
from tests.discovery_helpers import BOARDS, FIXED_NOW, fixture_http, make_criteria


def _service(session_factory, http=None, now=FIXED_NOW):
    return DiscoveryService(session_factory, http or fixture_http(), make_criteria(), now=lambda: now)


def _jobs(factory):
    with session_scope(factory) as s:
        return {j.title: j for j in s.scalars(select(Job)).all()}


def test_full_run_applies_every_rule(session_factory):
    report = _service(session_factory).run(list(BOARDS.values()))
    gh, lever, ashby = report.boards

    assert gh.fetched == 7 and gh.parse_errors == 1
    assert gh.skipped == {
        SkipReason.SENIORITY: 1,    # Senior Support Engineer
        SkipReason.TITLE: 1,        # Account Executive
        SkipReason.LOCATION: 1,     # Solutions Engineer, New York
        SkipReason.EXPERIENCE: 1,   # Customer Success Engineer, 5+ years
        SkipReason.STALE: 1,        # Implementation Consultant, Sept
    }
    assert gh.kept == 2 and gh.new == 1 and gh.duplicates == 1  # TSE in Bengaluru + Hyderabad
    assert lever.new == 2
    assert ashby.new == 1 and ashby.skipped == {SkipReason.LOCATION: 1}  # Remote - US

    jobs = _jobs(session_factory)
    assert set(jobs) == {
        "Technical Support Engineer", "Application Support Engineer",
        "Product Support Specialist", "Associate Technical Consultant",
    }
    tse = jobs["Technical Support Engineer"]
    assert tse.alternate_locations == ["Hyderabad, India"]
    assert tse.url == "https://www.example-co.test/careers/job?gh_jid=1001"  # tracking params removed
    assert tse.experience_min_years == 2
    assert tse.preferred_location_rank == 2  # Bengaluru
    assert tse.status == "DISCOVERED"
    assert jobs["Product Support Specialist"].location_category == "remote_unspecified"
    assert jobs["Application Support Engineer"].salary_currency == "INR"
    assert jobs["Associate Technical Consultant"].matched_role == "Associate Technical Consultant"
    assert sorted(report.new_job_ids) == sorted(j.id for j in jobs.values())


def test_second_run_is_idempotent(session_factory):
    _service(session_factory).run(list(BOARDS.values()))
    report = _service(session_factory, now=FIXED_NOW + timedelta(hours=1)).run(list(BOARDS.values()))
    assert report.total("new") == 0
    assert report.total("updated") == 4
    assert len(_jobs(session_factory)) == 4


def test_dry_run_writes_nothing(session_factory):
    report = _service(session_factory).run(list(BOARDS.values()), dry_run=True)
    assert report.total("kept") == 5
    assert _jobs(session_factory) == {}


def test_failed_board_is_reported_and_does_not_stop_others(session_factory):
    http = fixture_http(**{"api.lever.co": httpx.Response(503)})
    report = _service(session_factory, http).run(list(BOARDS.values()))
    assert [b.platform for b in report.failed] == ["lever"]
    assert "HTTP 503" in report.failed[0].error
    assert not report.all_failed
    assert report.total("new") == 2  # greenhouse + ashby still stored


def test_all_failed_flag(session_factory):
    down = httpx.Response(503)
    http = fixture_http(**{h: down for h in ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com")})
    assert _service(session_factory, http).run(list(BOARDS.values())).all_failed


def test_jobs_that_disappear_are_deactivated_only_after_successful_fetch(session_factory):
    _service(session_factory).run([BOARDS["lever"]])

    # Board fetch fails: nothing must be deactivated.
    _service(session_factory, fixture_http(**{"api.lever.co": httpx.Response(500)})).run([BOARDS["lever"]])
    assert all(j.is_active for j in _jobs(session_factory).values())

    # Board succeeds but one posting is gone: only that one is deactivated.
    from tests.discovery_helpers import fixture_json

    remaining = [fixture_json("lever_board.json")[0]]
    report = _service(session_factory, fixture_http(**{"api.lever.co": httpx.Response(200, json=remaining)})).run(
        [BOARDS["lever"]]
    )
    assert report.boards[0].deactivated == 1
    jobs = _jobs(session_factory)
    assert jobs["Application Support Engineer"].is_active
    assert not jobs["Product Support Specialist"].is_active


def test_collapsed_duplicate_takes_over_when_primary_closes(session_factory):
    from tests.discovery_helpers import fixture_json

    _service(session_factory).run([BOARDS["greenhouse"]])
    data = fixture_json("greenhouse_board.json")
    data["jobs"] = [j for j in data["jobs"] if j["id"] != 1001]  # Bengaluru posting closes
    http = fixture_http(**{"boards-api.greenhouse.io": httpx.Response(200, json=data)})
    report = _service(session_factory, http).run([BOARDS["greenhouse"]])
    assert report.boards[0].deactivated == 0  # closed and immediately taken over, in one run
    tse = _jobs(session_factory)["Technical Support Engineer"]
    assert tse.is_active
    assert tse.external_id == "1006"
    assert tse.location == "Hyderabad, India"


def test_disabled_boards_are_skipped(session_factory):
    disabled = BOARDS["lever"].model_copy(update={"enabled": False})
    report = _service(session_factory).run([disabled])
    assert report.boards == []
