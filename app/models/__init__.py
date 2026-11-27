"""ORM models. Importing this package registers every table on ``Base.metadata``
(Alembic relies on that for autogenerate)."""
from app.models.execution_log import ExecutionLog, ExecutionStatus, record_execution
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
    "CandidateProfile",
    "Education",
    "ExecutionLog",
    "ExecutionStatus",
    "JobPreference",
    "PreferredLocation",
    "Project",
    "Skill",
    "TargetRole",
    "WorkExperience",
    "record_execution",
]
