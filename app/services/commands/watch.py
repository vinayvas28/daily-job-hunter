"""Near-real-time replies: notice a new emailed command within seconds and start the usual run.

The watcher does NOT process commands itself. It only answers "is there a reply from you that hasn't
been handled yet?" (the same Gmail query and the same handled-ids check as ``ReplyProcessor``) and,
if so, starts the existing ``run-replies`` (normally by starting the scheduled email-commands task
now). Verification, parsing, execution, audit and replies all stay in the one code path they have
always used, and the 15-minute schedule remains as a safety net.

Why polling and not Gmail push notifications? Push needs a Google Cloud Pub/Sub topic plus either a
public web address or a second subscriber; a cheap list call every ~20 seconds gives the same
experience on a laptop with nothing extra to set up (Gmail's quota allows far more).

Rules that keep it safe and quiet:
  * a reply triggers at most ONE run from the watcher; if that run doesn't record it (for instance an
    email sent by the app itself, which is never treated as a command), the scheduled run still sees it
  * nothing is started while a reply run is already going (scheduled, dashboard or terminal); the
    watcher simply checks again on the next poll
  * any error (offline, Gmail hiccup, expired sign-in) is logged and retried with growing pauses; the
    watcher never stops because of one failure
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.models import ExecutionLog, ExecutionStatus
from app.models.activity import Level, heartbeat, watch_event
from app.services.commands.service import known_message_ids

logger = logging.getLogger(__name__)

# The execution-log names written by the steps of run-replies (see task_runner.TASKS["replies"]).
REPLY_RUN_TASKS = ("process_replies", "prepare_applications", "submit_approved")


def reply_run_in_progress(session_factory: sessionmaker[Session], stale_hours: int) -> bool:
    """True if a step of run-replies is recorded as RUNNING (from any starter) and isn't stale."""
    cutoff = utcnow() - timedelta(hours=stale_hours)
    with session_scope(session_factory) as s:
        for started in s.scalars(select(ExecutionLog.started_at).where(
                ExecutionLog.status == ExecutionStatus.RUNNING, ExecutionLog.task_name.in_(REPLY_RUN_TASKS))):
            if started.tzinfo is None:
                started = started.replace(tzinfo=cutoff.tzinfo)
            if started > cutoff:
                return True
    return False


class ReplyWatcher:
    def __init__(self, session_factory: sessionmaker[Session], authorised: str, lookback_days: int, limit: int,
                 connect_inbox: Callable[[], object], trigger: Callable[[], str], busy: Callable[[], bool],
                 interval_seconds: float, max_backoff_seconds: float = 300,
                 sleep: Callable[[float], None] = time.sleep, tz_name: str = "Asia/Kolkata") -> None:
        self.factory = session_factory
        self.authorised = authorised
        self.lookback_days = lookback_days
        self.limit = limit
        self._connect = connect_inbox
        self._trigger = trigger
        self._busy = busy
        self.interval = interval_seconds
        self.max_backoff = max_backoff_seconds
        self._sleep = sleep
        self.tz_name = tz_name
        self._busy_noted = False   # one "busy" event per busy stretch, not one every poll
        self._inbox = None
        self._triggered: set[str] = set()   # replies a watcher-started run has already been asked to handle

    def poll_once(self) -> list[str]:
        """One check. Returns the new reply ids a run was started for ([] if none or if busy)."""
        if self._inbox is None:
            self._inbox = self._connect()
        ids = self._inbox.list_candidates(self.authorised, self.lookback_days, self.limit)
        known = known_message_ids(self.factory)
        self._triggered = {i for i in self._triggered if i in ids and i not in known}
        new = [i for i in ids if i not in known and i not in self._triggered]
        if not new:
            self._busy_noted = False
            self._beat("nothing new")
            return []
        if self._busy():
            logger.info("New reply seen; a reply run is already going, checking again shortly")
            if not self._busy_noted:
                watch_event(self.factory, "New reply seen; a reply run is already going, will check again",
                            kind="watch_busy")
                self._busy_noted = True
            self._beat("busy")
            return []
        self._busy_noted = False
        how = self._trigger()
        self._triggered |= set(new)
        logger.info("New reply from you (%d message(s)): started the reply run (%s)", len(new), how)
        watch_event(self.factory, f"New reply from you ({len(new)}): started the reply run ({how})",
                    kind="watch_trigger", level=Level.SUCCESS)
        self._beat("triggered", triggered=True)
        return new

    def _beat(self, result: str, **kw) -> None:
        heartbeat(self.factory, result, tz_name=self.tz_name, **kw)

    def run(self, max_polls: int | None = None) -> None:
        """Poll forever (or ``max_polls`` times, for tests). Errors never end the loop."""
        delay = self.interval
        polls = 0
        failures = 0
        logger.info("Watching for emailed commands every %ss", self.interval)
        self._beat("started", started=True)
        watch_event(self.factory, f"Email watcher started (checks every {int(self.interval)}s)", kind="watch_started")
        while max_polls is None or polls < max_polls:
            polls += 1
            try:
                self.poll_once()
                delay = self.interval
                if failures:
                    watch_event(self.factory, f"Recovered after {failures} failed check(s)", kind="watch_recovered",
                                level=Level.SUCCESS)
                    failures = 0
            except Exception as exc:  # noqa: BLE001 - offline, Gmail errors, a locked DB: wait and retry
                self._inbox = None    # reconnect next time (fresh credentials)
                failures += 1
                delay = min(max(delay * 2, self.interval), self.max_backoff)
                logger.warning("Reply watcher check failed (%s: %s); retrying in %ss",
                               type(exc).__name__, exc, int(delay))
                problem = f"{type(exc).__name__}: {exc}"
                self._beat("error", error=problem)
                watch_event(self.factory, f"Check failed ({problem}); retrying in {int(delay)}s", kind="watch_error",
                            level=Level.WARNING)
            if max_polls is None or polls < max_polls:
                self._sleep(delay)
