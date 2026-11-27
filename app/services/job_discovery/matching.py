"""Title matching against target roles, plus seniority screening.

Approach: normalise titles to a set of tokens, then a role matches when all
of its *core* tokens appear in the job title. Core tokens exclude level words
(junior, associate, I, II...), so "Associate Technical Consultant" matches
"Technical Consultant, Customer Success". Word order and punctuation don't
matter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Applied to the lower-cased title before tokenising (order matters).
_PHRASE_SYNONYMS = [
    (r"\bcyber\s*-?\s*security\b", "cybersecurity"),
    (r"\binfo\s*sec\b|\binfosec\b", "information security"),
    (r"&", " and "),
    (r"\be-?commerce\b", "ecommerce"),
]
_TOKEN_SYNONYMS = {
    "sr": "senior", "snr": "senior", "jr": "junior", "assoc": "associate",
    "eng": "engineer", "engg": "engineer", "engr": "engineer", "engineers": "engineer",
    "mgr": "manager", "tech": "technical", "solution": "solutions",
    "analysts": "analyst", "consultants": "consultant", "specialists": "specialist",
}
_STOPWORDS = {"and", "of", "the", "for", "a", "an", "to", "in", "at", "with"}
# Words that describe level, not role. Removed from role phrases before matching.
_LEVEL_WORDS = {"junior", "associate", "entry", "level", "graduate", "trainee", "intern", "i", "ii", "1", "2"}
# Standalone level markers in a *job* title, mapped to a numeric level.
_TITLE_LEVELS = {"i": 1, "1": 1, "ii": 2, "2": 2, "iii": 3, "3": 3, "iv": 4, "4": 4, "v": 5, "5": 5, "vi": 6, "6": 6}


def tokenize(title: str) -> list[str]:
    text = title.lower()
    for pattern, repl in _PHRASE_SYNONYMS:
        text = re.sub(pattern, repl, text)
    raw = re.findall(r"[a-z0-9+#.]+", text)
    tokens = []
    for tok in raw:
        tok = tok.strip(".")
        if not tok:
            continue
        tok = _TOKEN_SYNONYMS.get(tok, tok)
        if tok not in _STOPWORDS:
            tokens.append(tok)
    return tokens


def _core(phrase: str) -> frozenset[str]:
    return frozenset(t for t in tokenize(phrase) if t not in _LEVEL_WORDS)


def _contains_sequence(tokens: list[str], seq: list[str]) -> bool:
    n = len(seq)
    return any(tokens[i : i + n] == seq for i in range(len(tokens) - n + 1))


@dataclass(frozen=True)
class RoleMatch:
    role: str
    priority: str  # primary | secondary
    rank: int
    matched_phrase: str


@dataclass(frozen=True)
class TargetRoleSpec:
    title: str
    priority: str
    rank: int


class TitleMatcher:
    def __init__(
        self,
        roles: list[TargetRoleSpec],
        aliases: dict[str, list[str]] | None = None,
        excluded_keywords: list[str] | None = None,
        max_title_level: int | None = 2,
    ) -> None:
        aliases = {k.lower(): v for k, v in (aliases or {}).items()}
        self._rules: list[tuple[TargetRoleSpec, str, frozenset[str]]] = []
        for role in sorted(roles, key=lambda r: r.rank):
            # Role titles drop level words: "Associate Technical Consultant" -> {technical, consultant}.
            core = _core(role.title)
            if core:
                self._rules.append((role, role.title, core))
            # Aliases are matched exactly as written (level words kept), and must
            # have 2+ tokens. Otherwise "Customer Success Associate" would shrink
            # to {customer, success} and match every customer-success job.
            for alias in aliases.get(role.title.lower(), []):
                tokens = frozenset(tokenize(alias))
                if len(tokens) >= 2:
                    self._rules.append((role, alias, tokens))
        self._excluded = [tokenize(k) for k in (excluded_keywords or []) if tokenize(k)]
        self.max_title_level = max_title_level

    def match(self, title: str) -> RoleMatch | None:
        """Best (lowest-rank) target role whose core tokens all appear in the title."""
        tokens = set(tokenize(title))
        for role, phrase, core in self._rules:
            if core <= tokens:
                return RoleMatch(role.title, role.priority, role.rank, phrase)
        return None

    def seniority_reason(self, title: str) -> str | None:
        """Why the title is too senior, or None if it's acceptable."""
        tokens = tokenize(title)
        for seq in self._excluded:
            if _contains_sequence(tokens, seq):
                return f"title contains '{' '.join(seq)}'"
        if self.max_title_level is not None:
            levels = [_TITLE_LEVELS[t] for t in tokens if t in _TITLE_LEVELS]
            if levels and max(levels) > self.max_title_level:
                return f"title level {max(levels)} > {self.max_title_level}"
        return None
