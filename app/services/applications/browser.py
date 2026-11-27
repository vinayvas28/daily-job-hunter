"""Drive Chromium through an application form WITHOUT submitting it (Phase 6a).

Safety properties (each covered by tests on local demo forms):
  * stops at any visible CAPTCHA, login or bot wall: no bypass code exists
  * never fills invisible text fields (bot honeypots)
  * only clicks buttons that look like "Next/Continue"; a button that looks like
    Submit/Apply/Send is refused by click_navigation() and is never clicked here
  * never presses Enter in a field (which can submit a form)
  * JavaScript dialogs are dismissed, downloads are not accepted
"""
from __future__ import annotations

from datetime import datetime, timezone

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.services.applications.answers import AnswerBook
from app.services.applications.blockers import Blocker, find_blocker, has_invisible_captcha
from app.services.applications.detect import FieldInfo, detect_fields
from app.services.applications.planner import Act, FieldPlan, match_option, plan_fields

logger = logging.getLogger(__name__)

SUBMIT_RE = re.compile(r"\b(submit|send|apply|finish|complete|confirm)\b", re.I)
NEXT_RE = re.compile(r"^\s*(next|continue|save (and|&) continue|proceed|next step|go to next)\b", re.I)
_BUTTONS_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                      return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  document.querySelectorAll('[data-djh-btn]').forEach(e => e.removeAttribute('data-djh-btn'));  // one tag = one element
  const els = [...document.querySelectorAll('button, input[type=submit], input[type=button], a[role=button], [role=button]')];
  const out = [];
  let n = 0;
  for (const el of els) {
    if (!vis(el) || el.disabled) continue;
    const label = ((el.innerText || el.value || el.getAttribute('aria-label') || '') + '').replace(/\s+/g, ' ').trim();
    if (!label) continue;
    const id = 'b' + (n++);
    el.setAttribute('data-djh-btn', id);
    out.push({id, label, type: (el.getAttribute('type') || '').toLowerCase()});
  }
  return out;
}
"""


class SubmitGuardError(RuntimeError):
    """Raised if anything tries to click a submit-like button while preparing."""


class Outcome:
    READY = "READY"                # every required field filled; stopped before Submit
    NEEDS_INPUT = "NEEDS_INPUT"    # required information missing (never guessed)
    BLOCKED = "BLOCKED"            # CAPTCHA / login / bot wall: apply manually
    NO_FORM = "NO_FORM"            # no application form found
    FAILED = "FAILED"              # page error, timeout, unexpected behaviour


@dataclass
class FilledField:
    page: int
    label: str
    action: str
    value: str | None
    shown: str             # what the page shows after filling (read back)
    source: str
    required: bool
    reason: str = ""


@dataclass
class PrepareResult:
    outcome: str
    url: str
    final_url: str = ""
    fields: list[FilledField] = field(default_factory=list)
    screenshots: list[str] = field(default_factory=list)
    blocker: Blocker | None = None
    submit_label: str | None = None
    invisible_captcha: bool = False
    pages: int = 0
    error: str | None = None

    @property
    def needs_input(self) -> list[FilledField]:
        return [f for f in self.fields if f.action == Act.NEEDS_INPUT]

    @property
    def consent(self) -> list[FilledField]:
        return [f for f in self.fields if f.action == Act.CONSENT_ON_APPROVAL]


def find_buttons(page) -> list[dict]:
    return page.evaluate(_BUTTONS_JS)


# ---------------------------------------------------------------- submission (Phase 6b)
class SubmitOutcome:
    CONFIRMED = "CONFIRMED"      # clicked once and the page confirms receipt
    UNVERIFIED = "UNVERIFIED"    # clicked, but no clear evidence: never resubmit automatically
    REJECTED = "REJECTED"        # clicked, and the form reported errors
    CHANGED = "CHANGED"          # NOT clicked: the form or the values differ from what you approved
    BLOCKED = "BLOCKED"          # CAPTCHA / login (before or after the click): apply yourself
    FAILED = "FAILED"            # NOT clicked: browser/page error (safe to retry)
    DRY_RUN_OK = "DRY_RUN_OK"    # dry run: everything matched; stopped before the click


@dataclass(frozen=True)
class ApprovedForm:
    fields: list[dict]           # the snapshot shown in the review you approved
    consent_items: list[str]
    submit_label: str


@dataclass
class SubmitResult:
    outcome: str
    prepared: PrepareResult
    clicked: bool = False
    final_url: str = ""
    differences: list[str] = field(default_factory=list)
    confirmation: str | None = None
    confirmation_number: str | None = None
    detail: str = ""
    screenshots: list[str] = field(default_factory=list)
    waited_seconds: float = 0
    security_code: str = ""      # "" | requested | entered


_BUTTON_STATE_JS = r"""
(sel) => {
  const b = document.querySelector(sel);
  if (!b) return {exists: false, busy: false, label: ''};
  const label = (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const busy = b.disabled || b.getAttribute('aria-busy') === 'true' || b.getAttribute('aria-disabled') === 'true'
               || !!b.querySelector('[class*=spin], [class*=load], [role=progressbar], svg animateTransform');
  return {exists: true, busy, label};
}
"""


_COMPARABLE = {Act.FILL, Act.SELECT, Act.UPLOAD, Act.CHECK, Act.NEEDS_INPUT, Act.CONSENT_ON_APPROVAL, Act.CONSENT_TICKED}


def compare_with_approved(approved: ApprovedForm, now: PrepareResult) -> list[str]:
    """Every difference between the reviewed snapshot and the re-filled form. Empty = identical.

    Compared: the set of fields (by page + label), each field's action and value, the
    declarations, and the submit button. Optional blank fields only need to still exist.
    """
    def norm_action(action: str) -> str:
        return Act.CONSENT_ON_APPROVAL if action == Act.CONSENT_TICKED else action

    before = {(f["page"], f["label"]): f for f in approved.fields}
    after = {(f.page, f.label): f for f in now.fields}
    diffs = [f'field no longer on the form: "{lbl}"' for (_, lbl) in sorted(before.keys() - after.keys())]
    diffs += [f'new field on the form: "{lbl}"' for (_, lbl) in sorted(after.keys() - before.keys())]
    for key in sorted(before.keys() & after.keys()):
        a, b = before[key], after[key]
        if norm_action(a["action"]) != norm_action(b.action):
            diffs.append(f'"{key[1]}": was {a["action"]}, now {b.action}')
        elif a["action"] in _COMPARABLE and (a.get("value") or "") != (b.value or "") \
                and norm_action(a["action"]) != Act.CONSENT_ON_APPROVAL:
            diffs.append(f'"{key[1]}": approved "{a.get("value")}", now "{b.value}"')
    if now.needs_input:
        diffs.append("required questions without an answer: " + ", ".join(f.label for f in now.needs_input))
    if now.submit_label != approved.submit_label:
        diffs.append(f'submit button was "{approved.submit_label}", now "{now.submit_label}"')
    return diffs


def click_submit(page, button: dict, approved_label: str) -> None:
    """The ONLY function that clicks a submit button, and only the one you approved."""
    if button["label"] != approved_label or not SUBMIT_RE.search(button["label"]):
        raise SubmitGuardError(f'refusing to click "{button["label"]}" (approved: "{approved_label}")')
    page.locator(f'[data-djh-btn="{button["id"]}"]').click()


_CODE_TEXT_RE = re.compile(r"(security|verification) code", re.I)
_CODE_PROMPT_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                      return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const usable = i => vis(i) && !i.disabled && !i.readOnly && ['text', 'tel', 'number', ''].includes(i.type);
  document.querySelectorAll('[data-djh-code]').forEach(e => e.removeAttribute('data-djh-code'));
  // 1. inputs that say what they are
  let inputs = [...document.querySelectorAll('input')].filter(i => usable(i) &&
      /(security|verification)[-_ ]?code|one[-_ ]?time|otp/i.test(
        [i.getAttribute('aria-label'), i.name, i.id, i.getAttribute('autocomplete')].join(' ')));
  // 2. otherwise: the inputs right next to a "Security code" label
  if (!inputs.length) {
    const labels = [...document.querySelectorAll('label, legend, p, span, div, h2, h3, h4')]
      .filter(e => vis(e) && /^\s*(security|verification) code\s*\*?\s*$/i.test(e.innerText || ''));
    for (const l of labels) {
      let c = l;
      for (let k = 0; k < 4 && c && !inputs.length; k++) {
        c = c.parentElement;
        inputs = c ? [...c.querySelectorAll('input')].filter(usable) : [];
      }
      if (inputs.length) break;
    }
  }
  inputs.forEach((el, i) => el.setAttribute('data-djh-code', String(i)));
  return {prompt: inputs.length > 0 && inputs.length <= 12, inputs: inputs.length};
}
"""


def _enter_code(page, code: str, boxes: int) -> bool:
    """Type the code into one field or one-character boxes; True only if it reads back exactly."""
    read = "() => [...document.querySelectorAll('[data-djh-code]')].map(i => i.value).join('')"
    if boxes == 1:
        page.locator('[data-djh-code="0"]').fill(code)
    elif boxes == len(code):
        page.locator('[data-djh-code="0"]').click()
        page.keyboard.type(code, delay=60)  # one-character boxes usually move to the next box by themselves
        if page.evaluate(read) != code:
            for i, ch in enumerate(code):
                page.locator(f'[data-djh-code="{i}"]').fill(ch)
    else:
        return False
    return page.evaluate(read) == code


_EVIDENCE_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                      return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const errors = [];
  for (const el of document.querySelectorAll('[aria-invalid=true], .error, .errors, .field-error, .invalid-feedback, [role=alert]')) {
    if (!vis(el)) continue;
    const t = (el.innerText || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (t && t.length < 300 && !/thank/i.test(t)) errors.push(t);
  }
  return {errors: [...new Set(errors)], text: (document.body ? document.body.innerText : '').replace(/\s+/g, ' ').slice(0, 20000)};
}
"""
_CONFIRM_RE = re.compile(
    r"thank(s| you) for (applying|your application|your interest)|application (has been |was )?(received|submitted)|"
    r"we('ve| have) received your application|your application (is|has been) (complete|submitted|received)|"
    r"application submitted|successfully (applied|submitted)", re.I)
_CONFIRM_URL_RE = re.compile(r"(confirmation|thank[-_]?you|submitted|application[-_]?complete|success)", re.I)
_NUMBER_RE = re.compile(r"\b(confirmation|reference|application)\s*(?:number|no\.?|id|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{3,})",
                        re.I)


def click_navigation(page, button: dict) -> None:
    """The only way this module clicks a button. Refuses anything submit-like."""
    if SUBMIT_RE.search(button["label"]) or not NEXT_RE.search(button["label"]):
        raise SubmitGuardError(f'refusing to click "{button["label"]}" while preparing')
    page.locator(f'[data-djh-btn="{button["id"]}"]').click()


def _read_back(page, plan: FieldPlan) -> str:
    loc = page.locator(plan.field.selector)
    try:
        if plan.field.type == "select":
            return loc.evaluate("el => el.selectedIndex >= 0 ? el.options[el.selectedIndex].text.trim() : ''")
        if plan.field.type == "radio":
            return plan.value if plan.option and page.locator(f'[data-djh="{plan.option.idx}"]').is_checked() else ""
        if plan.field.type == "checkbox":
            return "checked" if loc.is_checked() else ""
        if plan.field.type == "file":
            return loc.evaluate("el => el.files && el.files.length ? el.files[0].name : ''")
        return loc.input_value() if plan.field.type != "combobox" or loc.evaluate("el => 'value' in el") else loc.inner_text()
    except Exception:  # noqa: BLE001 - read-back is best effort; reported as empty
        return ""


def _execute(page, plan: FieldPlan, timeout_ms: int) -> None:
    loc = page.locator(plan.field.selector)
    if plan.action == Act.FILL:
        loc.fill(plan.value, timeout=timeout_ms)
    elif plan.action == Act.UPLOAD:
        loc.set_input_files(plan.value, timeout=timeout_ms)
    elif plan.action == Act.CHECK:
        loc.check(timeout=timeout_ms)
    elif plan.action == Act.SELECT and plan.field.type == "select":
        loc.select_option(index=int(plan.option.idx), timeout=timeout_ms)
    elif plan.action == Act.SELECT and plan.field.type == "radio":
        page.locator(f'[data-djh="{plan.option.idx}"]').check(timeout=timeout_ms)
    elif plan.action == Act.SELECT and plan.field.type == "combobox":
        _choose_combobox(page, plan, timeout_ms)


def _choose_combobox(page, plan: FieldPlan, timeout_ms: int) -> None:
    """Type into an autocomplete and click the ONE option matching the answer."""
    loc = page.locator(plan.field.selector)
    loc.click(timeout=timeout_ms)
    if loc.evaluate("el => el.tagName === 'INPUT'"):
        loc.fill(plan.value.split(",")[0], timeout=timeout_ms)
    options = page.get_by_role("option")
    try:
        options.first.wait_for(state="visible", timeout=min(timeout_ms, 5000))
    except Exception:  # noqa: BLE001 - typing filtered everything out: look at the full list instead
        if loc.evaluate("el => el.tagName === 'INPUT'"):
            loc.fill("", timeout=timeout_ms)
        page.keyboard.press("ArrowDown")
        try:
            options.first.wait_for(state="visible", timeout=min(timeout_ms, 5000))
        except Exception:  # noqa: BLE001
            page.keyboard.press("Escape")
            raise ValueError("the list showed no options")
    from app.services.applications.detect import Option

    labels = [t.strip() for t in options.all_inner_texts()]
    choices = [Option(lbl, str(i)) for i, lbl in enumerate(labels)]
    choice = match_option(choices, plan.value)
    if choice is None and plan.hint:  # e.g. two "Gurugram"s: your full profile location decides, exactly
        choice = match_option(choices, plan.hint)
    if choice is None:
        page.keyboard.press("Escape")
        raise ValueError(f'no option matches "{plan.value}"; the options are: {", ".join(labels[:15])}')
    options.nth(int(choice.idx)).click(timeout=timeout_ms)
    plan.value = choice.label


class ApplicationBrowser:
    def __init__(self, headless: bool = True, timeout_seconds: float = 30, max_pages: int = 6,
                 screenshot_dir: Path | None = None, submit_wait_seconds: float = 60) -> None:
        self.headless = headless
        self.submit_wait_ms = int(submit_wait_seconds * 1000)
        self.timeout_ms = int(timeout_seconds * 1000)
        self.max_pages = max_pages
        self.screenshot_dir = screenshot_dir

    def _session(self, work) -> None:
        """Run ``work(page)`` in a fresh, isolated browser; always closes it."""
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=self.headless)
            try:
                context = browser.new_context(locale="en-IN", timezone_id="Asia/Kolkata", accept_downloads=False,
                                              viewport={"width": 1280, "height": 900})
                page = context.new_page()
                page.set_default_timeout(self.timeout_ms)
                page.on("dialog", lambda d: d.dismiss())
                work(page)
            finally:
                browser.close()

    def prepare(self, url: str, book: AnswerBook, tag: str = "form") -> PrepareResult:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        result = PrepareResult(outcome=Outcome.FAILED, url=url)
        try:
            self._session(lambda page: self._run(page, url, book, tag, result))
        except SubmitGuardError as exc:
            result.outcome, result.error = Outcome.FAILED, str(exc)
        except PlaywrightTimeout as exc:
            result.outcome, result.error = Outcome.FAILED, f"timed out: {str(exc).splitlines()[0][:200]}"
        except PlaywrightError as exc:
            result.outcome, result.error = Outcome.FAILED, f"browser error: {str(exc).splitlines()[0][:200]}"
        return result

    def submit(self, url: str, book: AnswerBook, approved: ApprovedForm, tag: str = "form",
               dry_run: bool = False, code_provider=None) -> SubmitResult:
        """Re-fill, verify against the approved snapshot, tick approved declarations, click the
        approved submit button ONCE, and look for evidence. ``dry_run`` stops before the click.

        ``code_provider(sent_after) -> str | None``: if, AFTER the click, the site asks for a
        security code it emailed you (Greenhouse: "enter the 8-character code"), the page is kept
        open, the code is read from your inbox, typed into the code boxes, and the same approved
        button is clicked once more. Used only with your permission (applications.
        fill_email_security_codes); visual CAPTCHAs and logins still stop everything."""
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        prepared = PrepareResult(outcome=Outcome.FAILED, url=url)
        out = SubmitResult(outcome=SubmitOutcome.FAILED, prepared=prepared)

        def work(page):
            self._run(page, url, book, tag, prepared, approved_consent=set(approved.consent_items))
            out.final_url = prepared.final_url
            if prepared.outcome == Outcome.BLOCKED:
                out.outcome, out.detail = SubmitOutcome.BLOCKED, prepared.blocker.detail
                return
            if prepared.outcome == Outcome.FAILED:
                out.outcome, out.detail = SubmitOutcome.FAILED, prepared.error or "could not re-fill the form"
                return
            out.differences = compare_with_approved(approved, prepared)
            if out.differences:
                out.outcome, out.detail = SubmitOutcome.CHANGED, "; ".join(out.differences[:8])
                return
            unapproved = [f.label for f in prepared.fields if f.action == Act.CONSENT_ON_APPROVAL]
            if unapproved:
                out.outcome = SubmitOutcome.CHANGED
                out.detail = "declarations you haven't approved: " + "; ".join(unapproved)
                return
            button = next((b for b in find_buttons(page) if b["label"] == approved.submit_label), None)
            if button is None:
                out.outcome, out.detail = SubmitOutcome.CHANGED, f'the approved button "{approved.submit_label}" is gone'
                return
            invalid = page.locator(f'[data-djh-btn="{button["id"]}"]').evaluate(
                "b => b.form && !b.form.checkValidity() ? [...b.form.querySelectorAll(':invalid')]"
                ".map(e => e.getAttribute('aria-label') || e.name || e.id || e.type).slice(0, 8) : []")
            if invalid:
                # The browser itself would refuse to submit: don't click into a silent failure.
                out.outcome = SubmitOutcome.FAILED
                out.detail = "the form isn't complete according to the website: " + ", ".join(invalid)
                return
            if dry_run:
                out.outcome, out.detail = SubmitOutcome.DRY_RUN_OK, f'ready to click "{button["label"]}"'
                return
            start_url = page.url
            before_text = page.evaluate(_EVIDENCE_JS)["text"]  # evidence must be NEW after the click
            clicked_at = datetime.now(timezone.utc)
            click_submit(page, button, approved.submit_label)
            out.clicked = True
            out.waited_seconds = self._wait_for_response(page, button, approved.submit_label, start_url, before_text)
            out.final_url = page.url
            self._shot(page, f"{tag}-after-submit", 1, prepared)
            if not _CODE_TEXT_RE.search(before_text) and page.evaluate(_CODE_PROMPT_JS)["prompt"]:
                self._security_code_step(page, approved, start_url, clicked_at, code_provider, tag, prepared, out)
                return
            self._judge(page, start_url, before_text, out)

        try:
            self._session(work)
        except SubmitGuardError as exc:
            out.outcome, out.detail = (SubmitOutcome.UNVERIFIED if out.clicked else SubmitOutcome.FAILED), str(exc)
        except (PlaywrightTimeout, PlaywrightError) as exc:
            # After the click we can't know whether the employer received it: never treat as "not sent".
            out.outcome = SubmitOutcome.UNVERIFIED if out.clicked else SubmitOutcome.FAILED
            out.detail = f"browser error: {str(exc).splitlines()[0][:200]}"
        out.screenshots = list(prepared.screenshots)
        return out

    def _wait_for_response(self, page, button: dict, label: str, start_url: str, before_text: str) -> float:
        """After the click, wait until the website has finished responding, up to submit_wait_seconds.

        Done when: the page navigated, a NEW confirmation or an error appeared, a blocker appeared,
        or the submit button is back to normal (its label, enabled, not busy) for 3 checks in a row.
        A spinner / disabled / missing-label button means "still sending": keep waiting. (Real case:
        Zscaler's button was still spinning when the first version judged the page.)
        """
        import time

        start, idle = time.monotonic(), 0
        selector = f'[data-djh-btn="{button["id"]}"]'
        before_hits = {m.group(0).lower() for m in _CONFIRM_RE.finditer(before_text)}
        code_before = bool(_CODE_TEXT_RE.search(before_text))
        page.wait_for_timeout(1000)
        while (time.monotonic() - start) * 1000 < self.submit_wait_ms:
            try:
                if page.url != start_url:
                    try:
                        page.wait_for_load_state("load", timeout=min(self.timeout_ms, 15000))
                    except Exception:  # noqa: BLE001
                        pass
                    self._settle(page)
                    break
                evidence = page.evaluate(_EVIDENCE_JS)
                if evidence["errors"] or find_blocker(page) or any(
                        m.group(0).lower() not in before_hits for m in _CONFIRM_RE.finditer(evidence["text"])):
                    break
                if (not code_before and _CODE_TEXT_RE.search(evidence["text"])
                        and page.evaluate(_CODE_PROMPT_JS)["prompt"]):
                    break  # the site now waits for the emailed security code
                state = page.evaluate(_BUTTON_STATE_JS, selector)
            except Exception:  # noqa: BLE001 - navigation in progress destroys the context: try again
                page.wait_for_timeout(500)
                continue
            idle = idle + 1 if state["exists"] and not state["busy"] and state["label"] == label else 0
            if idle >= 3:
                break
            page.wait_for_timeout(1000)
        return round(time.monotonic() - start, 1)

    def _security_code_step(self, page, approved: ApprovedForm, start_url: str, clicked_at, code_provider,
                            tag: str, prepared: PrepareResult, out: SubmitResult) -> None:
        """The site emailed you a code and won't accept the application without it."""
        out.security_code = "requested"
        if code_provider is None:
            out.outcome = SubmitOutcome.BLOCKED
            out.detail = ("not submitted: the site asks for the security code it emailed you "
                          "(entering it automatically is switched off)")
            return
        code = code_provider(clicked_at)
        if not code:
            out.outcome = SubmitOutcome.BLOCKED
            out.detail = ("not submitted: the site asks for the security code it emailed you, and no matching "
                          "code email arrived in time")
            return
        boxes = page.evaluate(_CODE_PROMPT_JS)["inputs"]
        if not _enter_code(page, code, boxes):
            out.outcome = SubmitOutcome.BLOCKED
            out.detail = "not submitted: couldn't fill the security code boxes on the page"
            return
        self._shot(page, f"{tag}-security-code", 1, prepared)
        button = None
        for _ in range(20):  # the button is enabled once the code is complete
            button = next((b for b in find_buttons(page)
                           if b["label"] == approved.submit_label and not b.get("disabled")), None)
            if button:
                break
            page.wait_for_timeout(500)
        if button is None:
            out.outcome = SubmitOutcome.BLOCKED
            out.detail = f'not submitted: "{approved.submit_label}" stayed disabled after entering the code'
            return
        before_second = page.evaluate(_EVIDENCE_JS)["text"]
        click_submit(page, button, approved.submit_label)
        out.security_code = "entered"
        out.waited_seconds += self._wait_for_response(page, button, approved.submit_label, start_url, before_second)
        out.final_url = page.url
        self._shot(page, f"{tag}-after-code", 1, prepared)
        self._judge(page, start_url, before_second, out)
        if out.outcome == SubmitOutcome.REJECTED:
            out.detail = "after entering the security code: " + out.detail

    def _judge(self, page, start_url: str, before_text: str, out: SubmitResult) -> None:
        """Decide from what the page shows, most conclusive evidence first. Confirmation text
        only counts if it was NOT already on the page before the click (many postings say
        "Thank you for your interest" before anyone applies)."""
        blocker = find_blocker(page)
        if blocker:
            out.outcome, out.detail = SubmitOutcome.BLOCKED, f"after clicking submit: {blocker.detail}"
            return
        evidence = page.evaluate(_EVIDENCE_JS)
        if evidence["errors"]:
            out.outcome = SubmitOutcome.REJECTED
            out.detail = "the form showed errors: " + "; ".join(evidence["errors"][:5])
            return
        text = evidence["text"]
        before_hits = {m.group(0).lower() for m in _CONFIRM_RE.finditer(before_text)}
        hit = next((m for m in _CONFIRM_RE.finditer(text) if m.group(0).lower() not in before_hits), None)
        url_hit = _CONFIRM_URL_RE.search(page.url) and not _CONFIRM_URL_RE.search(start_url) and page.url != start_url
        if hit or url_hit:
            out.outcome = SubmitOutcome.CONFIRMED
            out.confirmation = (text[max(0, hit.start() - 80): hit.end() + 160].strip() if hit
                                else f"confirmation page: {page.url}")[:500]
            number = _NUMBER_RE.search(text)
            out.confirmation_number = number.group(2) if number else None
            return
        out.outcome = SubmitOutcome.UNVERIFIED
        out.detail = "no confirmation message or confirmation page was found"

    # ------------------------------------------------------------------ internals
    def _settle(self, page) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=min(self.timeout_ms, 8000))
        except Exception:  # noqa: BLE001 - some pages never go fully idle
            pass

    def _shot(self, page, tag: str, number: int, result: PrepareResult) -> None:
        if self.screenshot_dir is None:
            return
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        path = self.screenshot_dir / f"{tag}-page{number}.png"
        page.screenshot(path=str(path), full_page=True)
        result.screenshots.append(str(path))

    def _tick_approved(self, page, plans: list[FieldPlan], approved: set[str]) -> None:
        """Submission only: tick declarations whose exact label you approved."""
        for plan in plans:
            if plan.action == Act.CONSENT_ON_APPROVAL and plan.label in approved:
                page.locator(plan.field.selector).check(timeout=self.timeout_ms)
                if not page.locator(plan.field.selector).is_checked():
                    raise SubmitGuardError(f'could not tick approved declaration "{plan.label}"')
                plan.action, plan.value = Act.CONSENT_TICKED, "checked"

    def _run(self, page, url: str, book: AnswerBook, tag: str, result: PrepareResult,
             approved_consent: set[str] | None = None) -> None:
        page.goto(url, wait_until="domcontentloaded")
        self._settle(page)
        if self._blocked(page, tag, result):
            return
        fields = detect_fields(page)
        if not fields:
            fields = self._open_application(page, tag, result)
            if fields is None:
                return

        for number in range(1, self.max_pages + 1):
            result.pages = number
            if number > 1:
                if self._blocked(page, tag, result):
                    return
                fields = detect_fields(page)
            result.invisible_captcha = result.invisible_captcha or has_invisible_captcha(page)
            plans = plan_fields(fields, book)
            for plan in plans:
                if plan.action in (Act.FILL, Act.UPLOAD, Act.CHECK, Act.SELECT):
                    try:
                        _execute(page, plan, self.timeout_ms)
                    except Exception as exc:  # noqa: BLE001 - one field failing must not hide the rest
                        plan.action = Act.NEEDS_INPUT if plan.field.required else Act.LEAVE_BLANK
                        plan.reason = f"could not fill automatically: {str(exc).splitlines()[0][:300]}"
            if approved_consent is not None:
                self._tick_approved(page, plans, approved_consent)
            for plan in plans:
                shown = _read_back(page, plan) if plan.action not in (Act.LEAVE_BLANK, Act.NEEDS_INPUT,
                                                                       Act.CONSENT_ON_APPROVAL) else ""
                result.fields.append(FilledField(number, plan.label, plan.action, plan.value, shown, plan.source,
                                                 plan.field.required, plan.reason))
            self._shot(page, tag, number, result)
            result.final_url = page.url

            buttons = find_buttons(page)
            next_btn = next((b for b in buttons if NEXT_RE.search(b["label"]) and not SUBMIT_RE.search(b["label"])), None)
            # Prefer a button that literally says "submit": a top-of-page "Apply" is usually a
            # scroll-to-form link, while the real one reads "Submit application".
            submit_btns = [b for b in buttons if SUBMIT_RE.search(b["label"])]
            submit_btn = next((b for b in submit_btns if re.search(r"\bsubmit\b", b["label"], re.I)),
                              submit_btns[-1] if submit_btns else None)
            missing_here = [p for p in plans if p.action == Act.NEEDS_INPUT]
            if next_btn and not missing_here:
                click_navigation(page, next_btn)
                self._settle(page)
                continue
            result.submit_label = submit_btn["label"] if submit_btn else None
            break

        if result.needs_input:
            result.outcome = Outcome.NEEDS_INPUT
        elif result.submit_label:
            result.outcome = Outcome.READY
        else:
            result.outcome, result.error = Outcome.FAILED, "reached a page with neither a Next nor a Submit button"

    def _blocked(self, page, tag: str, result: PrepareResult) -> bool:
        blocker = find_blocker(page)
        if blocker:
            result.outcome, result.blocker, result.final_url = Outcome.BLOCKED, blocker, page.url
            self._shot(page, tag, result.pages or 1, result)
        return blocker is not None

    def _open_application(self, page, tag: str, result: PrepareResult) -> list[FieldInfo] | None:
        """Posting pages often link to a separate application form ("Apply for this job").
        Only a LINK with an href is followed: navigating to a form submits nothing.
        "Apply" BUTTONS are never clicked: on one-click-apply sites a button can
        submit a saved profile immediately."""
        link = page.locator("a[href]").filter(has_text=re.compile(r"^\s*apply( for this job| now| for this position)?\s*$", re.I))
        hrefs = [h for h in link.evaluate_all("els => els.map(e => e.href)") if h.startswith(("http://", "https://", "file://"))]
        if not hrefs:
            result.outcome, result.final_url = Outcome.NO_FORM, page.url
            self._shot(page, tag, 1, result)
            return None
        page.goto(hrefs[0], wait_until="domcontentloaded")
        self._settle(page)
        if self._blocked(page, tag, result):
            return None
        fields = detect_fields(page)
        if not fields:
            result.outcome, result.final_url = Outcome.NO_FORM, page.url
            self._shot(page, tag, 1, result)
            return None
        return fields
