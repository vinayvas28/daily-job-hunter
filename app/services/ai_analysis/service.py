"""Hybrid job analysis: Python verifies and scores, the language model describes.

For each job:
  1. Python extracts requirements from the posting (requirements.py), compares
     them with verified candidate facts (facts.py) and computes the score
     (scoring.py). Every check is stored as an AnalysisEvidence row.
  2. Optionally, the language model writes a summary, responsibilities and
     resume<->job links. That text is grounding-checked (grounding.py) and stored
     separately. It cannot change step 1's results: it runs after them and has no
     score fields.
If the model is unavailable, the analysis is still stored with its verified
score and the text part is marked PENDING and retried on the next run.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import session_scope
from app.models import AnalysisEvidence, AnalysisStatus, CandidateProfile, Job, JobAnalysis, LlmStatus
from app.services.ai_analysis.base import AnalysisError, AnalysisRefused, AnalysisRetryable, Analyzer, Usage
from app.services.ai_analysis.facts import CandidateFacts, build_candidate_facts
from app.services.ai_analysis.grounding import ground
from app.services.ai_analysis.prompts import SYSTEM_PROMPT, PromptParts, build_candidate_block, build_job_block
from app.services.ai_analysis.providers import configured_model_id
from app.services.ai_analysis.requirements import Importance, extract_requirements
from app.services.ai_analysis.resume import extract_resume_text, fingerprint, minimise
from app.services.ai_analysis.scoring import (
    SCORING_VERSION,
    EvidenceItem,
    JobFacts,
    Status,
    compute_score,
    evaluate,
    explain,
    strengths_and_concerns,
)
from app.services.ai_analysis.skills import SkillMatcher, load_skill_matcher
from app.services.profile import get_profile
from app.settings import AnalysisSection
from app.models.activity import note

logger = logging.getLogger(__name__)
PYTHON_ONLY = "python-only"


@dataclass
class CandidateContext:
    """Everything about the candidate the analysis needs, built once per run."""

    resume_text: str          # minimised resume (no name/contact details)
    block: str                # resume block sent to the language model
    facts: CandidateFacts
    matcher: SkillMatcher
    hash: str                 # fingerprint of every input that affects results


@dataclass
class AnalysisRunReport:
    analysed: int = 0         # Python analysis stored (each has a verified score)
    failed: int = 0           # Python analysis raised (a bug; error stored)
    llm_ok: int = 0
    llm_pending: int = 0
    llm_failed: int = 0
    llm_refused: int = 0
    skipped_over_limit: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    estimated_cost_usd: float = 0.0
    results: list[dict] = field(default_factory=list)

    def add_usage(self, usage: Usage, cost: float) -> None:
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_read_tokens += usage.cache_read_tokens
        self.cache_write_tokens += usage.cache_write_tokens
        self.estimated_cost_usd += cost

    def summary(self) -> dict:
        return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


def build_candidate_context(profile: CandidateProfile, project_root: Path, cfg: AnalysisSection) -> CandidateContext:
    resume_path = Path(profile.resume_path)
    if not resume_path.is_absolute():
        resume_path = project_root / resume_path
    resume_text = minimise(extract_resume_text(resume_path), profile.full_name)
    matcher, skills_raw = load_skill_matcher(project_root / cfg.skills_file)
    facts = build_candidate_facts(profile, resume_text, matcher)
    block = build_candidate_block(resume_text)
    digest = fingerprint(block, json.dumps(facts.summary(), sort_keys=True), SYSTEM_PROMPT, SCORING_VERSION,
                         cfg.scoring.model_dump_json(), skills_raw)
    return CandidateContext(resume_text, block, facts, matcher, digest)


def load_candidate(session_factory, project_root: Path, cfg: AnalysisSection) -> CandidateContext:
    with session_scope(session_factory) as session:
        profile = get_profile(session)
        if profile is None:
            raise ValueError("No profile in the database. Run: python -m app.cli import-profile")
        return build_candidate_context(profile, project_root, cfg)


def current_analysis(session: Session, job_id: int) -> JobAnalysis | None:
    """Newest successful hybrid analysis (legacy LLM-scored rows are ignored)."""
    return session.scalars(
        select(JobAnalysis)
        .where(JobAnalysis.job_id == job_id, JobAnalysis.status == AnalysisStatus.OK,
               JobAnalysis.scoring_version.is_not(None))
        .order_by(JobAnalysis.created_at.desc(), JobAnalysis.id.desc())
        .limit(1)
    ).first()


def latest_analysis_ids():
    """Subquery (job_id, analysis_id): each job's newest successful hybrid analysis.
    Shared by the dashboard and the shortlist. Ids grow over time, so max(id) is newest."""
    from sqlalchemy import func

    return (
        select(JobAnalysis.job_id, func.max(JobAnalysis.id).label("analysis_id"))
        .where(JobAnalysis.status == AnalysisStatus.OK, JobAnalysis.scoring_version.is_not(None))
        .group_by(JobAnalysis.job_id)
        .subquery()
    )


def jobs_needing_analysis(session: Session, candidate_hash: str, model_id: str) -> list[Job]:
    """Active jobs without a finished analysis for exactly these inputs.

    A row whose language part is PENDING (model was unavailable) doesn't count
    as finished, so the job is redone next run.
    """
    finished = select(JobAnalysis.job_id).where(
        JobAnalysis.candidate_hash == candidate_hash,
        JobAnalysis.model == model_id,
        JobAnalysis.scoring_version == SCORING_VERSION,
        JobAnalysis.status.in_([AnalysisStatus.OK, AnalysisStatus.FAILED]),
        or_(JobAnalysis.llm_status.is_(None), JobAnalysis.llm_status != LlmStatus.PENDING),
    )
    return list(session.scalars(
        select(Job).where(Job.is_active.is_(True), Job.id.not_in(finished))
        .order_by(Job.posted_at.desc().nulls_last(), Job.id.desc())
    ))


@dataclass(frozen=True)
class _JobSnapshot:
    id: int
    public_id: str
    facts: JobFacts
    prompt_block: str


def _snapshot(job: Job) -> _JobSnapshot:
    return _JobSnapshot(
        job.id, job.public_id,
        JobFacts(job.title, job.description or "", job.location or "", job.location_category,
                 job.preferred_location_rank, job.matched_role, job.role_priority),
        build_job_block(job),
    )


class AnalysisService:
    def __init__(self, session_factory: sessionmaker[Session], analyzer: Analyzer | None, cfg: AnalysisSection,
                 model_id: str | None = None):
        """``analyzer`` None means Python-only. ``model_id`` overrides the recorded/selection
        model id; dry runs use it to select jobs as the configured model would, without a model."""
        self.session_factory = session_factory
        self.analyzer = analyzer
        self.cfg = cfg
        self._model_id = model_id

    @property
    def model_id(self) -> str:
        if self._model_id:
            return self._model_id
        return self.analyzer.model_id if self.analyzer is not None else PYTHON_ONLY

    def select_jobs(self, session: Session, candidate: CandidateContext, job_ids: list[int] | None = None,
                    force: bool = False) -> list[Job]:
        if job_ids:
            return [j for j in (session.get(Job, i) for i in job_ids) if j is not None]
        if force:
            return list(session.scalars(
                select(Job).where(Job.is_active.is_(True)).order_by(Job.posted_at.desc().nulls_last(), Job.id.desc())
            ))
        return jobs_needing_analysis(session, candidate.hash, self.model_id)

    def run(self, candidate: CandidateContext, job_ids: list[int] | None = None, limit: int | None = None,
            force: bool = False) -> AnalysisRunReport:
        report = AnalysisRunReport()
        with session_scope(self.session_factory) as session:
            jobs = self.select_jobs(session, candidate, job_ids, force)
            if self.analyzer is not None:  # the cap limits slow/paid model calls; Python alone is instant
                cap = min(limit or self.cfg.max_jobs_per_run, self.cfg.max_jobs_per_run)
                report.skipped_over_limit = max(0, len(jobs) - cap)
                jobs = jobs[:cap]
            work = [_snapshot(j) for j in jobs]  # no DB transaction stays open during model calls
        if self.analyzer is None and work:  # Python only: seconds in total, so one line instead of one per job
            note(f"Scoring {len(work)} jobs (verified scores, no AI text)", kind="analysing")
        for i, snap in enumerate(work, 1):
            if self.analyzer is not None:   # minutes per job: worth showing which one it's on
                note(f"Analysing job {i} of {len(work)}: {snap.public_id}", kind="analysing")
            self._analyse_one(snap, candidate, report)
        return report

    # ------------------------------------------------------------------ per job
    def _analyse_one(self, snap: _JobSnapshot, candidate: CandidateContext, report: AnalysisRunReport) -> None:
        row = JobAnalysis(job_id=snap.id, model=self.model_id, rubric_version=SCORING_VERSION,
                          scoring_version=SCORING_VERSION, candidate_hash=candidate.hash, warnings=[])
        result = {"job": snap.public_id}
        try:
            items = self._python_analysis(snap, candidate, row)
        except Exception as exc:  # a bug in our own code: record it loudly, keep the batch going
            logger.exception("%s: Python analysis failed", snap.public_id)
            row.status, row.error, row.llm_status = AnalysisStatus.FAILED, f"{type(exc).__name__}: {exc}"[:2000], None
            report.failed += 1
            result.update(status="FAILED", error=row.error)
            self._store(row, [])
            report.results.append(result)
            return

        report.analysed += 1
        result.update(status="OK", score=row.overall_score, coverage=row.coverage)
        self._language_analysis(snap, candidate, row, report)
        result.update(llm=row.llm_status, seconds=row.duration_seconds, error=row.llm_error)
        self._store(row, items)
        report.results.append(result)

    def _python_analysis(self, snap: _JobSnapshot, candidate: CandidateContext, row: JobAnalysis) -> list[EvidenceItem]:
        reqs = extract_requirements(snap.facts.title, snap.facts.description, candidate.matcher)
        items = evaluate(reqs, snap.facts, candidate.facts, candidate.matcher, self.cfg.scoring)
        breakdown = compute_score(items, self.cfg.scoring)
        strengths, missing, concerns = strengths_and_concerns(items)

        row.status = AnalysisStatus.OK
        row.overall_score = breakdown.overall
        row.coverage = round(breakdown.coverage, 3)
        row.score_breakdown = breakdown.to_json()
        row.dimension_scores = {}
        row.score_explanation = explain(items, breakdown)
        row.strengths, row.missing_skills, row.concerns = strengths, missing, concerns
        row.required_skills = [i.requirement for i in items if i.category == "skill" and i.importance == Importance.REQUIRED]
        row.preferred_qualifications = [i.requirement for i in items if i.importance == Importance.PREFERRED]
        exp = next(i for i in items if i.category == "experience")
        edu = next(i for i in items if i.category == "education")
        row.required_experience = exp.job_evidence if exp.status != Status.NOT_SPECIFIED else "Not specified"
        row.education_requirements = edu.job_evidence if edu.status != Status.NOT_SPECIFIED else "Not specified"
        row.mandatory_qualifications = [i.job_evidence for i in (exp, edu)
                                        if i.status != Status.NOT_SPECIFIED and i.importance == Importance.REQUIRED]
        return items

    def _language_analysis(self, snap: _JobSnapshot, candidate: CandidateContext, row: JobAnalysis,
                           report: AnalysisRunReport) -> None:
        if self.analyzer is None:
            row.llm_status = LlmStatus.SKIPPED
            return
        prompt = PromptParts(SYSTEM_PROMPT, candidate.block, snap.prompt_block)
        try:
            response = self.analyzer.analyse(prompt)
        except AnalysisRetryable as exc:
            row.llm_status, row.llm_error = LlmStatus.PENDING, str(exc)[:2000]
            report.llm_pending += 1
            logger.warning("%s: language model unavailable, will retry next run: %s", snap.public_id, exc)
            return
        except AnalysisError as exc:
            row.llm_status = LlmStatus.REFUSED if isinstance(exc, AnalysisRefused) else LlmStatus.FAILED
            row.llm_error, row.request_id = str(exc)[:2000], exc.request_id
            self._usage(row, exc.usage or Usage(), report)
            if row.llm_status == LlmStatus.REFUSED:
                report.llm_refused += 1
            else:
                report.llm_failed += 1
            logger.error("%s: language analysis %s: %s", snap.public_id, row.llm_status, exc)
            return

        checked = ground(response.output, f"{snap.facts.title}\n{snap.facts.description}", candidate.resume_text)
        row.summary = checked.summary
        row.responsibilities = checked.responsibilities
        row.contextual_similarities = checked.similarities
        row.warnings = [*row.warnings, *checked.warnings]
        row.llm_status, row.request_id, row.duration_seconds = LlmStatus.OK, response.request_id, response.duration_seconds
        self._usage(row, response.usage, report)
        report.llm_ok += 1

    def _usage(self, row: JobAnalysis, usage: Usage, report: AnalysisRunReport) -> None:
        cost = self.analyzer.estimate_cost(usage) if self.analyzer else 0.0
        row.input_tokens, row.output_tokens = usage.input_tokens, usage.output_tokens
        row.cache_read_tokens, row.cache_write_tokens = usage.cache_read_tokens, usage.cache_write_tokens
        row.estimated_cost_usd = cost
        report.add_usage(usage, cost)

    def _store(self, row: JobAnalysis, items: list[EvidenceItem]) -> None:
        row.evidence = [AnalysisEvidence(**{k: getattr(i, k) for k in (
            "component", "category", "requirement", "importance", "status", "job_evidence", "job_source",
            "candidate_evidence", "candidate_source", "confidence", "notes")}) for i in items]
        with session_scope(self.session_factory) as session:
            session.add(row)
