"""Render emails (HTML + plain text) and build MIME messages.

Job data comes from websites and from the language model, so the HTML template
autoescapes everything and links pass through ``safe_url`` (http/https only).
Every email has a plain-text part too, for clients that block HTML.
"""
from __future__ import annotations

import re
from email.message import EmailMessage as MimeMessage
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from app.template_filters import make_localtime, safe_url

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates" / "email"


def make_environment(timezone: str) -> tuple[Environment, Environment]:
    """(html_env, text_env). StrictUndefined: a typo in a template fails loudly in tests."""
    def build(autoescape: bool) -> Environment:
        env = Environment(
            loader=FileSystemLoader(TEMPLATE_DIR),
            autoescape=select_autoescape(["html"]) if autoescape else False,
            undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True,
        )
        env.filters["localtime"] = make_localtime(timezone)
        env.filters["safe_url"] = safe_url
        return env

    return build(True), build(False)


def render(template: str, timezone: str, **context) -> tuple[str, str]:
    """Render ``<template>.html`` and ``<template>.txt`` with the same context."""
    html_env, text_env = make_environment(timezone)
    html = html_env.get_template(f"{template}.html").render(**context)
    text = text_env.get_template(f"{template}.txt").render(**context)
    return html, re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def build_message(to: str, subject: str, text: str, html: str | None = None,
                  in_reply_to: str | None = None, references: str | None = None,
                  attachments: list[Path] | None = None) -> MimeMessage:
    msg = MimeMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg["X-Daily-Job-Hunter"] = "1"  # lets the reply reader recognise (and skip) the app's own emails
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = f"{references} {in_reply_to}".strip() if references else in_reply_to
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for path in attachments or []:
        if path.suffix.lower() != ".png":
            raise ValueError(f"only PNG screenshots may be attached, got {path.name}")
        msg.add_attachment(path.read_bytes(), maintype="image", subtype="png", filename=path.name)
    return msg
