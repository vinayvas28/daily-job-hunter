"""Orchestrates one discovery run across all configured boards."""
from __future__ import annotations

import logging
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable

from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope, utcnow
from app.services.job_discovery.boards import Board
from app.services.job_discovery.evaluation import Criteria, evaluate
from app.services.job_discovery.http import HttpClient, SourceError
from app.services.job_discovery.repository import DUPLICATE, NEW, UPDATED, deactivate_unseen, upsert_posting
from app.services.job_discovery.sources import SOURCE_CLASSES, JobSource
from app.models.activity import note

logger = logging.getLogger(__name__)


@dataclass
class BoardResult:
    company: str
    platform: str
    token: str
    fetched: int = 0
    kept: int = 0
    new: int = 0
    updated: int = 0
    duplicates: int = 0
    deactivated: int = 0
    parse_errors: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    error: str | None = None


@dataclass
class DiscoveryReport:
    boards: list[BoardResult] = field(default_factory=list)
    new_job_ids: list[int] = field(default_factory=list)
    dry_run: bool = False

    @property
    def failed(self) -> list[BoardResult]:
        return [b for b in self.boards if b.error]

    @property
    def all_failed(self) -> bool:
        return bool(self.boards) and len(self.failed) == len(self.boards)

    def total(self, attr: str) -> int:
        return sum(getattr(b, attr) for b in self.boards)

    def skipped_totals(self) -> dict[str, int]:
        totals: Counter[str] = Counter()
        for b in self.boards:
            totals.update(b.skipped)
        return dict(totals.most_common())

    def summary(self) -> dict:
        return {
            "dry_run": self.dry_run,
            "boards": len(self.boards),
            "boards_failed": len(self.failed),
            "fetched": self.total("fetched"),
            "kept": self.total("kept"),
            "new": self.total("new"),
            "updated": self.total("updated"),
            "duplicates": self.total("duplicates"),
            "deactivated": self.total("deactivated"),
            "parse_errors": self.total("parse_errors"),
            "skipped": self.skipped_totals(),
            "errors": {f"{b.platform}/{b.token}": b.error for b in self.failed},
            "per_board": [asdict(b) for b in self.boards if b.kept or b.error],
        }


class DiscoveryService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        http: HttpClient,
        criteria: Criteria,
        request_delay_seconds: float = 0.0,
        now: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.session_factory = session_factory
        self.criteria = criteria
        self.delay = request_delay_seconds
        self.now = now
        self.sleep = sleep
        self.sources: dict[str, JobSource] = {name: cls(http) for name, cls in SOURCE_CLASSES.items()}

    def run(self, boards: list[Board], dry_run: bool = False) -> DiscoveryReport:
        report = DiscoveryReport(dry_run=dry_run)
        active = [b for b in boards if b.enabled]
        note(f"Searching {len(active)} job boards", kind="searching")
        for i, board in enumerate(active):
            if i and self.delay:
                self.sleep(self.delay)
            report.boards.append(self._run_board(board, report, dry_run))
        return report

    def ingest(self, label: str, platform: str, postings: list[JobPosting], report: DiscoveryReport,
               dry_run: bool = False) -> BoardResult:
        """Postings from somewhere other than a job board (Naukri alert emails): the same rules and
        storage as discovery, but an alert lists only a few jobs, so nothing is ever closed because
        it wasn't mentioned."""
        result = BoardResult(label, platform, label)
        now = self.now()
        result.fetched = len(postings)
        skipped: Counter[str] = Counter()
        kept = []
        for posting in postings:
            ev = evaluate(posting, self.criteria, now)
            if ev.keep:
                kept.append((posting, ev))
            else:
                skipped[ev.reason] += 1
        result.kept, result.skipped = len(kept), dict(skipped)
        if dry_run:
            return result
        with session_scope(self.session_factory) as session:
            for posting, ev in kept:
                outcome, job = upsert_posting(session, posting, ev, now)
                if outcome == NEW:
                    result.new += 1
                    report.new_job_ids.append(job.id)
                elif outcome == UPDATED:
                    result.updated += 1
                elif outcome == DUPLICATE:
                    result.duplicates += 1
        return result

    def _run_board(self, board: Board, report: DiscoveryReport, dry_run: bool) -> BoardResult:
        result = BoardResult(board.company, board.platform, board.token)
        try:
            fetched = self.sources[board.platform].fetch(board)
        except SourceError as exc:
            result.error = str(exc)
            logger.error("Board %s/%s failed: %s", board.platform, board.token, exc)
            return result

        now = self.now()
        result.fetched = len(fetched.postings)
        result.parse_errors = fetched.parse_errors
        skipped: Counter[str] = Counter()
        kept = []
        for posting in fetched.postings:
            ev = evaluate(posting, self.criteria, now)
            if ev.keep:
                kept.append((posting, ev))
            else:
                skipped[ev.reason] += 1
        result.kept = len(kept)
        result.skipped = dict(skipped)

        if dry_run:
            return result

        with session_scope(self.session_factory) as session:
            closed = deactivate_unseen(session, board.platform, board.token, {p.external_id for p, _ in kept})
            revived: set[int] = set()
            for posting, ev in kept:
                outcome, job = upsert_posting(session, posting, ev, now)
                if outcome == NEW:
                    result.new += 1
                    report.new_job_ids.append(job.id)
                elif outcome == UPDATED:
                    result.updated += 1
                    revived.add(job.id)
                elif outcome == DUPLICATE:
                    result.duplicates += 1
            result.deactivated = len(closed - revived)
        logger.info("Board %s/%s: fetched=%d kept=%d new=%d",
                    board.platform, board.token, result.fetched, result.kept, result.new)
        return result
