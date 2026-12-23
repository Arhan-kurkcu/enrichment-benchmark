"""The common schema every provider response is mapped into, plus value helpers."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

# Canonical fields. Order = column order in normalized.csv and the review sheet.
FIELDS = [
    "name",
    "domain",
    "employees_exact",
    "employees_range",    # always one of EMPLOYEE_BUCKETS after normalization
    "employees_alt",      # the provider's OTHER headcount figure, when it gives two (bucket)
    "industry",
    "country",
    "city",
    "linkedin_url",
    "founded_year",
    "revenue",
    "description",
    "phone",
]

# CompanyEnrich's public benchmark: 27 canonical fields in 8 categories (domain+website, funding
# fields and parent/subsidiary/affiliates already merged there to avoid double counting).
DEPTH_FIELDS = [
    ("core_identity", "company_id"), ("core_identity", "name"), ("core_identity", "domain_website"),
    ("core_identity", "description"), ("core_identity", "logo"),
    ("firmographics", "industry"), ("firmographics", "employee_count_or_range"), ("firmographics", "revenue"),
    ("firmographics", "founded_year"), ("firmographics", "company_type"),
    ("location_contact", "location"), ("location_contact", "phone"), ("location_contact", "email"),
    ("social_web", "linkedin"), ("social_web", "facebook"), ("social_web", "twitter_x"),
    ("social_web", "instagram"), ("social_web", "youtube"), ("social_web", "crunchbase"),
    ("social_web", "follower_count"),
    ("taxonomy", "categories"), ("taxonomy", "keywords_tags_specialties"), ("taxonomy", "naics"),
    ("taxonomy", "sic"),
    ("technology", "technologies"), ("funding", "funding_data"), ("org_structure", "corporate_relations"),
]

EMPLOYEE_BUCKETS = [
    (1, 10, "1-10"),
    (11, 50, "11-50"),
    (51, 200, "51-200"),
    (201, 500, "201-500"),
    (501, 1000, "501-1000"),
    (1001, 5000, "1001-5000"),
    (5001, 10000, "5001-10000"),
    (10001, 10**12, "10001+"),
]
BUCKET_ORDER = [b[2] for b in EMPLOYEE_BUCKETS]

_EMPTY_STRINGS = {"", "unknown", "n/a", "na", "null", "none", "-", "--", "undefined", "not available"}


def is_empty(value: Any) -> bool:
    """True for anything that should NOT count as a filled field."""
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == 0 or value != value  # 0 or NaN
    if isinstance(value, str):
        return value.strip().lower() in _EMPTY_STRINGS
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) == 0 or all(is_empty(v) for v in (value.values() if isinstance(value, dict) else value))
    return False


def get_path(obj: Any, path: str) -> Any:
    """Read a dotted path such as 'location.country.name' or 'industries.0'."""
    cur = obj
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, list):
            if part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def first_of(obj: Any, paths: list[str]) -> Any:
    """Return the first non-empty value among several candidate paths."""
    for p in paths:
        v = get_path(obj, p)
        if not is_empty(v):
            return v
    return None


def _num(token: str) -> float | None:
    token = token.strip().lower().replace(",", "").replace("+", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", token)
    if not m:
        return None
    n = float(m.group(1))
    return n * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2)]


def bucket_for_count(n: float | int | None) -> str | None:
    if n is None or n <= 0:
        return None
    for lo, hi, label in EMPLOYEE_BUCKETS:
        if lo <= n <= hi:
            return label
    return None


def employees_to_bucket(value: Any) -> str | None:
    """Map an exact count or any range string ('200-500', '1K-5K', 'over-10K', '10001+') to a bucket.

    Ranges are placed by their midpoint so providers with different bucket
    boundaries (e.g. '200-500' vs '201-500') still land in the same bucket.
    """
    if is_empty(value):
        return None
    if isinstance(value, (int, float)):
        return bucket_for_count(value)
    if isinstance(value, dict):  # e.g. {"min": 51, "max": 200}
        lo, hi = value.get("min") or value.get("start"), value.get("max") or value.get("end")
        value = f"{lo}-{hi}" if lo and hi else (lo or hi)
        return employees_to_bucket(value)
    s = str(value).strip().lower().replace("employees", "").replace(" ", "")
    s = s.replace("–", "-").replace("to", "-")
    if s.startswith(("over-", "over", ">")) or s.endswith("+"):
        n = _num(s.replace("over-", "").replace("over", "").replace(">", ""))
        return bucket_for_count(n + 1) if n is not None else None
    if "-" in s:
        lo_s, hi_s = s.split("-", 1)
        lo, hi = _num(lo_s), _num(hi_s)
        if lo is not None and hi is not None:
            return bucket_for_count((lo + hi) / 2)
    n = _num(s)
    return bucket_for_count(n)


def to_int(value: Any) -> int | None:
    if is_empty(value):
        return None
    try:
        return int(float(str(value).replace(",", "")))
    except (TypeError, ValueError):
        return None


def year_from(value: Any) -> int | None:
    """Pull a 4-digit year out of ints, 'd1998-09-04', '1998', {'str': ...} etc."""
    if is_empty(value):
        return None
    if isinstance(value, dict):
        value = value.get("str") or value.get("value") or value.get("year")
    m = re.search(r"(1[6-9]\d\d|20\d\d)", str(value))
    return int(m.group(1)) if m else None


def as_text(value: Any) -> str | None:
    """Flatten lists/dicts into a readable string for CSV output."""
    if is_empty(value):
        return None
    if isinstance(value, list):
        parts = [as_text(v) for v in value]
        return "; ".join(p for p in parts if p)
    if isinstance(value, dict):
        for key in ("name", "value", "url", "str", "label"):
            if not is_empty(value.get(key)):
                return as_text(value[key])
        return None
    return str(value).strip()


def normalize_linkedin(url: Any) -> str | None:
    """Reduce a LinkedIn company URL to 'linkedin.com/company/<slug>' for comparison."""
    text = as_text(url)
    if not text:
        return None
    text = unquote(text)  # 'weidm%c3%bcller' -> 'weidmüller'
    m = re.search(r"linkedin\.com/(company|school|showcase)/([^/?#]+)", text.lower())
    if m:
        return f"linkedin.com/{m.group(1)}/{m.group(2)}"
    if not text.startswith("http") and "/" not in text:  # bare slug / id
        return f"linkedin.com/company/{text.lower()}"
    return text.lower()
