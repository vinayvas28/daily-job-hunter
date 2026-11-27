import logging

import pytest

from app.logging_setup import RedactingFilter, configure_logging, redact


def test_redacts_email_phone_and_api_key():
    text = "mail a.b+c@example.co.in call +91 98765 43210 key sk-ant-abc123_XYZ"
    out = redact(text)
    assert "example.co.in" not in out
    assert "98765" not in out
    assert "sk-ant" not in out
    assert out.count("[REDACTED-") == 3


def test_does_not_redact_dates_or_job_ids():
    text = "JOB-001 posted 2026-11-27 with 3 openings, ran 2026-11-27 09:00"
    assert redact(text) == text


@pytest.mark.parametrize("phone", ["9876543210", "+91-98765-43210", "(022) 2345 6789", "+1 415 555 0123"])
def test_redacts_phone_formats(phone):
    assert redact(f"call {phone} now") == "call [REDACTED-PHONE] now"


def test_extra_terms_case_insensitive():
    assert redact("Hello Jane Example", ["jane example"]) == "Hello [REDACTED]"


def test_filter_applies_to_formatted_args_and_file(tmp_path):
    configure_logging(tmp_path, "INFO")
    logging.getLogger("t").info("user %s logged in", "someone@example.com")
    for h in logging.getLogger().handlers:
        h.flush()
    content = (tmp_path / "app.log").read_text(encoding="utf-8")
    assert "someone@example.com" not in content
    assert "[REDACTED-EMAIL]" in content


def test_configure_logging_is_idempotent(tmp_path):
    configure_logging(tmp_path, "INFO")
    configure_logging(tmp_path, "INFO")
    ours = [h for h in logging.getLogger().handlers if getattr(h, "_job_hunter", False)]
    assert len(ours) == 2  # one file + one console handler


def test_exception_text_redacted():
    f = RedactingFilter()
    try:
        raise ValueError("bad email x@y.com")
    except ValueError:
        import sys

        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, sys.exc_info())
    f.filter(record)
    assert "x@y.com" not in record.exc_text
