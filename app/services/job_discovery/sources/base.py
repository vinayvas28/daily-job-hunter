"""Common behaviour for job sources."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from app.services.job_discovery.boards import Board
from app.services.job_discovery.http import HttpClient, SourceError
from app.services.job_discovery.posting import JobPosting

logger = logging.getLogger(__name__)


@dataclass
class FetchResult:
    postings: list[JobPosting] = field(default_factory=list)
    parse_errors: int = 0
    unlisted: int = 0


class JobSource(ABC):
    platform: ClassVar[str]

    def __init__(self, http: HttpClient) -> None:
        self.http = http

    @abstractmethod
    def fetch_raw(self, board: Board) -> list[dict[str, Any]]:
        """Return the raw job dicts for a board (may raise SourceError)."""

    @abstractmethod
    def parse(self, raw: dict[str, Any], board: Board) -> JobPosting | None:
        """Convert one raw job; return None to skip a job deliberately (e.g. unlisted)."""

    def fetch(self, board: Board) -> FetchResult:
        raw_jobs = self.fetch_raw(board)
        if not isinstance(raw_jobs, list):
            raise SourceError(f"{self.platform}/{board.token}: unexpected response shape")
        result = FetchResult()
        for raw in raw_jobs:
            try:
                posting = self.parse(raw, board)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                # One malformed job must not lose the whole board.
                result.parse_errors += 1
                logger.warning("%s/%s: could not parse a job (%s: %s)",
                               self.platform, board.token, type(exc).__name__, exc)
                continue
            if posting is None:
                result.unlisted += 1
            else:
                result.postings.append(posting)
        return result
