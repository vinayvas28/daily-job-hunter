"""Decide, per field, what (if anything) to put in it. Pure function: no browser.

Every FILL / SELECT / UPLOAD carries the value AND its source. Anything the
answer book can't supply is either left blank (optional) or reported as
NEEDS_INPUT (required). Nothing is ever invented to make a form "complete".
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from app.services.applications.answers import AnswerBook
from app.services.applications.classify import Category, classify
from app.services.applications.detect import FieldInfo, Option


class Act:
    FILL = "FILL"
    SELECT = "SELECT"                    # native <select>, radio group, or combobox option
    CHECK = "CHECK"                      # a non-consent checkbox whose answer is "yes"
    UPLOAD = "UPLOAD"
    LEAVE_BLANK = "LEAVE_BLANK"
    NEEDS_INPUT = "NEEDS_INPUT"
    CONSENT_ON_APPROVAL = "CONSENT_ON_APPROVAL"  # ticked only when you approve submission (Phase 6b)
    CONSENT_TICKED = "CONSENT_TICKED"            # submission run: an approved declaration, now ticked


@dataclass
class FieldPlan:
    field: FieldInfo
    key: str | None
    category: str
    action: str
    value: str | None = None
    option: Option | None = None
    source: str = ""
    reason: str = ""
    # A fuller form of the same answer, used ONLY to tell apart options the short value matches
    # equally (city "Gurugram" -> your profile location "Gurugram, Haryana, India").
    hint: str | None = None

    @property
    def label(self) -> str:
        return self.field.clean_label or f"({self.field.type} field)"


_PLACEHOLDER = re.compile(r"^\s*(select|choose|please select|--|—|-)\b.*$|^\s*$", re.I)
_YES = {"yes", "y", "true", "i am", "i do", "authorised", "authorized"}
_NO = {"no", "n", "false", "i am not", "i do not", "not required"}
_TEXT_TYPES = {"text", "email", "tel", "url", "number", "search", "textarea"}
_ANSWERS_HINT = "add it to data/private/answers.yaml"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+]+", " ", s.lower()).strip()


def _range(label: str) -> tuple[float, float] | None:
    t = label.lower()
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None
    if re.search(r"less than|under|below|<", t):
        return (0.0, nums[0])
    if re.search(r"\+|or more|and above|over|more than|>", t) and len(nums) == 1:
        return (nums[0], math.inf)
    if len(nums) >= 2:
        return (nums[0], nums[1])
    return (nums[0], nums[0])


def match_option(options: list[Option], answer: str, numeric: bool = False) -> Option | None:
    """The single option that matches ``answer``, or None (never a best guess)."""
    opts = [o for o in options if not _PLACEHOLDER.match(o.label)]
    a = _norm(answer)
    exact = [o for o in opts if _norm(o.label) == a]
    if len(exact) == 1:
        return exact[0]
    if numeric:
        try:
            value = float(answer)
        except ValueError:
            value = None
        if value is not None:
            # Ranges are half-open [low, high): 3 years falls in "3-5", not "1-3".
            hits = []
            for o in opts:
                r = _range(o.label)
                if r and (r[0] <= value < r[1] or r[0] == r[1] == value):
                    hits.append(o)
            return hits[0] if len(hits) == 1 else None
    first = a.split(" ")[0] if a else ""
    if first in _YES or first in _NO:
        wanted = "yes" if first in _YES else "no"
        hits = [o for o in opts if _norm(o.label).split(" ")[:1] == [wanted]]
        return hits[0] if len(hits) == 1 else None
    # Whole words first: "India" matches "India +91" but not "British Indian Ocean Territory".
    words = set(a.split())
    whole = [o for o in opts if words and words <= set(_norm(o.label).split())]
    if len(whole) == 1:
        return whole[0]
    if whole:
        return None  # several options contain the answer: never pick one
    contains = [o for o in opts if len(a) >= 3 and (a in _norm(o.label) or _norm(o.label) in a and len(_norm(o.label)) >= 3)]
    return contains[0] if len(contains) == 1 else None


def plan_field(field: FieldInfo, book: AnswerBook) -> FieldPlan:
    kind = classify(field.clean_label)
    plan = FieldPlan(field, kind.key, kind.category, Act.LEAVE_BLANK)

    if kind.category == Category.CONSENT:
        if field.type == "checkbox":
            if field.required:
                plan.action, plan.reason = Act.CONSENT_ON_APPROVAL, "legal declaration: ticked only after you approve"
            else:
                plan.reason = "optional consent: left unticked"
        else:
            plan.action = Act.NEEDS_INPUT if field.required else Act.LEAVE_BLANK
            plan.reason = "declaration requiring your own words"
        return plan
    # Your own custom answer for this exact question (never overrides profile facts, never
    # ticks consent boxes; those were handled above or below by category).
    custom = book.custom_for(field.clean_label) if kind.category != Category.PROFILE else None

    if kind.category == Category.EEO and custom is None:
        plan.action = Act.NEEDS_INPUT if field.required else Act.LEAVE_BLANK
        plan.reason = ("voluntary self-identification: only you can answer (custom_answers in answers.yaml)"
                       if field.required else "voluntary: left blank")
        return plan

    answer = custom or (book.get(kind.key) if kind.key else None)
    if answer is None:
        if field.required:
            plan.action = Act.NEEDS_INPUT
            if kind.key is None:
                plan.reason = "question not recognised: answer it via custom_answers in answers.yaml"
            elif kind.category == Category.ANSWERS:
                plan.reason = f"only you can answer this: {_ANSWERS_HINT} ({kind.key})"
            else:
                plan.reason = f"not in your profile ({kind.key})"
        else:
            plan.reason = "optional, no answer available" if kind.key else "optional, not recognised"
        return plan

    plan.source = answer.source
    if field.type == "file":
        if kind.key == "resume":
            plan.action, plan.value = Act.UPLOAD, answer.value
        else:
            plan.action = Act.NEEDS_INPUT if field.required else Act.LEAVE_BLANK
            plan.reason = "file upload other than your resume"
        return plan
    if field.type in ("select", "radio", "combobox"):
        full = book.get("location") if kind.key == "city" and not custom else None
        # Only a fuller form of the SAME answer ("Gurugram" -> "Gurugram, Haryana, India"), never another place.
        if full is not None and _norm(full.value) != _norm(answer.value) \
                and _norm(full.value).split()[: len(_norm(answer.value).split())] == _norm(answer.value).split():
            plan.hint = full.value
        if field.type == "combobox" and not field.options:
            plan.action, plan.value = Act.SELECT, answer.value  # options appear after typing
            return plan
        option = match_option(field.options, answer.value, numeric=kind.key == "years_experience")
        if option is None and plan.hint:
            option = match_option(field.options, plan.hint)
        if option is None:
            plan.action = Act.NEEDS_INPUT if field.required else Act.LEAVE_BLANK
            plan.reason = f'no option matches your answer "{answer.value}"'
            return plan
        plan.action, plan.option, plan.value = Act.SELECT, option, option.label
        return plan
    if field.type == "checkbox":
        first = _norm(answer.value).split(" ")[:1]
        if first and first[0] in _YES:
            plan.action, plan.value = Act.CHECK, "checked"
        else:
            plan.reason = f'your answer is "{answer.value}"'
        return plan
    if field.type in _TEXT_TYPES:
        plan.action, plan.value = Act.FILL, answer.value
        return plan
    plan.action = Act.NEEDS_INPUT if field.required else Act.LEAVE_BLANK
    plan.reason = f"unsupported field type {field.type}"
    return plan


def plan_fields(fields: list[FieldInfo], book: AnswerBook) -> list[FieldPlan]:
    return [plan_field(f, book) for f in fields]
