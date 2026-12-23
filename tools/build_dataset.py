"""Build the 500-row benchmark dataset (data/domains.csv).

Sources
  * data/sources/large_companies.csv     - hand-curated well-known companies
  * data/sources/regional_companies.csv  - hand-curated DE / TR / EU mid-size companies
  * Y Combinator public directory (github.com/yc-oss/api) - startups, regional
    startups, inactive and acquired companies. Downloaded to data/sources/ on first run.

None of the sources come from a provider under test, so no provider gets a
"home advantage" on coverage.

Usage:  python tools/build_dataset.py [--seed 42] [--out data/domains.csv]
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bench.domain_utils import clean_domain  # noqa: E402

YC_URL = "https://raw.githubusercontent.com/yc-oss/api/main/companies/all.json"
YC_CACHE = ROOT / "data" / "sources" / "yc_companies.json"

# Hosts where the registrable domain is shared by many unrelated sites.
SHARED_HOSTS = {
    "github.io", "github.com", "vercel.app", "netlify.app", "herokuapp.com", "notion.site",
    "webflow.io", "wixsite.com", "carrd.co", "substack.com", "medium.com", "linkedin.com",
    "ycombinator.com", "google.com", "apple.com", "framer.website", "framer.ai", "bubbleapps.io",
    "squarespace.com", "wordpress.com", "typeform.com", "notion.so", "producthunt.com",
    "apps.apple.com", "facebook.com", "twitter.com", "x.com", "instagram.com", "replit.app",
}

SEGMENT_SIZES = {"large": 100, "startup": 150, "regional": 100, "defunct": 75, "messy": 75}
HAND_CHECK_PER_SEGMENT = 10

# Ways real users mangle a domain. {d} = clean domain, {D} = upper-case domain.
MESSY_TEMPLATES = [
    "https://www.{d}", "http://{d}/", "www.{D}", "{d}/about-us", "  {d}  ", "info@{d}",
    "https://{d}/?utm_source=newsletter", "{D}", "Https://WWW.{d}/en/", "https://{d}/contact",
    "hello@{d}", "{d}.", "www.{d}/careers", "HTTP://{D}", "https://www.{d}/#home",
]

FIELDS = ["row_id", "segment", "company_name", "input_value", "clean_domain", "country",
          "source", "hand_check", "ref_status", "ref_team_size", "ref_industry", "ref_location"]


def load_yc() -> list[dict]:
    if not YC_CACHE.exists():
        print(f"Downloading YC directory -> {YC_CACHE}")
        YC_CACHE.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(YC_URL, YC_CACHE)
    return json.loads(YC_CACHE.read_text(encoding="utf-8"))


COUNTRY_NAMES = {
    "US": "United States of America", "DE": "Germany", "TR": "Turkey", "GB": "United Kingdom",
    "FR": "France", "CH": "Switzerland", "SE": "Sweden", "FI": "Finland", "NL": "Netherlands",
    "ES": "Spain", "DK": "Denmark", "JP": "Japan", "KR": "South Korea", "TW": "Taiwan",
    "IN": "India", "EE": "Estonia", "PL": "Poland",
}


def read_curated(name: str) -> list[dict]:
    with open(ROOT / "data" / "sources" / name, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def yc_country(c: dict) -> str:
    regions = [r for r in (c.get("regions") or []) if r not in ("Remote", "Partly Remote", "Fully Remote")]
    return regions[0] if regions else ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=str(ROOT / "data" / "domains.csv"))
    args = ap.parse_args()
    rng = random.Random(args.seed)

    used: set[str] = set()
    rows: list[dict] = []

    def add(segment: str, name: str, domain: str, country: str, source: str,
            input_value: str | None = None, yc: dict | None = None) -> bool:
        d = clean_domain(domain)
        if not d or d in used:
            return False
        used.add(d)
        rows.append({
            "segment": segment, "company_name": name, "input_value": input_value or d,
            "clean_domain": d, "country": country, "source": source,
            "ref_status": (yc or {}).get("status", ""),
            "ref_team_size": (yc or {}).get("team_size") or "",
            "ref_industry": (yc or {}).get("industry", ""),
            "ref_location": (yc or {}).get("all_locations", ""),
        })
        return True

    # 1) curated lists
    for c in read_curated("large_companies.csv")[: SEGMENT_SIZES["large"]]:
        add("large", c["name"], c["domain"], COUNTRY_NAMES.get(c["country"], c["country"]), "curated")
    regional_curated = read_curated("regional_companies.csv")
    for c in regional_curated:
        add("regional", c["name"], c["domain"], COUNTRY_NAMES.get(c["country"], c["country"]), "curated")

    # 2) YC pool, shuffled once so every segment draws from a random order
    yc = [c for c in load_yc() if c.get("website")]
    rng.shuffle(yc)

    def usable(c: dict) -> bool:
        host = clean_domain(c["website"], keep_subdomain=True)
        reg = clean_domain(c["website"])
        return bool(reg) and reg not in used and host not in SHARED_HOSTS and reg not in SHARED_HOSTS

    def take(segment: str, n: int, pred, messy: bool = False) -> None:
        got = 0
        for c in yc:
            if got >= n:
                break
            if not usable(c) or not pred(c):
                continue
            d = clean_domain(c["website"])
            inp = None
            if messy:
                tpl = MESSY_TEMPLATES[got % len(MESSY_TEMPLATES)]
                inp = tpl.format(d=d, D=d.upper())
            if add(segment, c["name"], d, yc_country(c), "yc-oss", inp, c):
                got += 1
        if got < n:
            print(f"WARNING: segment {segment} only got {got}/{n}")

    small = lambda c: c.get("team_size") and 1 <= c["team_size"] <= 500  # noqa: E731
    non_us = lambda c: yc_country(c) not in ("", "United States of America", "Unspecified")  # noqa: E731

    take("regional", SEGMENT_SIZES["regional"] - len([r for r in rows if r["segment"] == "regional"]),
         lambda c: c["status"] == "Active" and small(c) and non_us(c))
    take("startup", SEGMENT_SIZES["startup"], lambda c: c["status"] == "Active" and small(c))
    take("defunct", 50, lambda c: c["status"] == "Inactive")
    take("defunct", SEGMENT_SIZES["defunct"] - 50, lambda c: c["status"] == "Acquired")
    take("messy", SEGMENT_SIZES["messy"], lambda c: c["status"] == "Active" and small(c), messy=True)

    # 3) ids + stratified hand-check sample
    prefix = {"large": "L", "startup": "S", "regional": "R", "defunct": "X", "messy": "M"}
    counters: dict[str, int] = {}
    for r in rows:
        counters[r["segment"]] = counters.get(r["segment"], 0) + 1
        r["row_id"] = f"{prefix[r['segment']]}{counters[r['segment']]:03d}"
        r["hand_check"] = 0
    check_rng = random.Random(args.seed + 1)
    for seg in SEGMENT_SIZES:
        seg_rows = [r for r in rows if r["segment"] == seg]
        for r in check_rng.sample(seg_rows, min(HAND_CHECK_PER_SEGMENT, len(seg_rows))):
            r["hand_check"] = 1

    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)

    print(f"Wrote {len(rows)} rows -> {args.out}")
    for seg in SEGMENT_SIZES:
        n = sum(r["segment"] == seg for r in rows)
        hc = sum(r["segment"] == seg and r["hand_check"] for r in rows)
        print(f"  {seg:<9} {n:>4} rows  ({hc} hand-check)")


if __name__ == "__main__":
    main()
