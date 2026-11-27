from click.testing import CliRunner
from sqlalchemy import select

from app.cli import Context, cli
from app.db import session_scope
from app.models import ExecutionLog


def _run(settings, *args):
    return CliRunner().invoke(cli, list(args), obj=Context(settings))


def test_init_db_then_import_and_show(settings, profile_dict, write_profile):
    assert _run(settings, "init-db").exit_code == 0

    path = write_profile(profile_dict)
    result = _run(settings, "import-profile", "--path", str(path))
    assert result.exit_code == 0, result.output
    assert "3 skills" in result.output
    assert "Resume not found" in result.output  # fixture points at a missing PDF

    result = _run(settings, "show-profile")
    assert result.exit_code == 0
    assert "Technical Support Engineer" in result.output


def test_import_records_execution_log(settings, session_factory, profile_dict, write_profile):
    ctx = Context(settings)
    ctx._factory = session_factory
    result = CliRunner().invoke(cli, ["import-profile", "--path", str(write_profile(profile_dict))], obj=ctx)
    assert result.exit_code == 0, result.output
    with session_scope(session_factory) as s:
        [row] = s.scalars(select(ExecutionLog)).all()
        assert row.task_name == "import_profile"
        assert row.status == "SUCCESS"
        assert row.details["counts"]["skills"] == 3


def test_invalid_profile_exits_nonzero(settings, profile_dict, write_profile):
    profile_dict["personal"]["email"] = "bad"
    result = _run(settings, "validate-profile", "--path", str(write_profile(profile_dict)))
    assert result.exit_code == 1
    assert "personal.email" in result.output


def test_show_profile_without_import_fails(settings, session_factory):
    ctx = Context(settings)
    ctx._factory = session_factory
    result = CliRunner().invoke(cli, ["show-profile"], obj=ctx)
    assert result.exit_code == 1
    assert "import-profile" in result.output
