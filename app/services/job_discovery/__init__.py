"""Module B: job discovery from public job-board APIs (Greenhouse, Lever, Ashby)."""
from app.services.job_discovery.boards import Board, BoardsConfigError, load_boards
from app.services.job_discovery.evaluation import Criteria, criteria_from_profile, evaluate
from app.services.job_discovery.http import HttpClient, SourceError
from app.services.job_discovery.service import DiscoveryReport, DiscoveryService

__all__ = [
    "Board",
    "BoardsConfigError",
    "Criteria",
    "DiscoveryReport",
    "DiscoveryService",
    "HttpClient",
    "SourceError",
    "criteria_from_profile",
    "evaluate",
    "load_boards",
]
