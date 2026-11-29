"""Live activity logs: events, run context, email events, pruning."""
from sqlalchemy import select

from app.db import session_scope
from app.models import ActivityEvent, WatcherStatus


def test_activity_event_and_watcher_status_roundtrip(session_factory):
    with session_scope(session_factory) as s:
        s.add(ActivityEvent(stream="activity", level="info", kind="k", message="m"))
        s.add(WatcherStatus(id=1, checks_today=3))
    with session_scope(session_factory) as s:
        ev = s.scalars(select(ActivityEvent)).one()
        assert (ev.stream, ev.level, ev.kind, ev.message) == ("activity", "info", "k", "m")
        assert ev.details == {} and ev.at is not None
        assert s.get(WatcherStatus, 1).checks_today == 3
