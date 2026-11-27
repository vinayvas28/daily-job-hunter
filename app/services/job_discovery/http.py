"""HTTP client shared by all job sources.

Centralises the networking rules: timeouts, a neutral User-Agent with no
personal data, retries with exponential backoff on transient failures
(429/5xx/network errors) and clear error types for the caller.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "DailyJobHunter/0.2 (personal job search tool)"
MAX_RETRY_AFTER_SECONDS = 30.0


class SourceError(RuntimeError):
    """A job board could not be fetched or understood."""


class BoardNotFound(SourceError):
    """The board token does not exist on that platform (HTTP 404)."""


class HttpClient:
    def __init__(
        self,
        timeout: float = 20.0,
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self._sleep = sleep
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            follow_redirects=True,
            transport=transport,
        )

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None:
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                return min(float(retry_after), MAX_RETRY_AFTER_SECONDS)
        return self.backoff_seconds * (2**attempt)

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        attempts = self.max_retries + 1
        for attempt in range(attempts):
            last_try = attempt == attempts - 1
            try:
                response = self._client.get(url, params=params)
            except httpx.TransportError as exc:  # includes timeouts
                if last_try:
                    raise SourceError(f"network error after {attempts} attempts: {type(exc).__name__}") from exc
                delay = self._retry_delay(attempt, None)
                logger.warning("Network error for %s (%s); retrying in %.1fs", url, type(exc).__name__, delay)
                self._sleep(delay)
                continue

            status = response.status_code
            if status == 404:
                raise BoardNotFound(f"board not found (HTTP 404): {url}")
            if status == 429 or status >= 500:
                if last_try:
                    raise SourceError(f"HTTP {status} after {attempts} attempts: {url}")
                delay = self._retry_delay(attempt, response)
                logger.warning("HTTP %s for %s; retrying in %.1fs", status, url, delay)
                self._sleep(delay)
                continue
            if status != 200:
                raise SourceError(f"unexpected HTTP {status}: {url}")
            try:
                return response.json()
            except ValueError as exc:
                raise SourceError(f"response is not valid JSON: {url}") from exc
        raise AssertionError("unreachable")  # pragma: no cover
