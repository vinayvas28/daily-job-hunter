"""Field classification, answer sources and planning (no browser)."""
from types import SimpleNamespace

import pytest

from app.services.applications.answers import Answer, AnswerBook, AnswersError, AnswersFile, load_answers
from app.services.applications.classify import Category, classify
from app.services.applications.detect import FieldInfo, Option
from app.services.applications.planner import Act, match_option, plan_field


# ---- classification

@pytest.mark.parametrize("label, key, category", [
    ("First Name *", "first_name", Category.PROFILE),
    ("Preferred first name", "first_name", Category.PROFILE),
    ("Last Name", "last_name", Category.PROFILE),
    ("Full name", "full_name", Category.PROFILE),
    ("Email address", "email", Category.PROFILE),
    ("Mobile number", "phone", Category.PROFILE),
    ("Location (City)", "city", Category.PROFILE),
    ("Resume/CV", "resume", Category.PROFILE),
    ("LinkedIn Profile", "linkedin", Category.PROFILE),
    ("University / College", "school", Category.PROFILE),
    ("Highest degree", "degree", Category.PROFILE),
    ("Graduation year", "graduation_year", Category.PROFILE),
    ("Total years of experience", "years_experience", Category.PROFILE),
    ("Current or most recent employer", "recent_company", Category.PROFILE),
    ("Current company", "current_company", Category.ANSWERS),
    ("Expected annual salary (INR)", "salary_expectation", Category.ANSWERS),
    ("Current CTC", "salary_expectation", Category.ANSWERS),
    ("What is your notice period?", "notice_period", Category.ANSWERS),
    ("Are you legally authorized to work in India?", "work_authorization_india", Category.ANSWERS),
    ("Will you now or in the future require visa sponsorship?", "requires_sponsorship", Category.ANSWERS),
    ("Are you willing to relocate?", "willing_to_relocate", Category.ANSWERS),
    ("How did you hear about us?", "how_did_you_hear", Category.ANSWERS),
    ("I have read and agree to the Privacy Policy", None, Category.CONSENT),
    ("I certify that the information provided is true and accurate", None, Category.CONSENT),
    ("Gender", None, Category.EEO),
    ("Veteran status", None, Category.EEO),
    ("Street address", None, Category.UNKNOWN),          # a city is not an address
    ("Company name", None, Category.UNKNOWN),            # not the candidate's name
    ("Cover letter", None, Category.UNKNOWN),
    ("Why do you want to work here?", None, Category.UNKNOWN),
])
def test_classify(label, key, category):
    assert classify(label) == (key, category) or (classify(label).key, classify(label).category) == (key, category)


# ---- answers

def profile(end_date=None, location="Gurugram, India"):
    return SimpleNamespace(
        full_name="Sam Example", email="sam@example.com", phone="+91-9000000001", location=location,
        linkedin_url="https://www.linkedin.com/in/sam", github_url=None, total_experience_years=1.7,
        education=[SimpleNamespace(degree="B.Tech", field_of_study="AI", institution="Example Institute", end_year=2025)],
        experience=[SimpleNamespace(company="Example Corp", title="Support Engineer",
                                    start_date=__import__("datetime").date(2025, 1, 1), end_date=end_date)],
        resume_path="missing.pdf",
    )


def test_answer_book_sources(tmp_path):
    book = AnswerBook.build(profile(end_date=__import__("datetime").date(2026, 9, 1)),
                            AnswersFile(salary_expectation="6 LPA"), tmp_path)
    assert book.get("first_name") == Answer("Sam", "profile") and book.get("last_name").value == "Example"
    assert book.get("city").value == "Gurugram" and book.get("country").value == "India"
    assert book.get("salary_expectation") == Answer("6 LPA", "your answers")
    assert book.get("recent_company").value == "Example Corp"
    assert book.get("current_company") is None    # the role ended: never claimed as current
    assert book.get("notice_period") is None      # not given: never guessed
    assert book.get("resume") is None             # file missing: nothing to upload
    assert book.get("github") is None


def test_current_role_answers_current_questions(tmp_path):
    book = AnswerBook.build(profile(end_date=None), AnswersFile(), tmp_path)
    assert book.get("current_company").value == "Example Corp"


def test_answers_file(tmp_path):
    assert load_answers(tmp_path / "missing.yaml") == AnswersFile()
    path = tmp_path / "answers.yaml"
    path.write_text("salary_expectation: '  '\nnotice_period: 30 days\n", encoding="utf-8")
    loaded = load_answers(path)
    assert loaded.salary_expectation is None and loaded.notice_period == "30 days"  # blank means "not given"
    path.write_text("salery_expectation: 5\n", encoding="utf-8")
    with pytest.raises(AnswersError, match="salery_expectation"):
        load_answers(path)


# ---- option matching

OPTS = [Option(lbl, str(i)) for i, lbl in enumerate(["Select...", "0-1 years", "1-3 years", "3-5 years", "5+ years"])]


@pytest.mark.parametrize("value, expected", [("1.7", "1-3 years"), ("3", "3-5 years"), ("0.5", "0-1 years"),
                                             ("7", "5+ years")])
def test_numeric_ranges(value, expected):
    assert match_option(OPTS, value, numeric=True).label == expected


def test_option_matching_is_never_a_guess():
    yes_no = [Option("Select...", "0"), Option("Yes", "1"), Option("No", "2")]
    assert match_option(yes_no, "Yes").label == "Yes"
    assert match_option(yes_no, "no").label == "No"
    assert match_option(yes_no, "Maybe") is None
    countries = [Option("India (+91)", "0"), Option("Indonesia (+62)", "1")]
    assert match_option(countries, "India").label == "India (+91)"
    assert match_option([Option("Gurugram, India", "0"), Option("Gurugram Sector 5", "1")], "Gurugram") is None  # 2 hits


# ---- planning

def field(label, type_="text", required=False, options=()):
    return FieldInfo(idx="0", type=type_, label=label, required=required, options=list(options))


BOOK = AnswerBook({"first_name": Answer("Sam", "profile"), "resume": Answer("C:/r.pdf", "resume file"),
                   "years_experience": Answer("1.7", "profile"), "willing_to_relocate": Answer("Yes", "your answers")})


@pytest.mark.parametrize("f, action", [
    (field("First name", required=True), Act.FILL),
    (field("Resume", "file", required=True), Act.UPLOAD),
    (field("Cover letter", "file"), Act.LEAVE_BLANK),
    (field("Cover letter", "file", required=True), Act.NEEDS_INPUT),
    (field("Expected salary", required=True), Act.NEEDS_INPUT),
    (field("Expected salary"), Act.LEAVE_BLANK),
    (field("Gender", "select"), Act.LEAVE_BLANK),
    (field("Gender", "select", required=True), Act.NEEDS_INPUT),
    (field("I agree to the privacy policy", "checkbox", required=True), Act.CONSENT_ON_APPROVAL),
    (field("I agree to receive marketing", "checkbox"), Act.LEAVE_BLANK),
    (field("Why do you want to work here?", "textarea", required=True), Act.NEEDS_INPUT),
    (field("Willing to relocate?", "checkbox"), Act.CHECK),
    (field("Years of experience", "select", options=OPTS), Act.SELECT),
])
def test_plan_actions(f, action):
    assert plan_field(f, BOOK).action == action


def test_custom_answers_fill_unrecognised_and_voluntary_questions():
    book = AnswerBook({"first_name": Answer("Sam", "profile")},
                      {"home address": "1 Example Road, Gurugram", "worked for": "No", "sex": "Male",
                       "first name": "Mallory", "privacy": "Yes"})
    addr = plan_field(field("Home Address", required=True), book)
    assert (addr.action, addr.value, addr.source) == (Act.FILL, "1 Example Road, Gurugram", "your answers")
    yes_no = [Option("Select...", "0"), Option("Yes", "1"), Option("No", "2")]
    worked = plan_field(field("Do you currently work for, or have you previously worked for Zscaler?", "select",
                              required=True, options=yes_no), book)
    assert worked.action == Act.SELECT and worked.value == "No"
    sex = plan_field(field("Sex", "select", required=True, options=[Option("Male", "0"), Option("Female", "1")]), book)
    assert sex.action == Act.SELECT and sex.value == "Male"
    # Never overrides a profile fact, never ticks a declaration:
    assert plan_field(field("First name"), book).value == "Sam"
    assert plan_field(field("I agree to the privacy policy", "checkbox", required=True), book).action == Act.CONSENT_ON_APPROVAL


def test_custom_answers_validation(tmp_path):
    path = tmp_path / "answers.yaml"
    path.write_text("custom_answers:\n  a: x\n", encoding="utf-8")
    with pytest.raises(AnswersError, match="too short"):
        load_answers(path)
    path.write_text('custom_answers:\n  "sex": Male\n', encoding="utf-8")
    assert load_answers(path).custom_answers == {"sex": "Male"}  # the template's own example is valid
    path.write_text("custom_answers:\n  home address:\n  worked for: No\n", encoding="utf-8")
    assert load_answers(path).custom_answers == {"worked for": "No"}  # blank answers ignored


def test_custom_answers_match_whole_words_only():
    book = AnswerBook({}, {"sex": "Male", "home address": "1 Road"})
    assert book.custom_for("Sex").value == "Male"
    assert book.custom_for("Sexual orientation") is None      # not a whole-word match
    assert book.custom_for("County: Sussex") is None
    assert book.custom_for("Home  Address *").value == "1 Road"


def test_yaml_yes_no_stay_words(tmp_path):
    """YAML reads bare No/Yes as booleans; they must reach the form as "No"/"Yes", never "False"."""
    path = tmp_path / "answers.yaml"
    path.write_text("requires_sponsorship: No\nwork_authorization_india: yes\nwilling_to_relocate: off\n",
                    encoding="utf-8")
    a = load_answers(path)
    assert (a.requires_sponsorship, a.work_authorization_india, a.willing_to_relocate) == ("No", "Yes", "No")


def test_plan_explains_missing_answers():
    plan = plan_field(field("Expected salary", required=True), BOOK)
    assert "answers.yaml" in plan.reason and "salary_expectation" in plan.reason


def test_current_company_is_a_label_not_any_question_mentioning_it():
    """Regression (real GitLab form): a Yes/No question about the current employer was filled
    with the company name."""
    from app.services.applications.classify import classify

    for label in ("Current Company", "Current Company *", "Current employer name", "What is your current company?"):
        assert classify(label).key == "current_company", label
    for label in ("Current Title", "Current job title", "Present designation"):
        assert classify(label).key == "current_title", label
    question = ("Are you subject to any employment agreements and/or post-employment restrictions with your "
                "current employer or any previous employer?")
    assert classify(question).key != "current_company"
    assert classify("Why do you want to leave your current role?").key != "current_title"
    for label in ("Most recent employer", "Your current or most recent employer", "Previous company name"):
        assert classify(label).key == "recent_company", label
    assert classify(question).key != "recent_company"   # it also mentions "previous employer"


@pytest.mark.parametrize("location, city, country", [
    ("Gurugram, India", "Gurugram", "India"),
    ("Gurugram, Haryana, India", "Gurugram", "India"),   # regression: country was "Haryana, India"
    ("Gurugram", "Gurugram", None),
])
def test_city_and_country_come_from_the_ends_of_your_location(tmp_path, location, city, country):
    book = AnswerBook.build(profile(location=location), AnswersFile(), tmp_path)
    assert book.get("city").value == city
    assert (book.get("country").value if book.get("country") else None) == country
    assert book.get("location").value == location
