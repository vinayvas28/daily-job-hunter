"""LIVE tests against the real public APIs. Deselected by default.

Run with:  .venv\\Scripts\\python -m pytest -m live
They make real network requests and prove the real integrations work.
"""
import pytest

from app.services.job_discovery.boards import Board
from app.services.job_discovery.http import BoardNotFound, HttpClient
from app.services.job_discovery.sources import AshbySource, GreenhouseSource, LeverSource

pytestmark = pytest.mark.live

CASES = [
    (GreenhouseSource, Board(company="MongoDB", platform="greenhouse", token="mongodb")),
    (LeverSource, Board(company="Meesho", platform="lever", token="meesho")),
    (AshbySource, Board(company="UiPath", platform="ashby", token="uipath")),
]


@pytest.fixture(scope="module")
def http():
    with HttpClient(timeout=30) as client:
        yield client


@pytest.mark.parametrize("source_cls, board", CASES, ids=[b.platform for _, b in CASES])
def test_real_board_parses(http, source_cls, board):
    result = source_cls(http).fetch(board)
    assert result.postings, f"{board.platform}/{board.token} returned no postings"
    # Nearly every job should parse; a high error rate means the API shape changed.
    assert result.parse_errors <= max(1, len(result.postings) // 20)
    for p in result.postings[:20]:
        assert p.title and p.url.startswith("https://")
        assert p.external_id
    assert sum(1 for p in result.postings if p.description) >= len(result.postings) * 0.9
    assert sum(1 for p in result.postings if p.posted_at) >= len(result.postings) * 0.9


def test_unknown_board_is_404(http):
    with pytest.raises(BoardNotFound):
        GreenhouseSource(http).fetch(Board(company="X", platform="greenhouse", token="no-such-board-xyz-123"))
