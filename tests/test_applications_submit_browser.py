"""Submission against LOCAL DEMO FORMS in real headless Chromium (no network)."""
from pathlib import Path

import pytest

from app.services.applications.answers import Answer
from app.services.applications.browser import (
    ApplicationBrowser,
    ApprovedForm,
    SubmitGuardError,
    SubmitOutcome,
    click_submit,
)
from tests.test_applications_browser import FORMS, HAVE_BROWSER, book  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not HAVE_BROWSER, reason="Playwright Chromium not installed")

YOUR_ANSWERS = {"salary_expectation": "600000", "work_authorization_india": "Yes", "requires_sponsorship": "No"}


def browser(tmp_path):
    return ApplicationBrowser(headless=True, timeout_seconds=10, screenshot_dir=tmp_path / "shots")


def approve(form: str, book, tmp_path) -> ApprovedForm:
    """What the user approved = exactly what the review (prepare) produced."""
    r = browser(tmp_path).prepare((FORMS / form).as_uri(), book, tag="review")
    return ApprovedForm([{"page": f.page, "label": f.label, "action": f.action, "value": f.value}
                         for f in r.fields], [c.label for c in r.consent], r.submit_label)


def submit(form, book, approved, tmp_path, **kw):
    return browser(tmp_path).submit((FORMS / form).as_uri(), book, approved, tag="t", **kw)


@pytest.fixture
def answered(book):
    for k, v in YOUR_ANSWERS.items():
        book._values[k] = Answer(v, "your answers")
    return book


def test_confirmed_submission(answered, tmp_path):
    approved = approve("single_page.html", answered, tmp_path)
    r = submit("single_page.html", answered, approved, tmp_path)
    assert r.outcome == SubmitOutcome.CONFIRMED and r.clicked
    assert "Thank you for applying" in r.confirmation
    ticked = {f.label: f for f in r.prepared.fields}
    assert ticked["I have read and agree to the Privacy Policy"].shown == "checked"          # approved declaration
    assert ticked["I consent to being contacted about future roles"].action == "LEAVE_BLANK"  # optional: untouched
    assert any("after-submit" in s for s in r.screenshots)


def test_dry_run_stops_before_the_click(answered, tmp_path):
    r = submit("single_page.html", answered, approve("single_page.html", answered, tmp_path), tmp_path, dry_run=True)
    assert r.outcome == SubmitOutcome.DRY_RUN_OK and not r.clicked


def test_changed_answer_blocks_submission(answered, tmp_path):
    approved = approve("single_page.html", answered, tmp_path)
    answered._values["salary_expectation"] = Answer("750000", "your answers")  # answers.yaml edited after approval
    r = submit("single_page.html", answered, approved, tmp_path)
    assert r.outcome == SubmitOutcome.CHANGED and not r.clicked
    assert any("600000" in d and "750000" in d for d in r.differences)


def test_new_field_blocks_submission(answered, tmp_path):
    approved = approve("single_page.html", answered, tmp_path)
    tampered = ApprovedForm([f for f in approved.fields if f["label"] != "Website"], approved.consent_items,
                            approved.submit_label)
    r = submit("single_page.html", answered, tampered, tmp_path)
    assert r.outcome == SubmitOutcome.CHANGED and 'new field on the form: "Website"' in r.differences


def test_unapproved_declaration_blocks_submission(answered, tmp_path):
    approved = approve("single_page.html", answered, tmp_path)
    r = submit("single_page.html", answered, ApprovedForm(approved.fields, [], approved.submit_label), tmp_path)
    assert r.outcome == SubmitOutcome.CHANGED and not r.clicked
    assert "Privacy Policy" in r.detail


def test_needs_input_blocks_submission(book, tmp_path):
    approved = approve("single_page.html", book, tmp_path)  # salary etc. missing
    r = submit("single_page.html", book, approved, tmp_path)
    assert r.outcome == SubmitOutcome.CHANGED and not r.clicked
    assert any("without an answer" in d for d in r.differences)


def test_interest_text_before_submit_is_not_a_confirmation(book, tmp_path):
    r = submit("interest_text.html", book, approve("interest_text.html", book, tmp_path), tmp_path)
    assert r.clicked and r.outcome == SubmitOutcome.UNVERIFIED  # NEVER marked applied without new evidence


def test_error_after_submit_is_rejected(book, tmp_path):
    r = submit("validation_error.html", book, approve("validation_error.html", book, tmp_path), tmp_path)
    assert r.outcome == SubmitOutcome.REJECTED and "could not be processed" in r.detail


def test_captcha_after_submit_means_manual(book, tmp_path):
    r = submit("captcha_after_submit.html", book, approve("captcha_after_submit.html", book, tmp_path), tmp_path)
    assert r.outcome == SubmitOutcome.BLOCKED and r.clicked


def test_redirect_to_confirmation_page_with_reference(book, tmp_path):
    r = submit("redirect_confirmation.html", book, approve("redirect_confirmation.html", book, tmp_path), tmp_path)
    assert r.outcome == SubmitOutcome.CONFIRMED and r.confirmation_number == "RC-2026-0042"
    assert r.final_url.endswith("thank_you.html")


def test_multi_page_submission_without_feedback_is_unverified(book, tmp_path):
    r = submit("multi_page.html", book, approve("multi_page.html", book, tmp_path), tmp_path)
    assert r.clicked and r.outcome == SubmitOutcome.UNVERIFIED


def test_click_submit_only_clicks_the_approved_button():
    from playwright.sync_api import sync_playwright

    from app.services.applications.browser import find_buttons

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        page = b.new_page()
        page.goto((FORMS / "submit_trap.html").as_uri())
        [button] = find_buttons(page)
        with pytest.raises(SubmitGuardError):
            click_submit(page, button, "Submit application")          # different label
        with pytest.raises(SubmitGuardError):
            click_submit(page, {"id": button["id"], "label": "Next"}, "Next")  # not a submit button
        assert page.evaluate("document.body.getAttribute('data-submitted')") is None
        b.close()


def test_waits_while_the_site_is_still_sending(book, tmp_path):
    """Regression (Zscaler, 2026-11-27): the button was still spinning when the page was judged."""
    r = submit("slow_submit.html", book, approve("slow_submit.html", book, tmp_path), tmp_path)
    assert r.outcome == SubmitOutcome.CONFIRMED and r.waited_seconds >= 3
    assert "Thank you for applying" in r.confirmation


def test_gives_up_waiting_and_stays_unverified(book, tmp_path):
    """A site that never answers: after submit_wait_seconds it's UNVERIFIED (never APPLIED, never retried)."""
    b = ApplicationBrowser(headless=True, timeout_seconds=10, screenshot_dir=tmp_path / "s", submit_wait_seconds=3)
    page = tmp_path / "hang.html"
    page.write_text((FORMS / "slow_submit.html").read_text(encoding="utf-8").replace("4000", "600000"), encoding="utf-8")
    approved = approve("slow_submit.html", book, tmp_path)
    r = b.submit(page.as_uri(), book, approved, tag="hang")
    assert r.clicked and r.outcome == SubmitOutcome.UNVERIFIED and 2.5 <= r.waited_seconds < 8


# ---------------------------------------------------------------- emailed security codes (Greenhouse)

def test_security_code_from_your_email_completes_the_submission(book, tmp_path):
    asked = []
    approved = approve("security_code.html", book, tmp_path)
    r = browser(tmp_path).submit((FORMS / "security_code.html").as_uri(), book, approved, tag="t",
                                 code_provider=lambda sent_after: asked.append(sent_after) or "4B7Q9X21")
    assert r.outcome == SubmitOutcome.CONFIRMED and r.security_code == "entered"
    assert len(asked) == 1 and asked[0].tzinfo is not None           # asked once, with the click time
    assert any("security-code" in s for s in r.screenshots)


def test_no_code_email_means_not_submitted_and_left_to_you(book, tmp_path):
    approved = approve("security_code.html", book, tmp_path)
    r = browser(tmp_path).submit((FORMS / "security_code.html").as_uri(), book, approved, tag="t",
                                 code_provider=lambda sent_after: None)
    assert r.outcome == SubmitOutcome.BLOCKED and "no matching code email" in r.detail
    off = browser(tmp_path).submit((FORMS / "security_code.html").as_uri(), book, approved, tag="t")
    assert off.outcome == SubmitOutcome.BLOCKED and "switched off" in off.detail
    assert off.waited_seconds < 10   # stops waiting as soon as the code prompt appears


def test_wrong_code_is_reported_never_confirmed(book, tmp_path):
    approved = approve("security_code.html", book, tmp_path)
    r = browser(tmp_path).submit((FORMS / "security_code.html").as_uri(), book, approved, tag="t",
                                 code_provider=lambda sent_after: "00000000")
    assert r.outcome == SubmitOutcome.REJECTED and "Incorrect security code" in r.detail
