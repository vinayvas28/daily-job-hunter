"""Classify a posting's location for India-based eligibility.

The classification is deliberately three-valued for remote jobs: clearly
eligible (India/APAC/global), clearly not (another country only), or
*unspecified*, which is kept and flagged so Claude can read the description
in Phase 3 rather than this module guessing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


class LocationCategory:
    INDIA = "india"                          # onsite/hybrid in India
    REMOTE_INDIA = "remote_india"            # remote, India explicitly named
    REMOTE_GLOBAL = "remote_global"          # remote, APAC/worldwide; India likely eligible
    REMOTE_UNSPECIFIED = "remote_unspecified"  # remote, region not stated
    REMOTE_OTHER = "remote_other"            # remote, other countries only
    OTHER = "other"                          # onsite outside India


ELIGIBLE = {
    LocationCategory.INDIA,
    LocationCategory.REMOTE_INDIA,
    LocationCategory.REMOTE_GLOBAL,
    LocationCategory.REMOTE_UNSPECIFIED,
}

_INDIA_TERMS = [
    "india", "bengaluru", "bangalore", "gurugram", "gurgaon", "delhi", "new delhi", "noida", "ghaziabad",
    "faridabad", "hyderabad", "secunderabad", "pune", "mumbai", "bombay", "navi mumbai", "thane", "chennai",
    "madras", "kolkata", "calcutta", "ahmedabad", "jaipur", "kochi", "cochin", "indore", "chandigarh",
    "mohali", "coimbatore", "thiruvananthapuram", "trivandrum", "mysore", "mysuru", "visakhapatnam",
    "karnataka", "maharashtra", "telangana", "haryana", "tamil nadu", "uttar pradesh", "kerala", "gujarat",
]
_GLOBAL_TERMS = ["anywhere", "global", "worldwide", "apac", "apj", "asia", "asia pacific", "asia-pacific"]
# Words that say *how* you work, not *where*. Whatever is left after removing
# them (and punctuation/digits) is a place name. A country denylist can never
# be complete ("Remote - CA", "Bulgaria", "UK - Remote Zone 1"), whereas
# "does it name a place other than India?" generalises.
_FILLER_RE = re.compile(
    r"\b(?:remote|hybrid|onsite|on-site|in-office|office|work from home|wfh|distributed|flexible|fully|"
    r"home|based|first|only|locations?|zone|job requisitions?|or|and|any|multiple|various|tbd|n/a)\b",
    re.IGNORECASE,
)


def names_a_place(text: str) -> bool:
    leftover = re.sub(r"[^a-z]+", " ", _FILLER_RE.sub(" ", text.lower()))
    return bool(leftover.strip())

# Preferred-location aliases: profile names -> strings that count as that place.
CITY_ALIASES: dict[str, list[str]] = {
    "bengaluru": ["bengaluru", "bangalore"],
    "gurugram": ["gurugram", "gurgaon"],
    "delhi ncr": ["delhi", "new delhi", "ncr", "noida", "gurugram", "gurgaon", "ghaziabad", "faridabad"],
    "hyderabad": ["hyderabad", "secunderabad"],
    "mumbai": ["mumbai", "bombay", "navi mumbai", "thane"],
    "chennai": ["chennai", "madras"],
    "kolkata": ["kolkata", "calcutta"],
}


def _term_re(terms: list[str]) -> re.Pattern[str]:
    alternation = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    return re.compile(rf"(?<![a-z])(?:{alternation})(?![a-z])", re.IGNORECASE)


_INDIA_RE = _term_re(_INDIA_TERMS)
_GLOBAL_RE = _term_re(_GLOBAL_TERMS)


@dataclass(frozen=True)
class LocationAssessment:
    category: str
    eligible: bool
    preferred_rank: int | None  # index in the profile's location list; None if not a preferred place


def preferred_rank(text: str, preferred: list[str]) -> int | None:
    for i, name in enumerate(preferred):
        aliases = CITY_ALIASES.get(name.strip().lower(), [name.strip().lower()])
        if _term_re(aliases).search(text):
            return i
    return None


def assess_location(
    locations: list[str], is_remote: bool, preferred: list[str], remote_allowed: bool = True
) -> LocationAssessment:
    text = " | ".join(locations)
    remote = is_remote or bool(re.search(r"\bremote\b", text, re.IGNORECASE))
    rank = preferred_rank(text, preferred)

    if _INDIA_RE.search(text):
        category = LocationCategory.REMOTE_INDIA if remote else LocationCategory.INDIA
    elif not remote:
        category = LocationCategory.OTHER
    elif _GLOBAL_RE.search(text):
        category = LocationCategory.REMOTE_GLOBAL
    elif names_a_place(text):
        category = LocationCategory.REMOTE_OTHER  # remote, but restricted to somewhere else
    else:
        category = LocationCategory.REMOTE_UNSPECIFIED

    eligible = category in ELIGIBLE
    if category != LocationCategory.INDIA and not remote_allowed:
        eligible = False
    return LocationAssessment(category=category, eligible=eligible, preferred_rank=rank)
