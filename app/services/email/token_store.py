"""Where the Gmail OAuth refresh token lives.

Only the refresh token and its granted scopes are stored. Client id/secret are
read from the client-secret file on each run, and access tokens are never stored
(they're minted fresh from the refresh token each run).

  KeyringTokenStore -> Windows Credential Manager (encrypted per Windows user;
                       not a file in the synced OneDrive folder). Default.
  FileTokenStore    -> a JSON file under data/private (gitignored). Fallback.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

KEYRING_SERVICE = "daily-job-hunter"
KEYRING_USERNAME = "gmail-oauth"


@dataclass(frozen=True)
class StoredToken:
    refresh_token: str
    scopes: list[str]

    def to_json(self) -> str:
        return json.dumps({"refresh_token": self.refresh_token, "scopes": self.scopes})

    @classmethod
    def from_json(cls, raw: str) -> StoredToken:
        data = json.loads(raw)
        return cls(refresh_token=data["refresh_token"], scopes=list(data.get("scopes", [])))


class TokenStore(Protocol):
    def load(self) -> StoredToken | None: ...
    def save(self, token: StoredToken) -> None: ...
    def clear(self) -> None: ...
    def describe(self) -> str: ...


class KeyringTokenStore:
    def __init__(self, backend=None) -> None:
        import keyring

        self._keyring = backend or keyring

    def load(self) -> StoredToken | None:
        raw = self._keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
        return StoredToken.from_json(raw) if raw else None

    def save(self, token: StoredToken) -> None:
        self._keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, token.to_json())

    def clear(self) -> None:
        import keyring.errors

        try:
            self._keyring.delete_password(KEYRING_SERVICE, KEYRING_USERNAME)
        except keyring.errors.PasswordDeleteError:
            pass

    def describe(self) -> str:
        return f"Windows Credential Manager ({KEYRING_SERVICE}/{KEYRING_USERNAME})"


class FileTokenStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> StoredToken | None:
        return StoredToken.from_json(self.path.read_text(encoding="utf-8")) if self.path.exists() else None

    def save(self, token: StoredToken) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(token.to_json(), encoding="utf-8")

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)

    def describe(self) -> str:
        return f"file {self.path}"
