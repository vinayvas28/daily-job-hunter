"""What the language model (Qwen locally, or Claude) is asked to return.

Deliberately narrow: descriptive text only. There are NO score, status or
requirement fields, so the model has no channel to override Python's
verified results. Its output is also checked for grounding (grounding.py)
before anything is stored.
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ContextualSimilarity(BaseModel):
    job_aspect: str = Field(description="A duty or need, quoted or closely paraphrased from the job posting.")
    candidate_experience: str = Field(description="A short phrase copied verbatim from the resume.")
    explanation: str = Field(description="One sentence on why that experience is relevant.")


class LanguageAnalysisOutput(BaseModel):
    summary: str = Field(description="2-3 sentences describing what the role does, using only the posting.")
    responsibilities: list[str] = Field(description="Up to 8 main duties from the posting, as short phrases.")
    contextual_similarities: list[ContextualSimilarity] = Field(
        description="Up to 5 links between specific resume experience and specific job duties. Empty if none."
    )
