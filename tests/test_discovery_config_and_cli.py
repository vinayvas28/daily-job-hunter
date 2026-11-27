import pytest
from click.testing import CliRunner

from app.cli import Context, cli
from app.db import session_scope
from app.models import Job
from app.services.job_discovery.boards import BoardsConfigError, load_boards
from app.services.profile import load_profile_file, upsert_profile
from app.settings import PROJECT_ROOT


def test_real_companies_file_is_valid():
    boards = load_boards(PROJECT_ROOT / "config" / "companies.yaml")
    assert len(boards) >= 50
    assert {b.platform for b in boards} == {"greenhouse", "lever", "ashby"}


@pytest.mark.parametrize(
    "content, match",
    [
        ("boards:\n  - {company: A, platform: workday, token: a}\n", "platform"),
        ("boards:\n  - {company: A, platform: lever, token: '../../etc'}\n", "token"),
        ("boards:\n  - {company: A, platform: lever, token: a}\n  - {company: B, platform: lever, token: A}\n", "duplicate"),
        ("boards: []\n", "boards"),
    ],
)
def test_invalid_boards_file(tmp_path, content, match):
    path = tmp_path / "companies.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(BoardsConfigError, match=match):
        load_boards(path)


def test_discover_jobs_requires_profile(settings, session_factory):
    ctx = Context(settings)
    ctx._factory = session_factory
    result = CliRunner().invoke(cli, ["discover-jobs", "--company", "mongodb", "--dry-run"], obj=ctx)
    assert result.exit_code == 1
    assert "import-profile" in result.output


def test_discover_jobs_unknown_company(settings, session_factory, profile_dict, write_profile):
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    ctx = Context(settings)
    ctx._factory = session_factory
    result = CliRunner().invoke(cli, ["discover-jobs", "--company", "no-such-board"], obj=ctx)
    assert result.exit_code == 1
    assert "No configured board" in result.output


def test_list_jobs_empty(settings, session_factory):
    ctx = Context(settings)
    ctx._factory = session_factory
    result = CliRunner().invoke(cli, ["list-jobs"], obj=ctx)
    assert "No jobs stored yet" in result.output


def test_public_id_roundtrip():
    job = Job(id=7)
    assert job.public_id == "JOB-007"
    assert Job.parse_public_id("job-007") == 7
    assert Job.parse_public_id("JOB-1234") == 1234
    assert Job.parse_public_id("JOB-") is None
    assert Job.parse_public_id("7") is None
