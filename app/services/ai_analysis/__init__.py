"""Module C: hybrid job analysis.

Python verifies requirements and computes the score (requirements.py, facts.py,
scoring.py); a language model (local Ollama by default) only writes
descriptive text, which is grounding-checked (grounding.py).
"""
from app.services.ai_analysis.base import (
    AnalysisError,
    AnalysisFailed,
    AnalysisRefused,
    AnalysisResponse,
    AnalysisRetryable,
    Analyzer,
    ConfigurationError,
    Usage,
)
from app.services.ai_analysis.providers import configured_model_id, make_analyzer
from app.services.ai_analysis.resume import ResumeError
from app.services.ai_analysis.schema import LanguageAnalysisOutput
from app.services.ai_analysis.scoring import SCORING_VERSION, Status
from app.services.ai_analysis.service import (
    PYTHON_ONLY,
    AnalysisRunReport,
    AnalysisService,
    CandidateContext,
    current_analysis,
    load_candidate,
)
from app.services.ai_analysis.skills import SkillsConfigError

__all__ = [
    "PYTHON_ONLY",
    "SCORING_VERSION",
    "AnalysisError",
    "AnalysisFailed",
    "AnalysisRefused",
    "AnalysisResponse",
    "AnalysisRetryable",
    "AnalysisRunReport",
    "AnalysisService",
    "Analyzer",
    "CandidateContext",
    "ConfigurationError",
    "LanguageAnalysisOutput",
    "ResumeError",
    "SkillsConfigError",
    "Status",
    "Usage",
    "configured_model_id",
    "current_analysis",
    "load_candidate",
    "make_analyzer",
]
