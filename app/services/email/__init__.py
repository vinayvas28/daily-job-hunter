"""Module E: Gmail integration (Phase 4: sending; Phase 5 adds reading replies)."""
from app.services.email.compose import build_message, render
from app.services.email.digest import DailyDigestService, DigestReport
from app.services.email.gmail import (
    GmailAuthError,
    GmailClient,
    GmailError,
    GmailSendError,
    GmailTemporaryError,
    SentMessage,
    load_credentials,
    run_oauth_flow,
)
from app.services.email.token_store import FileTokenStore, KeyringTokenStore, StoredToken, TokenStore

__all__ = [
    "DailyDigestService",
    "DigestReport",
    "FileTokenStore",
    "GmailAuthError",
    "GmailClient",
    "GmailError",
    "GmailSendError",
    "GmailTemporaryError",
    "KeyringTokenStore",
    "SentMessage",
    "StoredToken",
    "TokenStore",
    "build_message",
    "load_credentials",
    "render",
    "run_oauth_flow",
]
