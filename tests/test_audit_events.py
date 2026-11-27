"""The audit trail records every status change automatically, in the same transaction."""
import pytest
from sqlalchemy import select

from app.db import session_scope
from app.models import Application, ApplicationStatus, Job, JobEvent, JobStatus, audit_actor, record_execution, set_status
from tests.test_email_digest import add_job


def events(factory, job_id=1):
    with session_scope(factory) as s:
        return [(e.entity, e.from_status, e.to_status, e.actor, e.reason)
                for e in s.scalars(select(JobEvent).where(JobEvent.job_id == job_id).order_by(JobEvent.id))]


def test_creation_and_changes_are_logged_with_actor_and_reason(session_factory):
    add_job(session_factory, 1, score=80)
    with audit_actor("send_daily_digest"), session_scope(session_factory) as s:
        s.get(Job, 1).status = JobStatus.EMAILED
    with session_scope(session_factory) as s:
        set_status(s.get(Job, 1), JobStatus.APPLICATION_REQUESTED, "APPLY JOB-001 by email")
    log = events(session_factory)
    assert log[0][:3] == ("job", None, "DISCOVERED")
    assert log[-2] == ("job", "DISCOVERED", "EMAILED", "send_daily_digest", None)
    assert log[-1] == ("job", "EMAILED", "APPLICATION_REQUESTED", "manual", "APPLY JOB-001 by email")


def test_application_events_and_no_event_without_a_change(session_factory):
    add_job(session_factory, 1, score=80)
    with session_scope(session_factory) as s:
        s.add(Application(job_id=1, attempt=2, status=ApplicationStatus.AWAITING_APPROVAL, url="u"))
    with session_scope(session_factory) as s:
        app = s.scalars(select(Application)).one()
        app.status = ApplicationStatus.AWAITING_APPROVAL  # same value: not a change
        app.url = "v"
    with session_scope(session_factory) as s:
        rows = s.scalars(select(JobEvent).where(JobEvent.entity == "application")).all()
        assert [(r.to_status, r.attempt, r.application_id is not None) for r in rows] == [("AWAITING_APPROVAL", 2, True)]


def test_rolled_back_change_leaves_no_event(session_factory):
    add_job(session_factory, 1, score=80)
    before = len(events(session_factory))
    with pytest.raises(RuntimeError), session_scope(session_factory) as s:
        s.get(Job, 1).status = JobStatus.FAILED
        s.flush()
        raise RuntimeError("crash")
    assert len(events(session_factory)) == before


def test_task_runs_set_the_actor(session_factory):
    add_job(session_factory, 1, score=80)
    with record_execution(session_factory, "submit_approved"), session_scope(session_factory) as s:
        s.get(Job, 1).status = JobStatus.FAILED
    assert events(session_factory)[-1][3] == "submit_approved"


def test_new_application_event_keeps_its_reason_even_with_autoflush(session_factory):
    """Regression (live JOB-005): the attempt's first event had no reason because s.get() autoflushed it."""
    from app.models import JobEvent

    add_job(session_factory, 1, score=80)
    with session_scope(session_factory) as s:
        app = Application(job_id=1, attempt=1, status=ApplicationStatus.NEEDS_INPUT, url="u")
        app._audit_reason = "prepared (attempt 1): NEEDS_INPUT"
        s.add(app)
        s.get(Job, 1)  # may autoflush
    with session_scope(session_factory) as s:
        ev = s.scalars(select(JobEvent).where(JobEvent.entity == "application")).one()
        assert ev.reason == "prepared (attempt 1): NEEDS_INPUT"
