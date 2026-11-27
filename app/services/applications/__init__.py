"""Module G: browser automation for job applications (Phase 6a: prepare + review, no submission)."""
from app.services.applications.answers import Answer, AnswerBook, AnswersError, load_answers
from app.services.applications.browser import (
    ApplicationBrowser,
    ApprovedForm,
    Outcome,
    PrepareResult,
    SubmitGuardError,
    SubmitOutcome,
    SubmitResult,
)
from app.services.applications.service import ApplicationPreparer, PreparedReport, form_url
from app.services.applications.submit import ApplicationSubmitter, SubmitReport

__all__ = [
    "Answer",
    "AnswerBook",
    "AnswersError",
    "ApplicationBrowser",
    "ApplicationPreparer",
    "ApplicationSubmitter",
    "ApprovedForm",
    "SubmitOutcome",
    "SubmitReport",
    "SubmitResult",
    "Outcome",
    "PrepareResult",
    "PreparedReport",
    "SubmitGuardError",
    "form_url",
    "load_answers",
]
