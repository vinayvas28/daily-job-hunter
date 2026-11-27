"""Module G: browser automation for job applications (Phase 6a: prepare + review, no submission)."""
from app.services.applications.answers import Answer, AnswerBook, AnswersError, load_answers
from app.services.applications.browser import ApplicationBrowser, Outcome, PrepareResult, SubmitGuardError
from app.services.applications.service import ApplicationPreparer, PreparedReport, form_url

__all__ = [
    "Answer",
    "AnswerBook",
    "AnswersError",
    "ApplicationBrowser",
    "ApplicationPreparer",
    "Outcome",
    "PrepareResult",
    "PreparedReport",
    "SubmitGuardError",
    "form_url",
    "load_answers",
]
