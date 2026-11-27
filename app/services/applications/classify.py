"""Map a form field's label to what it asks for, and how it may be answered.

Categories:
  PROFILE   - a fact from your profile/resume: filled automatically
  ANSWERS   - something only you can state (salary, notice, eligibility): filled
              only from data/private/answers.yaml, otherwise you're asked
  CONSENT   - legal declarations / privacy acknowledgements: never ticked while
              preparing; listed for your approval and ticked only on submission
  EEO       - voluntary demographic questions: left blank (asked if required)
  UNKNOWN   - anything else: left blank if optional, asked if required
Rules are ordered: more specific patterns come first ("company name" is not "name").
"""
from __future__ import annotations

import re
from dataclasses import dataclass


class Category:
    PROFILE = "PROFILE"
    ANSWERS = "ANSWERS"
    CONSENT = "CONSENT"
    EEO = "EEO"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class FieldKind:
    key: str | None
    category: str


_RULES: list[tuple[str | None, str, re.Pattern[str]]] = [(k, c, re.compile(p, re.I)) for k, c, p in [
    # Consent / legal declarations (checked early: "I agree that my name ..." is consent, not a name)
    (None, Category.CONSENT, r"\b(i (have read|agree|consent|confirm|certify|acknowledge|understand|declare|attest)|"
                             r"privacy (policy|notice)|terms (and|&) conditions|consent to|data (processing|retention)|"
                             r"information (provided|i have provided) is (true|accurate))"),
    # Voluntary self-identification
    (None, Category.EEO, r"\b(gender|\bsex\b|race|ethnic|veteran|disabilit|pronoun|sexual orientation|hispanic|latino|"
                         r"transgender|caste|religion|marital|date of birth|\bage\b)"),
    # Things only the candidate can state
    ("salary_expectation", Category.ANSWERS, r"\b(salary|compensation|ctc|expected pay|pay expectation|remuneration)"),
    ("notice_period", Category.ANSWERS, r"\bnotice period\b"),
    ("earliest_start_date", Category.ANSWERS, r"\b(earliest start|start date|when can you (start|join)|availability to (start|join)|date of joining)"),
    # "Do you ... require a work visa/permit" asks about sponsorship, not current eligibility.
    ("requires_sponsorship", Category.ANSWERS, r"\bsponsor|\brequire\b.{0,60}\b(visa|work permit|permit)\b"),
    ("work_authorization_india", Category.ANSWERS, r"\b(authori[sz]ed to work|work authori[sz]ation|right to work|"
                                                   r"legally (eligible|authori[sz]ed|permitted)|eligib\w* to work|work permit|visa)"),
    ("willing_to_relocate", Category.ANSWERS, r"\brelocat"),
    ("how_did_you_hear", Category.ANSWERS, r"\b(how did you (hear|find|learn)|where did you (hear|find)|referr(al|ed) source|source of (application|referral))"),
    # Employment (most recent before current: "current or most recent employer" is the most recent one).
    # Only SHORT field labels ("Current Company", "Most recent employer name"): a question that merely
    # mentions an employer ("Are you subject to any employment agreements ... with your current employer
    # or any previous employer?", real GitLab form 2026-11-27) is not that field -> custom_answers.
    ("recent_company", Category.PROFILE,
     r"^(what (is|was) )?(your )?((current|present) or )?(most recent|previous|last) (company|employer|organi[sz]ation)( name)?\s*\??$"),
    ("recent_title", Category.PROFILE,
     r"^(what (is|was) )?(your )?((current|present) or )?(most recent|previous|last) (job )?(title|position|role|designation)\s*\??$"),
    ("current_company", Category.ANSWERS,
     r"^(what is )?(your )?(current|present) (company|employer|organi[sz]ation)( name)?\s*\??$"),
    ("current_title", Category.ANSWERS,
     r"^(what is )?(your )?(current|present) (job )?(title|position|role|designation)\s*\??$"),
    # Documents and links
    ("resume", Category.PROFILE, r"\b(resume|résumé|\bcv\b|curriculum vitae)"),
    (None, Category.UNKNOWN, r"\bcover letter"),
    ("linkedin", Category.PROFILE, r"linked\s?in"),
    ("github", Category.PROFILE, r"\bgithub"),
    ("website", Category.ANSWERS, r"\b(website|portfolio|personal (site|url))"),
    # Education
    ("graduation_year", Category.PROFILE, r"\b(graduation|grad|completion|passing) (year|date)|year of (graduation|passing)"),
    ("school", Category.PROFILE, r"\b(school|university|college|institut(e|ion)|alma mater)"),
    ("field_of_study", Category.PROFILE, r"\b(field of study|major|discipline|specialization|specialisation)"),
    ("degree", Category.PROFILE, r"\b(degree|qualification|education level|highest education)"),
    ("years_experience", Category.PROFILE, r"\b(years of (relevant |professional |total |work )?experience|how many years|total experience)"),
    # Contact and identity (after the specific rules above)
    ("email", Category.PROFILE, r"\be-?mail"),
    ("phone", Category.PROFILE, r"\b(phone|mobile|contact number|cell)"),
    ("country", Category.PROFILE, r"^\s*country\b|\bcountry of residence"),
    (None, Category.UNKNOWN, r"\b(street|address|postal|zip|pin ?code)"),   # a city is not an address
    ("city", Category.PROFILE, r"\b(city|location|where are you (currently )?(based|located)|current location)"),
    ("first_name", Category.PROFILE, r"\b(first|given) name|forename|preferred first name"),
    ("last_name", Category.PROFILE, r"\b(last|family) name|surname"),
    ("full_name", Category.PROFILE, r"^\s*(full |legal |your )?name\s*$|\bfull name\b"),
]]


def classify(label: str) -> FieldKind:
    text = re.sub(r"\s+", " ", (label or "").replace("*", " ")).strip()
    for key, category, pattern in _RULES:
        if pattern.search(text):
            return FieldKind(key, category)
    return FieldKind(None, Category.UNKNOWN)
