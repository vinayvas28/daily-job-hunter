"""Local model provider via Ollama (free, runs on this machine). Default provider.

Ollama exposes a REST API on 127.0.0.1:11434. We call POST /api/chat with
``format`` set to the JSON schema of LanguageAnalysisOutput, so the model is
constrained to emit JSON of exactly that shape (grammar-constrained decoding),
then validate it with pydantic anyway.

Two local-model pitfalls handled here:
  * Context size: Ollama silently drops the start of a prompt that exceeds
    ``num_ctx`` (default 2-4K). Our prompt is ~4K tokens, so num_ctx is set
    explicitly and the prompt size is checked before sending.
  * Speed: on a CPU-only laptop one job can take minutes, so the timeout is long
    and the model is kept loaded between jobs (``keep_alive``) so the shared
    system+resume prefix can be reused from Ollama's prompt cache.
"""
from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit

import httpx
import pydantic

from app.services.ai_analysis.base import (
    AnalysisFailed,
    AnalysisResponse,
    AnalysisRetryable,
    Usage,
)
from app.services.ai_analysis.prompts import PromptParts
from app.services.ai_analysis.schema import LanguageAnalysisOutput
from app.settings import OllamaProviderSection

logger = logging.getLogger(__name__)

# Conservative: ~3 characters per token for English+code text. Overestimating
# the prompt size only makes the pre-check stricter, never lets truncation through.
CHARS_PER_TOKEN = 3
# Room the JSON answer needs inside num_ctx (it's typically 600-1,200 tokens).
OUTPUT_RESERVE_TOKENS = 2000


def is_local(base_url: str) -> bool:
    return (urlsplit(base_url).hostname or "") in {"127.0.0.1", "localhost", "::1"}


class OllamaAnalyzer:
    def __init__(self, cfg: OllamaProviderSection, transport: httpx.BaseTransport | None = None) -> None:
        self.cfg = cfg
        self.model_id = f"ollama:{cfg.model}"
        self._schema = LanguageAnalysisOutput.model_json_schema()
        self._client = httpx.Client(
            base_url=cfg.base_url,
            timeout=httpx.Timeout(cfg.request_timeout_seconds, connect=5.0),
            transport=transport,
        )
        if not is_local(cfg.base_url):
            logger.warning("Ollama base_url is not on this machine (%s): resume text will be sent there.",
                           urlsplit(cfg.base_url).hostname)

    def estimate_cost(self, usage: Usage) -> float:
        return 0.0  # runs locally

    def _system_prompt(self, prompt: PromptParts, schema: dict | None = None) -> str:
        # Ollama recommends also stating the schema in the prompt; `format` enforces it.
        return (
            f"{prompt.system}\n"
            "Respond with only a JSON object that matches this JSON schema:\n"
            f"{json.dumps(schema or self._schema, separators=(',', ':'))}"
        )

    def analyse(self, prompt: PromptParts) -> AnalysisResponse:
        return self.complete_json(prompt.system, f"{prompt.candidate}\n\n{prompt.job}", LanguageAnalysisOutput)

    def complete_json(self, system_text: str, user: str, schema_cls: type[pydantic.BaseModel],
                      timeout: float | None = None) -> AnalysisResponse:
        """One chat call constrained to ``schema_cls``'s JSON schema, validated with pydantic."""
        schema = schema_cls.model_json_schema()
        system = self._system_prompt(PromptParts(system_text, "", ""), schema)
        estimated = (len(system) + len(user)) // CHARS_PER_TOKEN
        if estimated + OUTPUT_RESERVE_TOKENS > self.cfg.num_ctx:
            raise AnalysisFailed(
                f"prompt (~{estimated} tokens) + answer won't fit num_ctx={self.cfg.num_ctx}; "
                "raise analysis.ollama.num_ctx (uses more RAM)"
            )

        body = {
            "model": self.cfg.model,
            "stream": False,
            "format": schema,
            "keep_alive": self.cfg.keep_alive,
            "options": {"num_ctx": self.cfg.num_ctx, "temperature": self.cfg.temperature},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.cfg.seed is not None:
            body["options"]["seed"] = self.cfg.seed
        if self.cfg.think is not None:
            body["think"] = self.cfg.think

        try:
            response = self._client.post("/api/chat", json=body,
                                         **({"timeout": httpx.Timeout(timeout, connect=5.0)} if timeout else {}))
        except httpx.ConnectError as exc:
            raise AnalysisRetryable(
                f"Ollama is not reachable at {self.cfg.base_url}. Start the Ollama app (or run `ollama serve`)."
            ) from exc
        except httpx.TimeoutException as exc:
            raise AnalysisRetryable(
                f"Ollama took longer than {timeout or self.cfg.request_timeout_seconds:g}s; "
                "close other apps or raise analysis.ollama.request_timeout_seconds"
            ) from exc
        except httpx.TransportError as exc:
            raise AnalysisRetryable(f"network error talking to Ollama: {type(exc).__name__}") from exc

        error_text = ""
        if response.status_code != 200:
            try:
                error_text = str(response.json().get("error", ""))[:300]
            except ValueError:
                error_text = response.text[:300]
        if response.status_code == 404:
            raise AnalysisFailed(f"model {self.cfg.model!r} is not installed: run `ollama pull {self.cfg.model}`")
        if response.status_code == 503:
            raise AnalysisRetryable(f"Ollama is busy: {error_text}")
        if response.status_code != 200:
            # e.g. 500 "model requires more system memory": a retry won't fix it.
            raise AnalysisFailed(f"Ollama error {response.status_code}: {error_text}")

        try:
            data = response.json()
        except ValueError as exc:
            raise AnalysisFailed("Ollama returned a non-JSON response") from exc

        usage = Usage(input_tokens=data.get("prompt_eval_count") or 0, output_tokens=data.get("eval_count") or 0)
        duration = (data.get("total_duration") or 0) / 1e9 or None

        if data.get("done_reason") == "length":
            raise AnalysisFailed(
                f"answer was cut off (context full at num_ctx={self.cfg.num_ctx}); raise analysis.ollama.num_ctx",
                usage,
            )
        content = ((data.get("message") or {}).get("content") or "").strip()
        if not content:
            raise AnalysisFailed("model returned an empty answer", usage)
        try:
            output = schema_cls.model_validate_json(content)
        except pydantic.ValidationError as exc:
            raise AnalysisFailed(f"answer did not match the schema: {exc.error_count()} error(s)", usage) from exc
        return AnalysisResponse(output=output, usage=usage, duration_seconds=duration)

    def installed_models(self) -> list[str]:
        """Names of models available in the local Ollama (raises AnalysisRetryable if not running)."""
        try:
            response = self._client.get("/api/tags", timeout=5.0)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise AnalysisRetryable(f"Ollama is not reachable at {self.cfg.base_url}") from exc
        return [m.get("name", "") for m in response.json().get("models", [])]
