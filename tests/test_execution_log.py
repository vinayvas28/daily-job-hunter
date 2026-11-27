import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import ExecutionLog, ExecutionStatus, record_execution


def _rows(factory):
    with session_scope(factory) as s:
        return s.scalars(select(ExecutionLog)).all()


def test_success_is_recorded(session_factory):
    with record_execution(session_factory, "demo") as run:
        run.message = "done"
        run.details = {"n": 2}
    [row] = _rows(session_factory)
    assert row.status == ExecutionStatus.SUCCESS
    assert row.message == "done"
    assert row.details == {"n": 2}
    assert row.finished_at is not None


def test_failure_is_recorded_redacted_and_reraised(session_factory):
    with pytest.raises(RuntimeError):
        with record_execution(session_factory, "demo"):
            raise RuntimeError("could not email someone@example.com")
    [row] = _rows(session_factory)
    assert row.status == ExecutionStatus.FAILED
    assert "someone@example.com" not in row.message
    assert "RuntimeError" in row.message
    assert "traceback" in row.details


def test_running_row_exists_while_task_runs(session_factory):
    with record_execution(session_factory, "demo"):
        [row] = _rows(session_factory)
        assert row.status == ExecutionStatus.RUNNING
