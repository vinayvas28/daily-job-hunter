"""What every model provider shares: the analyzer interface, usage and errors.

The rest of the app talks only to an ``Analyzer``. Providers (local Ollama,
Anthropic Claude) differ in transport, never in the errors they raise or the
result they return, so the service, storage and dashboard don't change when
the provider does.

Errors:
  AnalysisRefused   - the model's safety layer declined.
  AnalysisFailed    - truncated/invalid output, or a problem a retry can't fix
                      (missing model, bad request, out of memory). Stored; not
                      retried automatically.
  AnalysisRetryable - temporary (server not running, busy, rate limit, network).
                      Nothing stored; the job is picked up next run.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.services.ai_analysis.prompts import PromptParts
from app.services.ai_analysis.schema import LanguageAnalysisOutput


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class AnalysisResponse:
    output: LanguageAnalysisOutput
    usage: Usage
    request_id: str | None = None
    duration_seconds: float | None = None


class AnalysisError(RuntimeError):
    def __init__(self, message: str, usage: Usage | None = None, request_id: str | None = None):
        super().__init__(message)
        self.usage = usage
        self.request_id = request_id


class AnalysisRefused(AnalysisError):
    pass


class AnalysisFailed(AnalysisError):
    pass


class AnalysisRetryable(AnalysisError):
    pass


class ConfigurationError(RuntimeError):
    pass


class Analyzer(Protocol):
    model_id: str  # stored with each analysis; a different model makes old scores stale

    def analyse(self, prompt: PromptParts) -> AnalysisResponse: ...

    def estimate_cost(self, usage: Usage) -> float: ...
