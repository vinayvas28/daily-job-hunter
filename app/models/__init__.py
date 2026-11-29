"""ORM models. Importing this package registers every table on ``Base.metadata``
(Alembic relies on that for autogenerate)."""
from app.models.activity import ActivityEvent, Level, Stream, WatcherStatus
from app.models.analysis import AnalysisEvidence, AnalysisStatus, JobAnalysis, LlmStatus
from app.models.application import Application, ApplicationStatus
from app.models.commands import (
    ApplicationRequest,
    CommandAction,
    CommandOutcome,
    InboundMessage,
    InboundStatus,
    RequestStatus,
)
from app.models.email import EmailKind, EmailMessage, EmailStatus
from app.models.events import JobEvent, audit_actor, set_status
from app.models.execution_log import ExecutionLog, ExecutionStatus, record_execution
from app.models.job import Job, JobStatus
from app.models.profile import (
    CandidateProfile,
    Education,
    JobPreference,
    PreferredLocation,
    Project,
    Skill,
    TargetRole,
    WorkExperience,
)

__all__ = [
    "ActivityEvent",
    "Level",
    "Stream",
    "WatcherStatus",
    "AnalysisEvidence",
    "Application",
    "ApplicationStatus",
    "ApplicationRequest",
    "CommandAction",
    "CommandOutcome",
    "InboundMessage",
    "InboundStatus",
    "RequestStatus",
    "AnalysisStatus",
    "LlmStatus",
    "CandidateProfile",
    "EmailKind",
    "EmailMessage",
    "EmailStatus",
    "JobAnalysis",
    "Education",
    "ExecutionLog",
    "ExecutionStatus",
    "Job",
    "JobEvent",
    "JobPreference",
    "JobStatus",
    "PreferredLocation",
    "Project",
    "Skill",
    "TargetRole",
    "WorkExperience",
    "record_execution",
    "audit_actor",
    "set_status",
]
