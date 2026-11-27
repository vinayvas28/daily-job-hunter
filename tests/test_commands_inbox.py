"""Gmail message parsing and sender verification (anti-spoofing)."""
import base64

import pytest

from app.services.commands.inbox import IncomingEmail, extract_text, parse_gmail_message, verify_sender

AUTH = "sam.example@gmail.com"


def b64(text: str, charset="utf-8") -> str:
    return base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")


def gmail_message(text="APPLY JOB-001", html=None, labels=("SENT", "INBOX"), sender=f"Sam <{AUTH}>",
                  extra_headers=(), charset="utf-8"):
    parts = [{"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": f"text/plain; charset={charset}"}],
              "body": {"data": b64(text, charset)}}] if text is not None else []
    if html:
        parts.append({"mimeType": "text/html", "body": {"data": b64(html)}})
    return {
        "id": "m1", "threadId": "t1", "labelIds": list(labels), "internalDate": "1795776000000",
        "payload": {"mimeType": "multipart/alternative", "parts": parts, "headers": [
            {"name": "From", "value": sender}, {"name": "Subject", "value": "Re: Daily Job Hunter"},
            {"name": "Message-ID", "value": "<abc@mail.gmail.com>"}, {"name": "References", "value": "<orig@x>"},
            *extra_headers]},
    }


def test_parse_message():
    m = parse_gmail_message(gmail_message())
    assert (m.gmail_id, m.thread_id, m.from_address) == ("m1", "t1", AUTH)
    assert m.message_id_header == "<abc@mail.gmail.com>" and m.references == "<orig@x>"
    assert m.text.strip() == "APPLY JOB-001" and m.received_at.year == 2026
    assert not m.is_own_app_email


def test_html_only_reply_is_converted():
    m = parse_gmail_message(gmail_message(text=None, html="<div>DETAILS JOB-002<br></div>"))
    assert "DETAILS JOB-002" in m.text


def test_non_utf8_charset():
    assert "café" in parse_gmail_message(gmail_message(text="APPLY JOB-001 café", charset="iso-8859-1")).text


def test_app_emails_are_recognised():
    m = parse_gmail_message(gmail_message(extra_headers=[{"name": "X-Daily-Job-Hunter", "value": "1"}]))
    assert m.is_own_app_email


def test_extract_text_prefers_plain():
    payload = gmail_message(text="plain", html="<p>html</p>")["payload"]
    assert extract_text(payload) == "plain"


# ---- verification

def _email(**kw):
    base = dict(gmail_id="m", thread_id="t", from_address=AUTH, subject="", message_id_header="", references="",
                received_at=None, labels=("SENT",), auth_results="", is_own_app_email=False)
    base.update(kw)
    return IncomingEmail(**base)


def test_reply_sent_from_this_account_is_trusted():
    ok, why = verify_sender(_email(), AUTH)
    assert ok and "sent from this Gmail account" in why


def test_external_message_with_dmarc_pass_is_trusted():
    ok, _ = verify_sender(_email(labels=("INBOX",), auth_results=(
        "mx.google.com; dkim=pass header.i=@gmail.com; spf=pass smtp.mailfrom=x; "
        "dmarc=pass (p=NONE sp=QUARANTINE dis=NONE) header.from=gmail.com")), AUTH)
    assert ok


@pytest.mark.parametrize("kw, reason", [
    ({"from_address": "attacker@evil.test"}, "not the authorised address"),
    ({"labels": ("INBOX",), "auth_results": ""}, "possible spoofing"),                       # forged From
    ({"labels": ("INBOX",), "auth_results": "dmarc=fail header.from=gmail.com"}, "possible spoofing"),
    ({"labels": ("INBOX",), "auth_results": "dmarc=pass header.from=evil.test"}, "possible spoofing"),
    ({"from_address": ""}, "not the authorised address"),
])
def test_untrusted_senders(kw, reason):
    ok, why = verify_sender(_email(**kw), AUTH)
    assert not ok and reason in why


def test_address_comparison_is_case_insensitive():
    assert verify_sender(_email(from_address=AUTH), AUTH.upper())[0]
