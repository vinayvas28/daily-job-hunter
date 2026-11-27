"""Job source clients, keyed by platform name."""
from app.services.job_discovery.sources.ashby import AshbySource
from app.services.job_discovery.sources.base import FetchResult, JobSource
from app.services.job_discovery.sources.greenhouse import GreenhouseSource
from app.services.job_discovery.sources.lever import LeverSource

SOURCE_CLASSES: dict[str, type[JobSource]] = {
    cls.platform: cls for cls in (GreenhouseSource, LeverSource, AshbySource)
}

__all__ = ["SOURCE_CLASSES", "AshbySource", "FetchResult", "GreenhouseSource", "JobSource", "LeverSource"]
