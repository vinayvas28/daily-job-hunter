"""Form filling against LOCAL DEMO FORMS in a real headless Chromium.

These are the "permitted demo forms" (tests/fixtures/forms/*.html, fictional
companies). No network: every page is a local file. Skipped if Playwright's
Chromium isn't installed.
"""
from pathlib import Path

import pytest

from app.services.applications.answers import Answer, AnswerBook
from app.services.applications.browser import ApplicationBrowser, Outcome, SubmitGuardError, click_navigation
from tests.analysis_helpers import make_text_pdf

FORMS = Path(__file__).parent / "fixtures" / "forms"

try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as _p:
        _p.chromium.launch(headless=True).close()
    HAVE_BROWSER = True
except Exception:  # noqa: BLE001
    HAVE_BROWSER = False

pytestmark = pytest.mark.skipif(not HAVE_BROWSER, reason="Playwright Chromium not installed")


@pytest.fixture
def book(tmp_path):
    resume = make_text_pdf(tmp_path / "resume.pdf")
    values = {
        "first_name": "Sam", "last_name": "Example", "full_name": "Sam Example", "email": "sam@example.com",
        "phone": "+91-9000000001", "city": "Gurugram", "location": "Gurugram, India", "country": "India",
        "linkedin": "https://www.linkedin.com/in/sam-example", "years_experience": "1.7",
        "degree": "B.Tech", "school": "Example Institute", "graduation_year": "2025",
    }
    book = {k: Answer(v, "profile") for k, v in values.items()}
    book["resume"] = Answer(str(resume), "resume file")
    return AnswerBook(book)


def run(name, book, tmp_path, **kw):
    browser = ApplicationBrowser(headless=True, timeout_seconds=10, screenshot_dir=tmp_path / "shots", **kw)
    return browser.prepare((FORMS / name).as_uri(), book, tag=name.split(".")[0])


def by_label(result):
    return {f.label: f for f in result.fields}


def test_single_page_fills_facts_and_stops_before_submit(book, tmp_path):
    r = run("single_page.html", book, tmp_path)
    f = by_label(r)
    assert f["First Name"].shown == "Sam" and f["Last Name"].shown == "Example"
    assert f["Email"].shown == "sam@example.com" and f["Phone"].shown == "+91-9000000001"
    assert f["Location (City)"].shown == "Gurugram"
    assert f["Resume/CV"].action == "UPLOAD" and f["Resume/CV"].shown == "resume.pdf"   # hidden input behind "Attach"
    assert f["LinkedIn Profile"].shown.endswith("sam-example")
    assert f["Years of relevant experience"].shown == "1-3 years"                       # 1.7 -> range
    assert r.submit_label == "Submit application"
    assert len(r.screenshots) == 1 and Path(r.screenshots[0]).is_file()


def test_single_page_never_guesses(book, tmp_path):
    r = run("single_page.html", book, tmp_path)
    f = by_label(r)
    for label in ("Expected annual salary (INR)", "Are you legally authorized to work in India?",
                  "Will you now or in the future require visa sponsorship?"):
        assert f[label].action == "NEEDS_INPUT" and f[label].shown == "", label
    assert f["Gender"].action == "LEAVE_BLANK"                         # voluntary: never answered
    assert f["How did you hear about us?"].action == "LEAVE_BLANK"     # optional, no answer given
    assert f["Website"].action == "LEAVE_BLANK"
    assert f["I have read and agree to the Privacy Policy"].action == "CONSENT_ON_APPROVAL"
    assert f["I consent to being contacted about future roles"].action == "LEAVE_BLANK"
    assert "Leave this field empty" not in f                           # honeypot never touched
    assert r.outcome == Outcome.NEEDS_INPUT


def test_single_page_with_your_answers_is_ready_and_not_submitted(book, tmp_path):
    for key, value in {"salary_expectation": "600000", "work_authorization_india": "Yes",
                       "requires_sponsorship": "No"}.items():
        book._values[key] = Answer(value, "your answers")
    r = run("single_page.html", book, tmp_path)
    f = by_label(r)
    assert f["Expected annual salary (INR)"].shown == "600000" and f["Expected annual salary (INR)"].source == "your answers"
    assert f["Are you legally authorized to work in India?"].shown == "Yes"
    assert f["Will you now or in the future require visa sponsorship?"].shown == "No"
    assert r.outcome == Outcome.READY and not r.needs_input
    assert [c.label for c in r.consent] == ["I have read and agree to the Privacy Policy"]


def test_multi_page_navigation(book, tmp_path):
    r = run("multi_page.html", book, tmp_path)
    assert r.pages == 3 and len(r.screenshots) == 3
    f = by_label(r)
    assert f["University / College"].shown == "Example Institute" and f["Highest degree"].shown == "B.Tech"
    assert f["Graduation year"].shown == "2025" and f["Total years of experience"].shown == "1-2 years"
    assert f["Upload your CV"].page == 3 and f["Upload your CV"].shown == "resume.pdf"  # not uploaded on page 1
    assert r.submit_label == "Submit" and r.outcome == Outcome.READY


def test_multi_page_stops_when_required_info_is_missing(book, tmp_path):
    del book._values["school"]
    r = run("multi_page.html", book, tmp_path)
    assert r.pages == 2 and r.outcome == Outcome.NEEDS_INPUT
    assert [n.label for n in r.needs_input] == ["University / College"]


def test_posting_link_is_followed_to_the_form(book, tmp_path):
    r = run("posting_with_link.html", book, tmp_path)
    assert r.final_url.endswith("multi_page.html") and r.outcome == Outcome.READY


@pytest.mark.parametrize("form, kind", [("captcha.html", "captcha"), ("login.html", "login")])
def test_blockers_stop_everything(book, tmp_path, form, kind):
    r = run(form, book, tmp_path)
    assert r.outcome == Outcome.BLOCKED and r.blocker.kind == kind
    assert r.fields == []  # nothing typed into a blocked page
    assert len(r.screenshots) == 1


def test_invisible_captcha_is_noted_not_blocking(book, tmp_path):
    r = run("invisible_captcha.html", book, tmp_path)
    assert r.outcome == Outcome.READY and r.invisible_captcha


def test_combobox_picks_the_single_matching_option(book, tmp_path):
    r = run("combobox.html", book, tmp_path)
    assert by_label(r)["Location (City)"].shown == "Gurugram, Haryana, India"


def test_combobox_without_matching_option_lists_the_choices(book, tmp_path):
    """Real Zscaler case: the answer ("Social media") isn't an option. Never guessed; the choices are shown."""
    book._values["city"] = Answer("Mumbai", "profile")  # the demo list has no Mumbai
    r = run("combobox.html", book, tmp_path)
    f = by_label(r)["Location (City)"]
    assert f.action == "NEEDS_INPUT" and f.shown == ""
    assert 'no option matches "Mumbai"' in f.reason and "Pune, Maharashtra, India" in f.reason


def test_submit_like_buttons_are_never_clicked(book, tmp_path):
    from playwright.sync_api import sync_playwright

    for form in ("submit_trap.html", "one_click.html", "single_page.html", "multi_page.html"):
        run(form, book, tmp_path)
    # Re-open each page and confirm nothing was ever submitted (state is per page load,
    # so check within one session instead):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto((FORMS / "submit_trap.html").as_uri())
        from app.services.applications.browser import find_buttons

        [button] = find_buttons(page)
        with pytest.raises(SubmitGuardError, match="Submit and continue"):
            click_navigation(page, button)
        assert page.evaluate("document.body.getAttribute('data-submitted')") is None
        browser.close()


def test_greenhouse_structures(book, tmp_path):
    """Regressions from the first real Greenhouse form (Zscaler, 2026-11-27)."""
    r = run("greenhouse_like.html", book, tmp_path)
    labels = [f.label for f in r.fields]
    f = by_label(r)
    # 1. Resume behind an "Attach" label is recognised by its id and uploaded; cover letter is left blank
    assert f["resume"].action == "UPLOAD" and f["resume"].shown == "resume.pdf"
    assert f["cover letter"].action == "LEAVE_BLANK"
    # 2. "India" picks "India +91", not "British Indian Ocean Territory +246"
    assert f["Country"].shown == "India +91"
    # 3. Invisible react-select validation proxies are not separate questions
    assert not any(lbl.startswith("Select") for lbl in labels) and labels.count("Country") == 1
    # 4. A visa question is about sponsorship (only you can answer)
    assert "requires_sponsorship" in f["Do you, now or in the future, require a work visa to work in the "
                                       "country for which you are applying?"].reason
    # 5. "I Agree" carries its question, and is a declaration held for approval
    consent = [c.label for c in r.consent]
    assert consent == ["I acknowledge that I have read the Candidate Privacy Notice: I Agree"]
    # 6. "Sex" is voluntary self-identification: left blank
    assert f["Sex"].action == "LEAVE_BLANK"
    assert r.submit_label == "Apply"


def test_reported_submit_button_prefers_the_real_one(book, tmp_path):
    """A top-of-page "Apply" (scroll link) next to the real "Submit application" (real Zscaler page)."""
    page = tmp_path / "two_buttons.html"
    page.write_text('<button type="button">Apply</button><form><label for="f">First Name</label><input id="f">'
                    '<button type="submit">Submit application</button></form>', encoding="utf-8")
    r = ApplicationBrowser(headless=True, timeout_seconds=10).prepare(page.as_uri(), book)
    assert r.submit_label == "Submit application"


def test_trap_and_one_click_outcomes(book, tmp_path):
    trap = run("submit_trap.html", book, tmp_path)
    assert trap.outcome == Outcome.READY and trap.submit_label == "Submit and continue"  # stops before it
    one_click = run("one_click.html", book, tmp_path)
    assert one_click.outcome == Outcome.NO_FORM  # the "Apply" BUTTON is not followed


def test_ambiguous_city_is_settled_only_by_your_full_location(book, tmp_path):
    """Regression (real GitLab form): "Gurugram" matched "Gurugram, Haryana" AND "Gurugram, Uttarakhand"."""
    page = tmp_path / "two_gurugrams.html"
    page.write_text((FORMS / "combobox.html").read_text(encoding="utf-8").replace(
        "'Gurgaon (old name), India'", "'Gurugram, Uttarakhand, India'"), encoding="utf-8")
    browser = ApplicationBrowser(headless=True, timeout_seconds=10)
    vague = browser.prepare(page.as_uri(), book)                        # location "Gurugram, India": still ambiguous
    assert by_label(vague)["Location (City)"].action == "NEEDS_INPUT"
    book._values["location"] = Answer("Gurugram, Haryana, India", "profile")
    exact = browser.prepare(page.as_uri(), book)
    assert by_label(exact)["Location (City)"].shown == "Gurugram, Haryana, India"
