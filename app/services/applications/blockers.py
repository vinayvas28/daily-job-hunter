"""Detect things the assistant must NOT get past: CAPTCHAs, logins, bot walls.

When any is found, preparation stops and you get the link to apply yourself.
There is no code anywhere to solve, skip or hide from these checks.
"""
from __future__ import annotations

from dataclasses import dataclass

_BLOCKER_JS = r"""
() => {
  const visible = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                          return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const provider = /recaptcha|hcaptcha|challenges\.cloudflare|turnstile|arkoselabs|funcaptcha/i;
  const frames = [...document.querySelectorAll('iframe')].filter(f => provider.test(f.src || ''));
  // A visible challenge (checkbox / puzzle). Invisible score-only reCAPTCHA (size=invisible, or the
  // off-screen badge) is not a challenge to solve; it is only noted.
  const challenge = frames.find(f => visible(f) && !/size=invisible/i.test(f.src) &&
                                     f.getBoundingClientRect().width >= 60 && f.getBoundingClientRect().height >= 60);
  const challengeEl = [...document.querySelectorAll('.h-captcha,.cf-turnstile,#cf-challenge-running')].find(visible);
  const password = [...document.querySelectorAll('input[type=password]')].some(visible);
  const body = (document.body ? document.body.innerText : '').slice(0, 5000);
  return {captcha: !!(challenge || challengeEl), captchaSrc: challenge ? challenge.src : '',
          invisibleCaptcha: frames.length > 0 && !challenge, password, title: document.title || '', body};
}
"""
_BOT_WALL_TEXT = ("verify you are human", "are you a robot", "checking your browser", "access denied",
                  "unusual traffic", "request blocked", "please enable javascript and cookies")


@dataclass(frozen=True)
class Blocker:
    kind: str     # captcha | login | bot_wall
    detail: str


def has_invisible_captcha(page) -> bool:
    """Score-only CAPTCHA present (noted in the review email; not a blocker)."""
    return bool(page.evaluate(_BLOCKER_JS)["invisibleCaptcha"])


def find_blocker(page) -> Blocker | None:
    info = page.evaluate(_BLOCKER_JS)
    if info["captcha"]:
        return Blocker("captcha", "The page shows a CAPTCHA" + (f" ({info['captchaSrc'][:80]})" if info["captchaSrc"] else ""))
    if info["password"]:
        return Blocker("login", "The page asks for a password (account login)")
    text = f"{info['title']}\n{info['body']}".lower()
    for phrase in _BOT_WALL_TEXT:
        if phrase in text:
            return Blocker("bot_wall", f'The site shows "{phrase}"')
    return None
