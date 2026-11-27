"""Turn the text of a reply into commands, deterministically.

Step 1, strip_quoted(): remove everything the user didn't write in this reply
(the quoted digest, "On ... wrote:" blocks, "> " lines, signatures). Critical:
the quoted digest contains example commands ("APPLY JOB-001") that must never run.

Step 2, parse(): each remaining line is
  * a STRICT command   "APPLY JOB-001, JOB-003" / "DETAILS JOB-002" / ...       -> executed
  * a clear SENTENCE   "Please apply for JOB-001 and JOB-003."                  -> executed
      (exactly one intent, explicit job IDs, no negation, not a question)
  * UNCLEAR            "Don't apply to JOB-001", "Should I apply for JOB-002?",
                       "apply to the Celonis one", mixed intents                -> never executed;
                       the user is asked to confirm with an exact command
  * ignored            greetings, thanks, empty lines
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class Action:
    APPLY = "APPLY"
    DETAILS = "DETAILS"
    SHOW_REQUIREMENTS = "SHOW_REQUIREMENTS"
    UPDATE_PROFILE = "UPDATE_PROFILE"
    HELP = "HELP"
    APPROVE = "APPROVE"  # submit a prepared application: accepted ONLY as the exact command
    STATUS = "STATUS"    # where an application stands (read-only)


JOB_ACTIONS = {Action.APPLY, Action.DETAILS, Action.SHOW_REQUIREMENTS, Action.APPROVE, Action.STATUS}

# Accepts JOB-001, job-1, JOB 7, JOB001 (all mean the same job).
_JOB_REF = re.compile(r"\bJOB[-\s]?0*(\d{1,6})\b", re.IGNORECASE)
_LIST = r"JOB[-\s]?\d{1,6}(?:\s*(?:,|&|\band\b)\s*JOB[-\s]?\d{1,6})*"
_STRICT = [
    (Action.APPLY, re.compile(rf"^apply\s+({_LIST})$", re.I)),
    (Action.DETAILS, re.compile(rf"^details\s+({_LIST})$", re.I)),
    (Action.SHOW_REQUIREMENTS, re.compile(rf"^show\s+requirements\s+({_LIST})$", re.I)),
    (Action.APPROVE, re.compile(rf"^approve\s+({_LIST})$", re.I)),
    (Action.STATUS, re.compile(rf"^status\s+({_LIST})$", re.I)),
    (Action.UPDATE_PROFILE, re.compile(r"^update\s+profile$", re.I)),
    (Action.HELP, re.compile(r"^(help|commands)$", re.I)),
]
_INTENTS = [
    (Action.APPLY, re.compile(r"\bappl(y|ying|ication)\b", re.I)),
    (Action.STATUS, re.compile(r"\bstatus\b|\bprogress\b", re.I)),
    (Action.SHOW_REQUIREMENTS, re.compile(r"\brequirements?\b", re.I)),
    (Action.DETAILS, re.compile(r"\b(details?|more info(rmation)?|tell me more)\b", re.I)),
    (Action.UPDATE_PROFILE, re.compile(r"\bupdate\b.*\bprofile\b|\bprofile\b.*\bupdate\b", re.I)),
]
_APPROVAL_WORD = re.compile(r"\b(approve[ds]?|approval|go ahead and submit|submit)\b", re.I)
_NEGATION = re.compile(
    r"\b(don'?t|do not|doesn'?t|not|never|no|cancel|stop|skip|instead|except|withdraw|hold off|wait)\b", re.I
)
_QUESTION = re.compile(r"\?\s*$|^(should|shall|would|could|can|do|does|is|are|what|which|why|how)\b", re.I)
_IGNORABLE = re.compile(
    r"^(hi|hello|hey|thanks?|thank you|cheers|regards|best|ok(ay)?|great|cool|sent from my \w+.*)\W*$", re.I
)

# Quote markers. Gmail may wrap "On <date> <name> <email> wrote:" across two lines.
_QUOTE_HEADER = re.compile(r"^On\b.{0,300}?\bwrote:\s*$", re.I | re.M | re.S)
_OTHER_QUOTE_STARTS = [
    re.compile(r"^-{2,}\s*(Original|Forwarded) Message\s*-{2,}", re.I | re.M),
    re.compile(r"^_{10,}\s*$", re.M),
    re.compile(r"^From:\s.*\n(Sent|Date):\s", re.I | re.M),
    re.compile(r"^-- ?$", re.M),                                     # signature delimiter
    re.compile(r"^(DAILY JOB HUNTER - |REPLY TO THIS EMAIL TO INSTRUCT THE AGENT)", re.M),  # our own text
]


def strip_quoted(text: str) -> str:
    """Keep only what the user wrote in this reply."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    cut = len(text)
    m = _QUOTE_HEADER.search(text)
    if m:
        cut = min(cut, m.start())
    for pattern in _OTHER_QUOTE_STARTS:
        m = pattern.search(text)
        if m:
            cut = min(cut, m.start())
    lines = [line for line in text[:cut].split("\n") if not line.lstrip().startswith(">")]
    return "\n".join(lines).strip()


@dataclass(frozen=True)
class Command:
    action: str
    job_numbers: tuple[int, ...]  # JOB-007 -> 7
    source: str                   # "strict" | "sentence"
    raw: str


@dataclass(frozen=True)
class Unclear:
    raw: str
    reason: str
    job_numbers: tuple[int, ...] = ()
    likely_action: str | None = None


@dataclass
class ParseResult:
    commands: list[Command] = field(default_factory=list)
    unclear: list[Unclear] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.commands and not self.unclear


def job_numbers(text: str) -> tuple[int, ...]:
    seen: list[int] = []
    for m in _JOB_REF.finditer(text):
        n = int(m.group(1))
        if n not in seen:
            seen.append(n)
    return tuple(seen)


def _split_sentences(line: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?;])\s+", line) if s.strip()]


def _parse_unit(text: str) -> Command | Unclear | None:
    bare = text.strip().rstrip(".!").strip()
    for action, pattern in _STRICT:
        m = pattern.match(bare)
        if m:
            nums = job_numbers(m.group(1)) if action in JOB_ACTIONS else ()
            return Command(action, nums, "strict", text)

    if _IGNORABLE.match(bare) or not bare:
        return None
    nums = job_numbers(text)
    if _APPROVAL_WORD.search(text):
        # Submitting is irreversible: approval is never inferred from a sentence.
        likely = Action.APPROVE if nums and not _NEGATION.search(text) else None
        return Unclear(text, "is not the exact approval command", nums, likely)
    intents = [a for a, p in _INTENTS if p.search(text)]
    likely = intents[0] if len(intents) == 1 else None

    if not intents and not nums:
        return None  # chit-chat with nothing actionable
    if len(intents) > 1:
        return Unclear(text, "asks for more than one kind of action", nums, None)
    if not intents:
        return Unclear(text, "mentions a job but no action", nums, None)
    if _NEGATION.search(text):
        # No likely action: "Don't apply to JOB-001" must never be suggested back as "APPLY JOB-001".
        return Unclear(text, "contains a negation or change of mind", nums, None)
    if _QUESTION.search(text):
        return Unclear(text, "is a question, not an instruction", nums, likely)
    action = intents[0]
    if action in JOB_ACTIONS and not nums:
        return Unclear(text, "doesn't name a job ID like JOB-001", nums, likely)
    if action == Action.UPDATE_PROFILE:
        return Command(action, (), "sentence", text)
    return Command(action, nums, "sentence", text)


def parse(text: str) -> ParseResult:
    result = ParseResult()
    for line in text.split("\n"):
        line = line.strip().lstrip("-*•").strip()
        if not line:
            continue
        units = [line] if any(p.match(line.rstrip(".!")) for _, p in _STRICT) else _split_sentences(line)
        for unit in units:
            parsed = _parse_unit(unit)
            if isinstance(parsed, Command):
                result.commands.append(parsed)
            elif isinstance(parsed, Unclear):
                result.unclear.append(parsed)
    return result
