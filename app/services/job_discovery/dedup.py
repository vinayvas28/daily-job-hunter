"""Canonical URLs and duplicate keys."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.job_discovery.matching import tokenize

# Query parameters that only track where a click came from. Everything else
# is kept, because some boards put the job ID in the query (e.g. ?gh_jid=123).
_TRACKING_PARAMS = {"gh_src", "source", "src", "ref", "referrer", "lever-source", "lever-origin", "trk", "fbclid", "gclid"}


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    path = re.sub(r"/{2,}", "/", parts.path).rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower() or "https", parts.netloc.lower(), path, urlencode(sorted(query)), "")
    )


def dedup_key(company: str, title: str) -> str:
    """Same company + same normalised title = same opportunity for our purposes."""
    company_key = re.sub(r"[^a-z0-9]+", "", company.lower())
    return f"{company_key}|{' '.join(tokenize(title))}"[:500]
