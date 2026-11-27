"""Gmail layer: token storage, client file, credentials and sending (all faked; no Google calls)."""
import base64
import email
import email.policy
import json

import httplib2
import pytest
from googleapiclient.errors import HttpError

from app.services.email import (
    FileTokenStore,
    GmailAuthError,
    GmailClient,
    GmailSendError,
    GmailTemporaryError,
    KeyringTokenStore,
    StoredToken,
    build_message,
    load_credentials,
)
from app.services.email.gmail import load_client_secret
from app.settings import GMAIL_SEND_SCOPE

CLIENT = {"installed": {"client_id": "cid.apps.googleusercontent.com", "client_secret": "csecret",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["http://localhost"]}}


class MemoryKeyring:
    def __init__(self):
        self.data = {}

    def get_password(self, service, user):
        return self.data.get((service, user))

    def set_password(self, service, user, value):
        self.data[(service, user)] = value

    def delete_password(self, service, user):
        import keyring.errors

        if (service, user) not in self.data:
            raise keyring.errors.PasswordDeleteError("missing")
        del self.data[(service, user)]


@pytest.fixture
def client_file(tmp_path):
    path = tmp_path / "client.json"
    path.write_text(json.dumps(CLIENT), encoding="utf-8")
    return path


# ---- token stores

def test_keyring_store_roundtrip_and_minimal_contents():
    ring = MemoryKeyring()
    store = KeyringTokenStore(backend=ring)
    assert store.load() is None
    store.save(StoredToken("1//refresh", [GMAIL_SEND_SCOPE]))
    assert store.load() == StoredToken("1//refresh", [GMAIL_SEND_SCOPE])
    [raw] = ring.data.values()
    assert set(json.loads(raw)) == {"refresh_token", "scopes"}  # no client secret, no access token
    store.clear()
    store.clear()  # idempotent
    assert store.load() is None


def test_file_store_roundtrip(tmp_path):
    store = FileTokenStore(tmp_path / "sub" / "token.json")
    store.save(StoredToken("r", ["s"]))
    assert store.load() == StoredToken("r", ["s"])
    store.clear()
    assert store.load() is None


# ---- client secret file

def test_client_secret_valid(client_file):
    assert load_client_secret(client_file).client_id == "cid.apps.googleusercontent.com"


def test_client_secret_missing(tmp_path):
    with pytest.raises(GmailAuthError, match="Desktop app"):
        load_client_secret(tmp_path / "nope.json")


def test_client_secret_wrong_client_type(tmp_path):
    path = tmp_path / "web.json"
    path.write_text(json.dumps({"web": CLIENT["installed"]}))
    with pytest.raises(GmailAuthError, match="'web' OAuth client"):
        load_client_secret(path)


def test_client_secret_malformed(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json")
    with pytest.raises(GmailAuthError, match="Cannot read"):
        load_client_secret(path)


# ---- credentials

def test_not_authorised_yet(client_file):
    with pytest.raises(GmailAuthError, match="gmail-auth"):
        load_credentials(client_file, [GMAIL_SEND_SCOPE], KeyringTokenStore(backend=MemoryKeyring()))


def test_missing_scope_requires_reauth(client_file):
    store = KeyringTokenStore(backend=MemoryKeyring())
    store.save(StoredToken("r", [GMAIL_SEND_SCOPE]))
    with pytest.raises(GmailAuthError, match="lacks"):
        load_credentials(client_file, [GMAIL_SEND_SCOPE, "https://www.googleapis.com/auth/gmail.readonly"], store)


@pytest.mark.parametrize("exc_name, error, match", [
    ("RefreshError", GmailAuthError, "7 days"),
    ("TransportError", GmailTemporaryError, "network"),
])
def test_refresh_failures(client_file, monkeypatch, exc_name, error, match):
    import google.auth.exceptions
    from google.oauth2.credentials import Credentials

    def boom(self, request):
        raise getattr(google.auth.exceptions, exc_name)("x")

    monkeypatch.setattr(Credentials, "refresh", boom)
    store = KeyringTokenStore(backend=MemoryKeyring())
    store.save(StoredToken("r", [GMAIL_SEND_SCOPE]))
    with pytest.raises(error, match=match):
        load_credentials(client_file, [GMAIL_SEND_SCOPE], store)


def test_credentials_built_from_store_and_client_file(client_file, monkeypatch):
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(Credentials, "refresh", lambda self, request: None)
    store = KeyringTokenStore(backend=MemoryKeyring())
    store.save(StoredToken("1//refresh", [GMAIL_SEND_SCOPE]))
    creds = load_credentials(client_file, [GMAIL_SEND_SCOPE], store)
    assert creds.refresh_token == "1//refresh" and creds.client_id == "cid.apps.googleusercontent.com"


# ---- sending

class FakeService:
    """Mimics service.users().messages().send(...).execute(num_retries=...)."""

    def __init__(self, result=None, error=None):
        self.result = result if result is not None else {"id": "msg123", "threadId": "thr456"}
        self.error = error
        self.calls = []

    def users(self):
        return self

    def messages(self):
        return self

    def send(self, userId, body):
        self.calls.append({"userId": userId, "body": body})
        return self

    def execute(self, num_retries=0):
        self.calls[-1]["num_retries"] = num_retries
        if self.error:
            raise self.error
        return self.result


def http_error(status, message="nope"):
    return HttpError(httplib2.Response({"status": str(status)}), json.dumps({"error": {"message": message}}).encode())


def test_send_success_and_raw_message():
    service = FakeService()
    msg = build_message("me@example.com", "Daily Job Hunter – 2 New Opportunities", "plain body", "<p>html</p>")
    sent = GmailClient(service, send_retries=3).send(msg)
    assert (sent.message_id, sent.thread_id) == ("msg123", "thr456")
    [call] = service.calls
    assert call["userId"] == "me" and call["num_retries"] == 3
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(call["body"]["raw"]), policy=email.policy.default)
    assert parsed["To"] == "me@example.com"
    assert parsed["Subject"] == "Daily Job Hunter – 2 New Opportunities"  # non-ASCII dash survives
    assert parsed.get_body(("plain",)).get_content().strip() == "plain body"
    assert parsed.get_body(("html",)).get_content().strip() == "<p>html</p>"


@pytest.mark.parametrize("status, error", [
    (401, GmailAuthError), (403, GmailAuthError), (429, GmailTemporaryError),
    (500, GmailTemporaryError), (503, GmailTemporaryError), (400, GmailSendError),
])
def test_send_http_errors(status, error):
    with pytest.raises(error, match=str(status)):
        GmailClient(FakeService(error=http_error(status))).send(build_message("a@b.co", "s", "t"))


def test_send_network_error_is_temporary():
    with pytest.raises(GmailTemporaryError, match="network"):
        GmailClient(FakeService(error=ConnectionResetError())).send(build_message("a@b.co", "s", "t"))


def test_send_unexpected_response():
    with pytest.raises(GmailSendError, match="unexpected"):
        GmailClient(FakeService(result={})).send(build_message("a@b.co", "s", "t"))
