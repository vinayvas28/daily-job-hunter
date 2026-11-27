"""Read candidate command emails from Gmail (read-only scope) and verify senders.

Only messages FROM the authorised address TO this mailbox in the last N days
are listed: the app never browses the rest of the inbox.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parseaddr

from app.services.email.gmail import GmailAuthError, GmailTemporaryError
from app.services.job_discovery.text import html_to_text


@dataclass(frozen=True)
class IncomingEmail:
    gmail_id: str
    thread_id: str
    from_address: str
    subject: str
    message_id_header: str       # RFC 5322 Message-ID, for In-Reply-To on our reply
    references: str
    received_at: datetime | None
    labels: tuple[str, ...]
    auth_results: str            # Authentication-Results header (empty for mail sent from this account)
    is_own_app_email: bool       # carries our X-Daily-Job-Hunter header
    text: str = field(repr=False, default="")


def _header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _decode(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    charset = "utf-8"
    for h in part.get("headers", []):
        if h.get("name", "").lower() == "content-type":
            m = re.search(r'charset="?([\w-]+)"?', h.get("value", ""), re.I)
            if m:
                charset = m.group(1)
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _find(payload: dict, mime: str) -> str | None:
    if payload.get("mimeType", "").lower() == mime:
        return _decode(payload)
    for part in payload.get("parts", []) or []:
        found = _find(part, mime)
        if found is not None:
            return found
    return None


def extract_text(payload: dict) -> str:
    """Plain-text body; falls back to HTML converted to text."""
    plain = _find(payload, "text/plain")
    if plain is not None and plain.strip():
        return plain
    html = _find(payload, "text/html")
    return html_to_text(html) if html else ""


def parse_gmail_message(msg: dict) -> IncomingEmail:
    payload = msg.get("payload", {})
    headers = payload.get("headers", [])
    ts = msg.get("internalDate")
    return IncomingEmail(
        gmail_id=msg["id"],
        thread_id=msg.get("threadId", ""),
        from_address=parseaddr(_header(headers, "From"))[1].lower(),
        subject=_header(headers, "Subject"),
        message_id_header=_header(headers, "Message-ID") or _header(headers, "Message-Id"),
        references=_header(headers, "References"),
        received_at=datetime.fromtimestamp(int(ts) / 1000, tz=timezone.utc) if ts else None,
        labels=tuple(msg.get("labelIds", [])),
        auth_results=" ".join(h.get("value", "") for h in headers
                              if h.get("name", "").lower() == "authentication-results"),
        is_own_app_email=bool(_header(headers, "X-Daily-Job-Hunter")),
        text=extract_text(payload),
    )


def verify_sender(email: IncomingEmail, authorised: str) -> tuple[bool, str]:
    """Trust a message only if it's from the authorised address AND that's provable.

    The From header alone is trivially forged, so additionally either:
      * Gmail labels it SENT: it was sent from this very account (you, replying), or
      * Gmail's Authentication-Results shows DMARC pass for the sender's domain.
    """
    authorised = authorised.lower()
    if email.from_address != authorised:
        return False, f"sender {email.from_address or '(none)'} is not the authorised address"
    if "SENT" in email.labels:
        return True, "sent from this Gmail account"
    domain = authorised.rsplit("@", 1)[-1]
    if re.search(rf"\bdmarc=pass\b[^;]*header\.from={re.escape(domain)}\b", email.auth_results, re.I):
        return True, f"DMARC pass for {domain}"
    return False, "From header matches but the message is not authenticated (possible spoofing)"


class GmailInbox:
    def __init__(self, service) -> None:
        self._service = service

    def list_candidates(self, authorised: str, lookback_days: int, limit: int) -> list[str]:
        query = f"from:{authorised} to:me newer_than:{lookback_days}d"
        ids: list[str] = []
        page = None
        while len(ids) < limit:
            resp = self._call(self._service.users().messages().list(
                userId="me", q=query, maxResults=min(100, limit), pageToken=page, includeSpamTrash=False))
            ids += [m["id"] for m in resp.get("messages", [])]
            page = resp.get("nextPageToken")
            if not page:
                break
        return ids[:limit]

    def search(self, query: str, limit: int = 20) -> list[str]:
        """Message ids for a narrow Gmail query (used by monitor-applications for employer
        confirmations: company name + after the submission time only)."""
        resp = self._call(self._service.users().messages().list(userId="me", q=query, maxResults=min(limit, 100),
                                                                 includeSpamTrash=False))
        return [m["id"] for m in resp.get("messages", [])][:limit]

    def get_with_html(self, gmail_id: str) -> tuple[IncomingEmail, str]:
        """The message plus its HTML part ("" if none): for Naukri job-alert emails."""
        msg = self._call(self._service.users().messages().get(userId="me", id=gmail_id, format="full"))
        return parse_gmail_message(msg), _find(msg.get("payload", {}), "text/html") or ""

    def get(self, gmail_id: str) -> IncomingEmail:
        return parse_gmail_message(self._call(self._service.users().messages().get(
            userId="me", id=gmail_id, format="full")))

    @staticmethod
    def _call(request):
        from googleapiclient.errors import HttpError

        try:
            return request.execute(num_retries=2)
        except HttpError as exc:
            status = getattr(exc, "status_code", None) or getattr(exc.resp, "status", 0)
            if status in (401, 403):
                raise GmailAuthError(f"Gmail refused to read mail ({status}). Run gmail-auth again.") from exc
            raise GmailTemporaryError(f"Gmail read failed ({status})") from exc
        except (OSError, TimeoutError) as exc:
            raise GmailTemporaryError(f"network error reading Gmail: {type(exc).__name__}") from exc
