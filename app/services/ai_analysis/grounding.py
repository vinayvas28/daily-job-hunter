"""Check the language model's text against the source documents.

A small local model can attribute job-posting text to the candidate, or
invent duties. Each claim is kept only if enough of its content words occur
in the document it claims to come from:
  * responsibilities         -> must be grounded in the job posting
  * similarity.job_aspect    -> must be grounded in the job posting
  * similarity.candidate_experience -> must be grounded in the RESUME
Dropped items are reported as warnings, never silently discarded.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.ai_analysis.schema import ContextualSimilarity, LanguageAnalysisOutput

_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in into is it its of on or our that the their this to "
    "was were will with you your we they them across using use used such other via per can may also "
    "who what when where which while within over under about more than all any each both".split()
)
MAX_RESPONSIBILITIES = 8
MAX_SIMILARITIES = 5


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9+#./-]*[a-z0-9+#]|[a-z0-9]", text.lower())
            if len(w) > 2 and w not in _STOPWORDS}


def grounded(claim: str, source_words: set[str], threshold: float) -> bool:
    words = content_words(claim)
    if not words:
        return False
    return len(words & source_words) / len(words) >= threshold


@dataclass
class GroundedLanguage:
    summary: str
    responsibilities: list[str]
    similarities: list[dict]
    warnings: list[str] = field(default_factory=list)


def ground(output: LanguageAnalysisOutput, job_text: str, resume_text: str,
           job_threshold: float = 0.5, resume_threshold: float = 0.7) -> GroundedLanguage:
    job_words, resume_words = content_words(job_text), content_words(resume_text)
    result = GroundedLanguage(summary=output.summary.strip(), responsibilities=[], similarities=[])

    for item in output.responsibilities[:MAX_RESPONSIBILITIES]:
        if grounded(item, job_words, job_threshold):
            result.responsibilities.append(item.strip())
        else:
            result.warnings.append(f"dropped responsibility not found in posting: {item[:80]!r}")

    for sim in output.contextual_similarities[:MAX_SIMILARITIES]:
        problem = _check_similarity(sim, job_words, resume_words, job_threshold, resume_threshold)
        if problem:
            result.warnings.append(f"dropped similarity ({problem}): {sim.candidate_experience[:80]!r}")
        else:
            result.similarities.append(sim.model_dump())
    return result


def _check_similarity(sim: ContextualSimilarity, job_words: set[str], resume_words: set[str],
                      job_threshold: float, resume_threshold: float) -> str | None:
    if not grounded(sim.candidate_experience, resume_words, resume_threshold):
        return "candidate experience not found in resume"
    if not grounded(sim.job_aspect, job_words, job_threshold):
        return "job aspect not found in posting"
    return None
