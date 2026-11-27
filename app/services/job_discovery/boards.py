"""Load and validate config/companies.yaml."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Platform = Literal["greenhouse", "lever", "ashby"]


class BoardsConfigError(RuntimeError):
    pass


class Board(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    company: str = Field(min_length=1, max_length=200)
    platform: Platform
    # The token is inserted into an API URL path, so restrict it strictly.
    token: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    enabled: bool = True


class BoardsFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards: list[Board] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> BoardsFile:
        seen: set[tuple[str, str]] = set()
        for b in self.boards:
            key = (b.platform, b.token.lower())
            if key in seen:
                raise ValueError(f"duplicate board: {b.platform}/{b.token}")
            seen.add(key)
        return self


def load_boards(path: Path) -> list[Board]:
    if not path.exists():
        raise BoardsConfigError(f"Boards file not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return BoardsFile.model_validate(raw).boards
    except yaml.YAMLError as exc:
        raise BoardsConfigError(f"{path.name} is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        lines = [f"  - {'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
        raise BoardsConfigError(f"{path.name} is invalid:\n" + "\n".join(lines)) from exc
