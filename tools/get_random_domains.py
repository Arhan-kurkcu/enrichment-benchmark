"""Download the 500 random .com domains of CompanyEnrich's public benchmark into data/random_domains.csv.

The list belongs to CompanyEnrich (github.com/CompanyEnrich/company-enrichment-api-benchmark, which has
no licence file), so it is downloaded from their repository instead of being included here.
Run:  python benchmark.py get-random-domains   (or the button in the control panel's Setup tab)
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

import httpx

URL = ("https://raw.githubusercontent.com/CompanyEnrich/company-enrichment-api-benchmark/"
       "main/random_domains.csv")
SOURCE = "CompanyEnrich public benchmark random_domains.csv (Majestic Million .com sample)"
COLS = ["row_id", "segment", "company_name", "input_value", "clean_domain", "country", "source", "hand_check",
        "ref_status", "ref_team_size", "ref_industry", "ref_location"]


def build(text: str) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or "domain" not in rows[0]:
        raise SystemExit("The downloaded file doesn't look like CompanyEnrich's random_domains.csv (no 'domain' column).")
    seen, out = set(), []
    for r in rows:
        d = (r.get("domain") or "").strip().lower()
        if d and d not in seen:
            seen.add(d)
            out.append({"row_id": f"Z{len(out) + 1:03d}", "segment": "random", "company_name": d, "input_value": d,
                        "clean_domain": d, "source": SOURCE, "hand_check": "0"})
    return out


def main(dest: Path) -> int:
    if dest.exists():
        print(f"{dest} already exists - delete it first to download again (segments from a DNS check would be lost).")
        return 0
    r = httpx.get(URL, timeout=30, follow_redirects=True)
    r.raise_for_status()
    rows = build(r.text)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, restval="")
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {dest} ({len(rows)} domains) from {URL}")
    print("Next: validate-domains --dataset data/random_domains.csv --tag-segments  (splits off the domains "
          "that don't resolve, as CompanyEnrich did), then a run with --run random.")
    return len(rows)


if __name__ == "__main__":
    main(Path(__file__).resolve().parents[1] / "data" / "random_domains.csv")
