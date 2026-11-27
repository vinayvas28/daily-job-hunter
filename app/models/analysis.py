"""Claude's structured assessment of a job against the candidate."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, utcnow
from app.models.job import Job


class AnalysisStatus:
    OK = "OK"
    REFUSED = "REFUSED"      # legacy (pre-hybrid) rows only
    FAILED = "FAILED"        # the Python analysis itself failed (a bug: see error)


class LlmStatus:
    """Status of the language-model part. Never affects the score."""

    OK = "OK"
    PENDING = "PENDING"      # temporary failure (server down/busy): retried next run
    FAILED = "FAILED"        # invalid/truncated output or permanent error: not retried automatically
    REFUSED = "REFUSED"      # model's safety layer declined
    SKIPPED = "SKIPPED"      # use_llm is false (Python-only analysis)


class JobAnalysis(Base):
    """One analysis attempt. A job can have several (re-analysis after the
    resume or rubric changes); the newest OK row is the current one."""

    __tablename__ = "job_analyses"

    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    error: Mapped[str | None] = mapped_column(Text)

    # Provenance: what produced this score. A change in any of these makes it stale.
    model: Mapped[str] = mapped_column(String(100))
    rubric_version: Mapped[str] = mapped_column(String(20))
    candidate_hash: Mapped[str] = mapped_column(String(64), index=True)  # resume text + preferences

    # The analysis (spec Module C). Lists are JSON arrays of strings.
    overall_score: Mapped[int | None] = mapped_column(Integer, index=True)  # 0-100, computed in code
    dimension_scores: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    summary: Mapped[str | None] = mapped_column(Text)
    extracted_title: Mapped[str | None] = mapped_column(String(300))
    extracted_company: Mapped[str | None] = mapped_column(String(200))
    required_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    required_experience: Mapped[str | None] = mapped_column(Text)
    education_requirements: Mapped[str | None] = mapped_column(Text)
    responsibilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    mandatory_qualifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    preferred_qualifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    missing_skills: Mapped[list[str]] = mapped_column(JSON, default=list)
    strengths: Mapped[list[str]] = mapped_column(JSON, default=list)
    concerns: Mapped[list[str]] = mapped_column(JSON, default=list)
    score_explanation: Mapped[str | None] = mapped_column(Text)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)  # e.g. clamped scores

    # Hybrid analysis (Phase 3 v2): Python-verified score + language-model text
    scoring_version: Mapped[str | None] = mapped_column(String(40), index=True)  # NULL = legacy LLM-scored row
    score_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    coverage: Mapped[float | None] = mapped_column(Float)                  # share of scoring weight evaluated
    contextual_similarities: Mapped[list[dict]] = mapped_column(JSON, default=list)
    llm_status: Mapped[str | None] = mapped_column(String(20), index=True)
    llm_error: Mapped[str | None] = mapped_column(Text)
    duration_seconds: Mapped[float | None] = mapped_column(Float)

    # Cost accounting
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    request_id: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    job: Mapped[Job] = relationship()
    evidence: Mapped[list[AnalysisEvidence]] = relationship(
        back_populates="analysis", order_by="AnalysisEvidence.id", cascade="all, delete-orphan", passive_deletes=True
    )


class AnalysisEvidence(Base):
    """One verified requirement check: why a job got (or lost) points."""

    __tablename__ = "analysis_evidence"

    id: Mapped[int] = mapped_column(primary_key=True)
    analysis_id: Mapped[int] = mapped_column(ForeignKey("job_analyses.id", ondelete="CASCADE"), index=True)
    component: Mapped[str] = mapped_column(String(30))       # required_skills, experience, ...
    category: Mapped[str] = mapped_column(String(20))        # skill | experience | education | location | role
    requirement: Mapped[str] = mapped_column(String(200))
    importance: Mapped[str] = mapped_column(String(20))      # required | preferred | mentioned | n/a
    status: Mapped[str] = mapped_column(String(20), index=True)  # MATCHED | PARTIAL | MISSING | NOT_SPECIFIED
    job_evidence: Mapped[str] = mapped_column(Text)          # verbatim from the posting
    job_source: Mapped[str] = mapped_column(String(100))
    candidate_evidence: Mapped[str] = mapped_column(Text, default="")  # verbatim from resume/profile
    candidate_source: Mapped[str] = mapped_column(String(100), default="")
    confidence: Mapped[float] = mapped_column(Float)         # extraction confidence, 0..1
    notes: Mapped[str] = mapped_column(Text, default="")

    analysis: Mapped[JobAnalysis] = relationship(back_populates="evidence")
