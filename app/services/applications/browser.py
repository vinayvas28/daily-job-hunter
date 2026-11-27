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
    except Exception:  # noqa: BLE001
        page.keyboard.press("Escape")
        raise ValueError("no options appeared")
    from app.services.applications.detect import Option

    labels = [t.strip() for t in options.all_inner_texts()]
    choice = match_option([Option(lbl, str(i)) for i, lbl in enumerate(labels)], plan.value)
    if choice is None:
        page.keyboard.press("Escape")
        raise ValueError(f"no single option matches \"{plan.value}\" (saw: {', '.join(labels[:5])})")
    options.nth(int(choice.idx)).click(timeout=timeout_ms)
    plan.value = choice.label


class ApplicationBrowser:
    def __init__(self, headless: bool = True, timeout_seconds: float = 30, max_pages: int = 6,
                 screenshot_dir: Path | None = None) -> None:
        self.headless = headless
        self.timeout_ms = int(timeout_seconds * 1000)
        self.max_pages = max_pages
        self.screenshot_dir = screenshot_dir

    def prepare(self, url: str, book: AnswerBook, tag: str = "form") -> PrepareResult:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright

        result = PrepareResult(outcome=Outcome.FAILED, url=url)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=self.headless)
            try:
                context = browser.new_context(locale="en-IN", timezone_id="Asia/Kolkata", accept_downloads=False,
                                              viewport={"width": 1280, "height": 900})
                page = context.new_page()
                page.set_default_timeout(self.timeout_ms)
                page.on("dialog", lambda d: d.dismiss())
                self._run(page, url, book, tag, result)
            except SubmitGuardError as exc:
                result.outcome, result.error = Outcome.FAILED, str(exc)
            except PlaywrightTimeout as exc:
                result.outcome, result.error = Outcome.FAILED, f"timed out: {str(exc).splitlines()[0][:200]}"
            except PlaywrightError as exc:
                result.outcome, result.error = Outcome.FAILED, f"browser error: {str(exc).splitlines()[0][:200]}"
            finally:
                browser.close()
        return result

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

    def _run(self, page, url: str, book: AnswerBook, tag: str, result: PrepareResult) -> None:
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
                        plan.reason = f"could not fill automatically: {str(exc).splitlines()[0][:120]}"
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
