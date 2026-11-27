"""Gmail API: one-time OAuth sign-in, credentials, and sending.

Errors are mapped to three types the rest of the app understands:
  GmailAuthError     - not signed in, token revoked/expired, missing scope:
                       the user must run `python -m app.cli gmail-auth`.
  GmailSendError     - the message was rejected (bad request): don't retry as-is.
  GmailTemporaryError- network / rate limit / Google 5xx after retries: try next run.
"""
from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from email.message import EmailMessage as MimeMessage
from pathlib import Path

from app.services.email.token_store import StoredToken, TokenStore

logger = logging.getLogger(__name__)
TOKEN_URI = "https://oauth2.googleapis.com/token"


class GmailError(RuntimeError):
    pass


class GmailAuthError(GmailError):
    pass


class GmailSendError(GmailError):
    pass


class GmailTemporaryError(GmailError):
    pass


@dataclass(frozen=True)
class ClientSecret:
    client_id: str
    client_secret: str
    raw: dict


def load_client_secret(path: Path) -> ClientSecret:
    if not path.exists():
        raise GmailAuthError(
            f"Gmail OAuth client file not found at {path}. Create a 'Desktop app' OAuth client in "
            "Google Cloud Console and save its JSON there (see README: Gmail setup)."
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GmailAuthError(f"Cannot read {path.name}: {exc}") from exc
    if "installed" not in raw:
        kind = next(iter(raw), "unknown")
        raise GmailAuthError(
            f"{path.name} is a '{kind}' OAuth client. Create an OAuth client of type 'Desktop app' instead."
        )
    info = raw["installed"]
    if not info.get("client_id") or not info.get("client_secret"):
        raise GmailAuthError(f"{path.name} has no client_id/client_secret")
    return ClientSecret(info["client_id"], info["client_secret"], raw)


def run_oauth_flow(client_secret_path: Path, scopes: list[str], store: TokenStore) -> StoredToken:
    """Interactive, one time: opens the browser for Google sign-in and consent."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    secret = load_client_secret(client_secret_path)
    flow = InstalledAppFlow.from_client_config(secret.raw, scopes=scopes)
    # prompt=consent guarantees Google returns a refresh token (needed for unattended runs).
    creds = flow.run_local_server(port=0, open_browser=True, prompt="consent",
                                  authorization_prompt_message="Opening your browser for Google sign-in...\n",
                                  success_message="Daily Job Hunter is authorised. You can close this tab.")
    if not creds.refresh_token:
        raise GmailAuthError("Google did not return a refresh token; run gmail-auth again.")
    granted = sorted(set(creds.scopes or scopes))
    missing = sorted(set(scopes) - set(granted))
    if missing:
        raise GmailAuthError(f"Permission not granted for: {missing}. Run gmail-auth again and allow it.")
    token = StoredToken(refresh_token=creds.refresh_token, scopes=granted)
    store.save(token)
    return token


def load_credentials(client_secret_path: Path, scopes: list[str], store: TokenStore):
    """Fresh Google credentials from the stored refresh token (refreshed immediately)."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token = store.load()
    if token is None:
        raise GmailAuthError("Gmail is not authorised yet. Run: .venv\\Scripts\\python -m app.cli gmail-auth")
    missing = sorted(set(scopes) - set(token.scopes))
    if missing:
        raise GmailAuthError(f"The stored Gmail authorisation lacks {missing}. Run gmail-auth again.")
    secret = load_client_secret(client_secret_path)
    creds = Credentials(token=None, refresh_token=token.refresh_token, token_uri=TOKEN_URI,
                        client_id=secret.client_id, client_secret=secret.client_secret, scopes=token.scopes)
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise GmailAuthError(
            "Gmail authorisation expired or was revoked. Run gmail-auth again. (If your Google Cloud "
            "OAuth app is in 'Testing' mode, Google expires its tokens after 7 days; publish it to "
            "'In production' to avoid this.)"
        ) from exc
    except TransportError as exc:
        raise GmailTemporaryError(f"network error while refreshing Gmail token: {type(exc).__name__}") from exc
    return creds


def build_raw(message: MimeMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


@dataclass(frozen=True)
class SentMessage:
    message_id: str
    thread_id: str


class GmailClient:
    def __init__(self, service, send_retries: int = 2) -> None:
        """``service`` is a googleapiclient Gmail resource (or a test double)."""
        self._service = service
        self.send_retries = send_retries

    @classmethod
    def connect(cls, client_secret_path: Path, scopes: list[str], store: TokenStore, send_retries: int = 2):
        from googleapiclient.discovery import build

        creds = load_credentials(client_secret_path, scopes, store)
        return cls(build("gmail", "v1", credentials=creds, cache_discovery=False), send_retries)

    @property
    def service(self):
        return self._service

    def send(self, message: MimeMessage, thread_id: str | None = None) -> SentMessage:
        """Send; with ``thread_id`` (and In-Reply-To/References headers on the message)
        Gmail files it as a reply in that conversation."""
        from googleapiclient.errors import HttpError

        body = {"raw": build_raw(message)}
        if thread_id:
            body["threadId"] = thread_id
        try:
            # num_retries: googleapiclient retries 429/5xx and connection errors with backoff.
            result = (self._service.users().messages()
                      .send(userId="me", body=body)
                      .execute(num_retries=self.send_retries))
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or getattr(exc.resp, "status", 0)
            detail = _http_error_reason(exc)
            if status in (401, 403):
                raise GmailAuthError(f"Gmail refused the request ({status}): {detail}. Run gmail-auth again.") from exc
            if status == 429 or status >= 500:
                raise GmailTemporaryError(f"Gmail temporarily unavailable ({status}): {detail}") from exc
            raise GmailSendError(f"Gmail rejected the message ({status}): {detail}") from exc
        except (OSError, TimeoutError) as exc:  # socket/httplib2 network failures
            raise GmailTemporaryError(f"network error sending email: {type(exc).__name__}") from exc
        if not result or "id" not in result:
            raise GmailSendError(f"unexpected Gmail response: {result!r}"[:300])
        return SentMessage(message_id=result["id"], thread_id=result.get("threadId", ""))


def _http_error_reason(exc) -> str:
    try:
        return json.loads(exc.content.decode("utf-8"))["error"]["message"][:200]
    except Exception:  # noqa: BLE001 - best-effort detail only
        return str(getattr(exc, "reason", "") or "")[:200]
