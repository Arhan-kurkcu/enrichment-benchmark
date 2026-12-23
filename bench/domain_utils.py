"""Helpers for turning messy user input into a clean registrable domain."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

# Second-level labels that sit under a country TLD (example.com.tr, example.co.uk ...)
_SECOND_LEVEL = {"com", "co", "net", "org", "gov", "edu", "ac", "gen", "biz", "info", "ltd", "plc"}


def clean_domain(value: str | None, keep_subdomain: bool = False) -> str:
    """Normalize a URL, e-mail or domain-ish string to a bare domain.

    >>> clean_domain(" https://WWW.Example.com/about?x=1 ")
    'example.com'
    >>> clean_domain("info@example.com.tr")
    'example.com.tr'
    >>> clean_domain("blog.example.co.uk")
    'example.co.uk'
    """
    if value is None:
        return ""
    s = str(value).strip().lower()
    if not s:
        return ""
    if "@" in s and "://" not in s:          # e-mail address
        s = s.rsplit("@", 1)[1]
    if "://" not in s:
        s = "http://" + s
    host = urlsplit(s).hostname or ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not re.fullmatch(r"[a-z0-9.-]+", host) or "." not in host:
        return ""
    if keep_subdomain:
        return host
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _SECOND_LEVEL and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])
