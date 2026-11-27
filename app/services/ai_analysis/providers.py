"""Build the configured analyzer (the only place that knows provider names)."""
from __future__ import annotations

from app.services.ai_analysis.base import Analyzer
from app.settings import AnalysisSection


def make_analyzer(cfg: AnalysisSection, anthropic_api_key: str | None = None) -> Analyzer:
    if cfg.provider == "ollama":
        from app.services.ai_analysis.ollama_client import OllamaAnalyzer

        return OllamaAnalyzer(cfg.ollama)
    from app.services.ai_analysis.claude_client import ClaudeAnalyzer

    return ClaudeAnalyzer(cfg.anthropic, api_key=anthropic_api_key)


def configured_model_id(cfg: AnalysisSection) -> str:
    """The model_id the configured analyzer will record (without constructing it)."""
    return f"ollama:{cfg.ollama.model}" if cfg.provider == "ollama" else cfg.anthropic.model
