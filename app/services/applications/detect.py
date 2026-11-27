"""Find the form fields on the current page (runs JavaScript in the browser).

Each control is tagged with a data-djh attribute so later actions target
exactly the element that was inspected. Labels are resolved the way assistive
technology does: aria-label, aria-labelledby, <label for>, wrapping <label>,
fieldset legend (radio groups), then placeholder, then nearby text.

Invisible text inputs are skipped: they're often honeypots meant to catch bots,
and a human applicant would never fill them. File inputs are kept even when
hidden, because sites hide them behind a styled "Attach" button.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_DETECT_JS = r"""
() => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const text = n => n ? clean(n.innerText || n.textContent) : '';
  const shown = el => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
  };
  // A text control a person can actually see and type into: transparent or <= 2px inputs are
  // validation proxies (e.g. react-select's "requiredInput") or bot honeypots: never filled.
  const usable = el => {
    if (!shown(el)) return false;
    if (['checkbox', 'radio'].includes(el.type)) return true;   // custom-styled boxes are often transparent
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return parseFloat(s.opacity) > 0.05 && r.width > 2 && r.height > 2;
  };
  // File inputs are often styled invisible behind an "Attach" button, so judge them by their
  // container instead; but a file input inside a hidden step/section is NOT on screen.
  const visible = el => el.type === 'file' ? (el.parentElement ? shown(el.parentElement) : false) : usable(el);
  const GENERIC = /^(attach|upload|browse|choose file|select file|drop files?( here)?|i agree|agree|yes|accept|i accept)$/i;
  const groupLabel = el => {
    if (!el.name) return '';
    const byId = document.getElementById(el.name + '-label');
    if (byId) return text(byId);
    const l = document.querySelector(`label[for="${CSS.escape(el.name)}"]`);
    return l ? text(l) : '';
  };
  const ownLabel = el => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const by = el.getAttribute('aria-labelledby');
    if (by) return clean(by.split(/\s+/).map(id => text(document.getElementById(id))).join(' '));
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) return text(l);
    }
    const wrap = el.closest('label');
    if (wrap) return text(wrap);
    return '';
  };
  const contextLabel = el => {
    const fs = el.closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg) return text(lg); }
    const group = el.closest('[role=radiogroup],[role=group]');
    if (group) {
      const gl = group.getAttribute('aria-label') ||
        (group.getAttribute('aria-labelledby') && text(document.getElementById(group.getAttribute('aria-labelledby'))));
      if (gl) return clean(gl);
    }
    const box = el.closest('div,li,p,td');
    return box ? text(box).slice(0, 200) : '';
  };
  const required = (el, label) => !!(el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label));

  const controls = [...document.querySelectorAll(
    'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),' +
    'select, textarea, [role=combobox]:not(input):not(select)')];
  // Multi-step forms keep earlier steps in the DOM (hidden): drop old tags so every
  // data-djh value identifies exactly one element on this scan.
  document.querySelectorAll('[data-djh]').forEach(e => e.removeAttribute('data-djh'));
  const out = [], radioGroups = {};
  let n = 0;
  for (const el of controls) {
    if (el.disabled || !visible(el)) continue;
    const idx = String(n++);
    el.setAttribute('data-djh', idx);
    const type = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea'
      : (el.getAttribute('role') === 'combobox' ? 'combobox' : (el.type || 'text').toLowerCase());
    if (type === 'radio') {
      const key = el.name || idx;
      const optLabel = ownLabel(el) || clean(el.value);
      if (!radioGroups[key]) {
        radioGroups[key] = {idx, type: 'radio', name: el.name, id: el.id, label: contextLabel(el),
                            required: false, options: [], tag: 'input', value: ''};
        out.push(radioGroups[key]);
      }
      const g = radioGroups[key];
      g.options.push({label: optLabel, idx});
      g.required = g.required || required(el, g.label);
      if (el.checked) g.value = optLabel;
      continue;
    }
    let label = ownLabel(el);
    if (type === 'file' && (!label || GENERIC.test(label))) {
      // "Attach" says nothing: use the input's id/name ("resume", "cover_letter") or its section text.
      label = clean((el.id || el.name || '').replace(/[_\-\[\]]+/g, ' ')) || contextLabel(el);
    } else if (type === 'checkbox' && (!label || GENERIC.test(label) || label.length < 25)) {
      // "I Agree" alone hides WHAT is agreed to: prefix the question's own label.
      const g = (groupLabel(el) || contextLabel(el)).replace(/\s*\*\s*$/, '');
      if (g && g !== label) label = label ? `${g}: ${label}` : g;
    }
    if (!label && type !== 'checkbox') label = clean(el.placeholder) || contextLabel(el);
    const d = {idx, type, tag: el.tagName.toLowerCase(), name: el.name || '', id: el.id || '',
               label, required: required(el, label), options: [], value: ''};
    if (type === 'select') {
      d.options = [...el.options].map((o, i) => ({label: clean(o.text), value: o.value, idx: String(i)}));
      d.value = el.selectedIndex >= 0 ? clean(el.options[el.selectedIndex].text) : '';
    } else if (type === 'checkbox') {
      d.value = el.checked ? 'checked' : '';
    } else if (type === 'file') {
      d.value = el.files && el.files.length ? el.files[0].name : '';
    } else {
      d.value = el.value || '';
    }
    out.push(d);
  }
  return out;
}
"""


@dataclass
class Option:
    label: str
    idx: str          # radio: data-djh of the radio; select: option index
    value: str = ""


@dataclass
class FieldInfo:
    idx: str
    type: str         # text | email | tel | url | number | textarea | select | radio | checkbox | file | combobox
    label: str
    required: bool
    options: list[Option] = field(default_factory=list)
    name: str = ""
    value: str = ""   # current value as the page shows it

    @property
    def selector(self) -> str:
        return f'[data-djh="{self.idx}"]'

    @property
    def clean_label(self) -> str:
        return re.sub(r"\s*\*\s*$", "", self.label).strip()


def detect_fields(page) -> list[FieldInfo]:
    raw = page.evaluate(_DETECT_JS)
    return [FieldInfo(idx=d["idx"], type=d["type"], label=d["label"] or "", required=bool(d["required"]),
                      options=[Option(o["label"], o["idx"], o.get("value", "")) for o in d.get("options", [])],
                      name=d.get("name", ""), value=d.get("value", "")) for d in raw]
