"""Small shared helpers: URLs, dates and text similarity."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

_TRACKING_PREFIXES = ("utm_", "mc_", "pk_")
_TRACKING_PARAMS = {"fbclid", "gclid", "dclid", "msclkid", "ref", "ref_src", "cmpid", "ocid", "smid", "src", "sr_share"}


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def domain_matches(domain: str, patterns: list[str]) -> bool:
    """True if `domain` is one of `patterns` or a subdomain of one."""
    domain = domain.lower()
    return any(domain == p.lower() or domain.endswith("." + p.lower()) for p in patterns)


def normalise_url(url: str) -> str:
    """Canonical form for repeat detection: no tracking params, fragment, www or trailing slash."""
    parts = urlparse(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PREFIXES) and k.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunparse(("https", host, path, "", urlencode(sorted(query)), ""))


def parse_date(value: str | None) -> datetime | None:
    """Parse ISO 8601, RFC 2822 or YYYY-MM-DD into an aware UTC datetime."""
    if not value:
        return None
    value = value.strip()
    parsed: datetime | None = None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def headline_similarity(a: str, b: str) -> float:
    def words(text: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", text.lower()))

    return SequenceMatcher(None, words(a), words(b)).ratio()
