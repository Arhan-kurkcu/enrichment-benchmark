"""Field grading rules, aligned with the Openbenchmarks company-enrichment benchmark.

Rules (the same as Openbenchmarks wherever code can decide):
  hq            the reference country AND city must match. City spellings/aliases match
                (GeoNames table), a place inside a city matches it, and for US companies a
                suburb in the same metropolitan area (Census CBSA) counts as the same place.
                Non-US places the tables can't settle go to the reviewer ("review").
  employees     same band; or an exact count inside the reference band; or the reference
                exact count inside the provider's band; or two exact counts within 5%;
                or band ends each within 1 ("200-500" = "201-500").
  founded_year  exact year.
  linkedin_url  same company page (the part after /company/), or an accepted alternate page.
  industry      the same label after normalising -> correct; otherwise the reviewer decides
                (same primary business, a synonym, a broader or narrower label = correct).
  A blank answer is wrong ("missing") when the reference has a value.

Ported from Openbenchmarks' judge/grader.py (MIT licence, Copyright (c) 2026 OpenBenchmarks
Labs, github.com/openbenchmarks-labs/OB-Company-Enrichment-Firmographics). Their model judge is
replaced by a human verdict in the review page. Location tables: bench/data/openbenchmarks/
(places.json = GeoNames cities15000, CC BY 4.0; metros.json = US Census Bureau CBSA data).
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

DATA = Path(__file__).resolve().parent / "data" / "openbenchmarks"

CORRECT, WRONG, MISSING, REVIEW, NO_TRUTH = "correct", "wrong", "missing", "review", "no_truth"


# ---------------------------------------------------------------- text helpers
def _norm(raw: Any) -> str:
    text = unicodedata.normalize("NFKD", str(raw or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.strip().lower())


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text)


def _blank(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and v != v:
        return True
    return str(v).strip().lower() in ("", "nan", "none", "null", "n/a", "unknown", "0")


# ---------------------------------------------------------------- location tables (loaded once)
@lru_cache(maxsize=1)
def _tables():
    places = json.loads((DATA / "places.json").read_text(encoding="utf-8"))
    metros = json.loads((DATA / "metros.json").read_text(encoding="utf-8"))
    rules = json.loads((DATA / "hq_rules.json").read_text(encoding="utf-8"))

    country = {}
    for row in places.get("countries") or []:
        iso2 = str(row["iso2"]).upper()
        for alias in [iso2, row.get("iso3", ""), *(row.get("names") or [])]:
            if alias:
                country[_norm(alias)] = iso2
    for uk in ("uk", "england", "scotland", "wales", "great britain", "united kingdom"):
        country[uk] = "GB"
    for us in ("us", "usa", "u.s.", "u.s.a.", "united states", "united states of america", "america"):
        country[us] = "US"
    for tr in ("turkey", "turkiye", "türkiye", "republic of turkey"):
        country[_norm(tr)] = "TR"
    country.update({"south korea": "KR", "korea": "KR", "republic of korea": "KR", "russia": "RU",
                    "czech republic": "CZ", "czechia": "CZ", "the netherlands": "NL", "holland": "NL",
                    "uae": "AE", "vietnam": "VN", "taiwan": "TW", "hong kong": "HK"})

    rows = places.get("cities") or []
    canonical = {r["name"]: r.get("in") or r["name"] for r in rows}
    city = {}
    for r in rows:
        target = _norm(canonical.get(r["name"], r["name"]))
        for name in [r["name"], *(r.get("aliases") or [])]:
            city[_norm(name)] = target
    compact_city = {}
    for name, c in city.items():
        compact_city.setdefault(_compact(name), c)

    city_metros = {_norm(r["name"]): set(r.get("metros") or []) for r in metros.get("cities") or []}
    city_metros.update({_norm(n): {code} for n, code in (rules.get("city_metros") or {}).items()})
    cbsa = {code: row["cbsa"] for code, row in metros["metros"].items()}
    return {
        "country": country, "city": city, "compact_city": compact_city, "city_names": set(city.values()),
        "city_metros": city_metros, "cbsa": cbsa,
        "no_place": {_norm(n) for n in rules.get("key_no_place") or []},
        "same_area": [tuple(p) for p in rules.get("same_area") or []],
        "different_area": [tuple(p) for p in rules.get("different_area") or []],
    }


CITY_STATES = {"SG", "HK", "MO", "MC", "VA"}
US_STATES = {_norm(s) for s in (
    "Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho "
    "Illinois Indiana Iowa Kansas Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota Mississippi "
    "Missouri Montana Nebraska Nevada Ohio Oklahoma Oregon Pennsylvania Tennessee Texas Utah Vermont Virginia "
    "Washington Wisconsin Wyoming").split()} | {_norm(s) for s in (
    "New Hampshire", "New Jersey", "New Mexico", "New York", "North Carolina", "North Dakota", "Rhode Island",
    "South Carolina", "South Dakota", "West Virginia", "District of Columbia")}


def country_code(raw: Any) -> str:
    """'United States' / 'US' / 'USA' -> 'US'. Unknown names are returned normalised."""
    n = _norm(raw)
    return _tables()["country"].get(n, n.upper() if len(n) == 2 else n)


def _city(piece: str) -> str:
    t = _tables()
    n = _norm(piece)
    return t["city"].get(n) or t["compact_city"].get(_compact(n)) or n


def _city_readings(raw: Any) -> list[str]:
    """'Sandton, Johannesburg' -> both; 'Palo Alto or San Francisco' -> both; drops US state names."""
    out = []
    parts = [p for p in re.split(r"\s+or\s+|\s+[-–]\s+|[,/()]", str(raw or "")) if p.strip()]
    for i, piece in enumerate(parts):
        n = _norm(piece)
        if not n or (i > 0 and (n in US_STATES or _city(piece) not in _tables()["city_names"])):
            continue
        out.append(_city(piece))
    return out


def _one_name(a: str, b: str) -> bool:
    """'Frankfurt am Main' = 'Frankfurt' (all words of the shorter name in the longer one),
    unless both are separate known cities ('York' vs 'New York')."""
    names = _tables()["city_names"]
    if a in names and b in names:
        return False
    wa, wb = set(re.findall(r"[a-z0-9]+", a)), set(re.findall(r"[a-z0-9]+", b))
    return bool(wa and wb) and (wa <= wb or wb <= wa)


def _metros(c: str) -> set[str]:
    return _tables()["city_metros"].get(c) or _tables()["city_metros"].get(_norm(c)) or set()


def _same_metro(a: set[str], b: set[str]) -> bool:
    t = _tables()
    pair_in = lambda pairs: any((x in a and y in b) or (y in a and x in b) for x, y in pairs)  # noqa: E731
    if pair_in(t["different_area"]):
        return False
    return bool({t["cbsa"][m] for m in a} & {t["cbsa"][m] for m in b}) or pair_in(t["same_area"])


def grade_country(truth: Any, pred: Any) -> str:
    if _blank(truth):
        return NO_TRUTH
    if _blank(pred):
        return MISSING
    return CORRECT if country_code(truth) == country_code(pred) else WRONG


def grade_city(truth_city: Any, pred_city: Any, country: Any = None) -> str:
    """City alone (country handled separately). 'review' = a human has to decide."""
    if _blank(truth_city):
        return NO_TRUTH
    if _blank(pred_city):
        return MISSING
    t, p = _city_readings(truth_city), _city_readings(pred_city)
    if not t or not p:
        return REVIEW
    if set(t) <= _tables()["no_place"]:
        return NO_TRUTH
    if set(t) & set(p) or any(_one_name(a, b) for a in t for b in p):
        return CORRECT
    if country is not None and country_code(country) in CITY_STATES:
        return CORRECT
    tm, pm = set().union(*(_metros(c) for c in t)), set().union(*(_metros(c) for c in p))
    if (country is None or country_code(country) == "US") and tm and pm:
        return CORRECT if _same_metro(tm, pm) else WRONG
    return REVIEW


def grade_hq(truth_country: Any, truth_city: Any, pred_country: Any, pred_city: Any) -> str:
    """Openbenchmarks HQ rule: country and (when the reference has one) city must both match."""
    if _blank(truth_country) and _blank(truth_city):
        return NO_TRUTH
    if _blank(pred_country) and _blank(pred_city):
        return MISSING
    if not _blank(truth_country):
        if _blank(pred_country):
            return MISSING
        if country_code(truth_country) != country_code(pred_country):
            return WRONG
    if _blank(truth_city):
        return CORRECT
    if country_code(truth_country) in CITY_STATES:
        return CORRECT
    if _blank(pred_city):
        return MISSING       # country right, city not given: the HQ is incomplete
    return grade_city(truth_city, pred_city, truth_country)


# ---------------------------------------------------------------- headcount
def _num(tok: str) -> float | None:
    tok = tok.strip().lower().replace(",", "").replace("+", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", tok)
    if not m:
        return None
    return float(m.group(1)) * {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2)]


def parse_band(raw: Any) -> tuple[int, int | None] | None:
    """(low, high) from '51-200', '1K-5K', '52', '10001+', 'over-10K', 'myself only'. high=None = open."""
    if _blank(raw):
        return None
    if isinstance(raw, (int, float)):
        return (int(raw), int(raw)) if raw > 0 else None
    s = str(raw).strip().lower().replace("employees", "").replace("–", "-").replace(" to ", "-").replace(" ", "")
    if s == "myselfonly":
        return (1, 1)
    if s.startswith(("over-", "over", ">")) or s.endswith("+"):
        n = _num(re.sub(r"^(over-|over|>)", "", s))
        if n is None:
            return None
        n = int(n)
        return (n if s.endswith("+") else n + 1, None)
    if "-" in s:
        lo, hi = s.split("-", 1)
        lo_n, hi_n = _num(lo), _num(hi)
        if lo_n is not None and hi_n is not None:
            return (int(lo_n), int(hi_n))
        return None
    n = _num(s)
    return (int(n), int(n)) if n else None


STANDARD_BANDS = [(1, 10), (11, 50), (51, 200), (201, 500), (501, 1000), (1001, 5000), (5001, 10000), (10001, None)]


def _lower_two(b):
    return (2 if b[0] == 1 else b[0], b[1])


def _in_band(v: int, band, open_ok: bool = True) -> bool:
    lo, hi = band
    if hi is None and not open_ok:
        return False
    return lo <= v and (hi is None or v <= hi)


def grade_employees(truth: Any, pred: Any, truth_exact: Any = None) -> str:
    """Openbenchmarks employee-band rule (see module docstring). `truth` may be a band or a count."""
    t = parse_band(truth)
    if t is None:
        return NO_TRUTH
    if t[0] == t[1] and (truth_exact is None or _blank(truth_exact)):
        # an exact reference count: compare against its standard size band, keep the count for the 5% rule
        truth_exact = t[0]
        t = next(((lo, hi) for lo, hi in STANDARD_BANDS if lo <= t[0] and (hi is None or t[0] <= hi)), t)
    p = parse_band(pred)
    if p is None:
        return MISSING
    if _lower_two(t) == _lower_two(p):
        return CORRECT
    if p[1] is None:   # open answer "181+": right only when its floor sits inside the reference band
        low = _lower_two(p)[0]
        t_low, t_high = _lower_two(t)
        inside = low <= t_high if t_high is not None else True
        return CORRECT if low >= t_low and inside else WRONG
    p_exact = p[0] if p[0] == p[1] else None
    if truth_exact is not None and not _blank(truth_exact):
        t_exact = int(float(truth_exact))
    else:
        t_exact = t[0] if t[0] == t[1] else None
    if p_exact is not None and _in_band(p_exact, t):
        return CORRECT
    if p_exact is None and all(_in_band(end, t) for end in p):
        return CORRECT
    if t_exact is not None and _in_band(t_exact, p):
        return CORRECT
    if p_exact is not None and t_exact is not None:
        return CORRECT if abs(p_exact - t_exact) * 100 <= t_exact * 5 else WRONG
    if None not in (*t, *p) and abs(t[0] - p[0]) <= 1 and abs(t[1] - p[1]) <= 1:
        return CORRECT
    return WRONG


# ---------------------------------------------------------------- the rest
def grade_founded_year(truth: Any, pred: Any) -> str:
    ty, py = _year(truth), _year(pred)
    if ty is None:
        return NO_TRUTH
    if py is None:
        return MISSING
    return CORRECT if ty == py else WRONG


def _year(v: Any) -> int | None:
    if _blank(v):
        return None
    m = re.search(r"(1[5-9]\d\d|20\d\d)", str(v))
    return int(m.group(1)) if m else None


def linkedin_slug(raw: Any) -> str:
    if _blank(raw):
        return ""
    s = unquote(str(raw).strip())
    if "linkedin" not in s.lower() and "/" not in s:
        return s.lower().strip("/")
    if "://" not in s:
        s = "https://" + s
    path = urlsplit(s).path.strip("/").rstrip(".").lower()
    parts = path.split("/")
    if len(parts) >= 2 and parts[0] in ("company", "school", "showcase"):
        return parts[1]
    return parts[-1] if parts else ""


def grade_linkedin(truth: Any, pred: Any, alternates: Any = None) -> str:
    t = linkedin_slug(truth)
    if not t:
        return NO_TRUTH
    p = linkedin_slug(pred)
    if not p:
        return MISSING
    alts = alternates if isinstance(alternates, (list, tuple)) else \
        [a for a in re.split(r"[\s;,]+", str(alternates or "")) if a]
    accepted = {t, *(linkedin_slug(a) for a in alts)}
    if p in accepted:
        return CORRECT
    if p.isdigit() or t.isdigit():
        return REVIEW        # numeric company id vs a name slug: open the link to check
    return WRONG


def _industry_norm(text: Any) -> str:
    text = "".join(ch for ch in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("&", " and ")).strip()


def grade_industry(truth: Any, pred: Any, human: Any = None) -> str:
    """Same label as the reference -> correct automatically; otherwise the reviewer's verdict.
    'review' = still waiting for a human verdict."""
    if _blank(pred):
        return MISSING          # every company has an industry, so a blank one is missing
    h = str(human or "").strip().lower()
    if h in (CORRECT, WRONG):
        return h
    if not _blank(truth):
        p = _industry_norm(pred)
        if any(p == _industry_norm(t) for t in re.split(r"[;|]", str(truth)) if t.strip()):
            return CORRECT
    return REVIEW
