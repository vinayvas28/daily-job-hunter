"""Anthropic Claude provider (paid API). Used when analysis.provider = anthropic.

Wraps one structured-output call and maps every failure onto the shared
errors in base.py. Haiku/Opus 5.5 have no server-side refusal fallback, so a
``refusal`` stop reason is detected here before reading content.
"""
from __future__ import annotations

import logging

import anthropic
import pydantic

from app.services.ai_analysis.base import (
    AnalysisFailed,
    AnalysisRefused,
    AnalysisResponse,
    AnalysisRetryable,
    ConfigurationError,
    Usage,
)
from app.services.ai_analysis.prompts import PromptParts
from app.services.ai_analysis.schema import LanguageAnalysisOutput
from app.settings import AnthropicProviderSection

logger = logging.getLogger(__name__)


def usage_from_response(usage) -> Usage:
    if usage is None:
        return Usage()
    return Usage(
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
        cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
        cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
    )


class ClaudeAnalyzer:
    def __init__(self, cfg: AnthropicProviderSection, api_key: str | None = None, client=None) -> None:
        """``client`` is injectable for tests; otherwise a real SDK client is built."""
        self.cfg = cfg
        self.model_id = cfg.model
        if client is None:
            if not api_key:
                raise ConfigurationError(
                    "ANTHROPIC_API_KEY is not set. Add it to .env (see .env.example); never put it in code."
                )
            # max_retries: the SDK retries 408/409/429/5xx and connection errors with backoff.
            client = anthropic.Anthropic(api_key=api_key, timeout=cfg.request_timeout_seconds, max_retries=3)
        self._client = client

    def estimate_cost(self, usage: Usage) -> float:
        p, per = self.cfg.pricing, 1_000_000
        return (
            usage.input_tokens * p.input_per_mtok / per
            + usage.cache_read_tokens * p.input_per_mtok * p.cache_read_multiplier / per
            + usage.cache_write_tokens * p.input_per_mtok * p.cache_write_multiplier / per
            + usage.output_tokens * p.output_per_mtok / per
        )

    def analyse(self, prompt: PromptParts) -> AnalysisResponse:
        content = [
            # Breakpoint after the candidate block: system + candidate are cached
            # and reused for every job in the run.
            {"type": "text", "text": prompt.candidate, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompt.job},
        ]
        return self._parse(prompt.system, content, LanguageAnalysisOutput)

    def complete_json(self, system_text: str, user: str, schema_cls: type[pydantic.BaseModel],
                      timeout: float | None = None) -> AnalysisResponse:
        """One call constrained to ``schema_cls`` (structured outputs). ``timeout`` in seconds."""
        return self._parse(system_text, [{"type": "text", "text": user}], schema_cls, timeout)

    def _parse(self, system_text: str, content: list[dict], schema_cls, timeout: float | None = None) -> AnalysisResponse:
        client = self._client.with_options(timeout=timeout) if timeout and hasattr(self._client, "with_options") \
            else self._client
        try:
            response = client.messages.parse(
                model=self.cfg.model,
                max_tokens=self.cfg.max_tokens,
                system=[{"type": "text", "text": system_text}],
                messages=[{"role": "user", "content": content}],
                thinking={"type": "adaptive"},
                output_config={"effort": self.cfg.effort},
                output_format=schema_cls,
            )
        except anthropic.RateLimitError as exc:
            raise AnalysisRetryable(f"rate limited: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:  # includes APITimeoutError
            raise AnalysisRetryable(f"connection error: {type(exc).__name__}") from exc
        except anthropic.APIStatusError as exc:
            request_id = exc.response.headers.get("request-id") if exc.response is not None else None
            if exc.status_code >= 500:
                raise AnalysisRetryable(f"API error {exc.status_code}", request_id=request_id) from exc
            # 400/401/403/404 etc.: retrying the same request won't help.
            raise AnalysisFailed(f"API error {exc.status_code}: {exc.message}", request_id=request_id) from exc
        except anthropic.APIResponseValidationError as exc:
            raise AnalysisFailed(f"response failed validation: {exc}") from exc
        except pydantic.ValidationError as exc:
            # parse() validates the JSON against LanguageAnalysisOutput and lets this propagate.
            raise AnalysisFailed(f"structured output did not match schema: {exc.error_count()} error(s)") from exc

        usage = usage_from_response(getattr(response, "usage", None))
        request_id = getattr(response, "_request_id", None)

        # Always branch on stop_reason before reading content.
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise AnalysisRefused(f"declined by safety classifier (category={category})", usage, request_id)
        if response.stop_reason == "max_tokens":
            raise AnalysisFailed(
                f"output truncated at max_tokens={self.cfg.max_tokens}; raise analysis.anthropic.max_tokens",
                usage, request_id,
            )
        output = getattr(response, "parsed_output", None)
        if output is None:
            raise AnalysisFailed(f"no structured output (stop_reason={response.stop_reason})", usage, request_id)
        return AnalysisResponse(output=output, usage=usage, request_id=request_id)
