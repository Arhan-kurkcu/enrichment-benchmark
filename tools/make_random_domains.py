"""Draw our own random .com domain sample from the Majestic Million -> data/random_majestic.csv

Same method as CompanyEnrich's public benchmark (their maj.py), so results are comparable with their
published find rates, plus three changes that make the sample better for benchmarking:

  same as theirs   source: the Majestic Million (top 1M sites by referring subnets)
                   only plain .com domains: letters only, no digits / hyphens / subdomains, >= 2 letters
                   diversity: at most 3 domains per 2-letter prefix, then balanced across first letters
  improvements     1. a fixed random seed: anyone can rebuild exactly the same list (theirs has no seed)
                   2. the DNS check is built in and the sample is topped up until it has `size` domains that
                      resolve (they started from 500 and ended with 349 after the DNS check)
                   3. domains already in data/domains.csv are left out, so the two datasets don't overlap

Licence of the source: "Majestic Million CSV by Majestic 12 is licensed under a Creative Commons
Attribution 3.0 Unported License" (majestic.com/reports/majestic-million). The sample is a derived
work and keeps that attribution in its source column and in the README.

Run:  python benchmark.py make-random-domains [--size 500] [--seed 2026]   (or the control panel, Setup tab)
"""
from __future__ import annotations

import asyncio
import csv
import gzip
import io
import random
import socket
from collections import defaultdict
from datetime import date
from pathlib import Path

MAJESTIC_URL = "https://downloads.majestic.com/majestic_million.csv"
# Frozen copy of the 12 December 2026 list (same licence), used when majestic.com can't be reached and to
# rebuild the list that ships with this project exactly.
MIRROR_PARTS = [f"https://raw.githubusercontent.com/datasets/majestic-million/main/data/majestic-million-{p}.csv"
                for p in ("1-250000", "250001-500000", "500001-750000", "750001-1000000")]
ATTRIBUTION = ("Majestic Million {day} (majestic.com, CC BY 3.0), sampled with seed {seed} by "
               "tools/make_random_domains.py (CompanyEnrich benchmark method){dns}")
MAX_PER_TWO_CHAR = 3
COLS = ["row_id", "segment", "company_name", "input_value", "clean_domain", "country", "source", "hand_check",
        "ref_status", "ref_team_size", "ref_industry", "ref_location", "majestic_rank"]


def is_valid_com(domain: str) -> bool:
    """CompanyEnrich's filter: exactly <letters>.com, at least 2 letters."""
    parts = domain.split(".")
    return len(parts) == 2 and parts[1] == "com" and len(parts[0]) >= 2 and parts[0].isalpha() and parts[0].isascii()


def read_majestic(raw: bytes) -> list[tuple[str, int]]:
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    out = []
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", errors="ignore"))):
        d = (row.get("Domain") or row.get("domain") or "").strip().lower()     # majestic.com / GitHub mirror
        if d:
            try:
                rank = int(row.get("GlobalRank") or row.get("global_rank") or 0)
            except ValueError:
                rank = 0
            out.append((d, rank))
    return out


def diverse_order(domains: list[str], rng: random.Random) -> list[str]:
    """CompanyEnrich's diversity rule, written as an ordering so the sample can be topped up:
    shuffle, keep at most 3 per 2-letter prefix, then take letters round-robin (balanced first letters)."""
    shuffled = sorted(set(domains))
    rng.shuffle(shuffled)
    per_two: dict[str, int] = defaultdict(int)
    by_letter: dict[str, list[str]] = defaultdict(list)
    for d in shuffled:
        two = d[:2]
        if per_two[two] < MAX_PER_TWO_CHAR:
            per_two[two] += 1
            by_letter[d[0]].append(d)
    order, letters = [], sorted(by_letter)
    while any(by_letter[l] for l in letters):
        for l in letters:
            if by_letter[l]:
                order.append(by_letter[l].pop(0))
    return order


async def _resolves(domain: str, sem: asyncio.Semaphore) -> bool:
    async with sem:
        try:
            await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(domain, 443), timeout=10)
            return True
        except (socket.gaierror, asyncio.TimeoutError, OSError, UnicodeError):
            return False


async def pick_resolving(candidates: list[str], size: int, resolver=None, batch: int = 100) -> tuple[list[str], int]:
    """Walk the diverse order and keep domains that resolve until `size` are found."""
    resolver = resolver or _resolves
    sem = asyncio.Semaphore(30)
    picked, checked = [], 0
    for i in range(0, len(candidates), batch):
        chunk = candidates[i:i + batch]
        ok = await asyncio.gather(*(resolver(d, sem) for d in chunk))
        for d, good in zip(chunk, ok):
            checked += 1
            if good:
                picked.append(d)
                if len(picked) == size:
                    return picked, checked
    return picked, checked


def build(majestic: list[tuple[str, int]], exclude: set[str], size: int, seed: int,
          resolving_only: bool = True, resolver=None, day: str | None = None) -> tuple[list[dict], dict]:
    rank = {d: r for d, r in majestic}
    pool = [d for d, _ in majestic if is_valid_com(d) and d not in exclude]
    order = diverse_order(pool, random.Random(seed))
    if resolving_only:
        chosen, checked = asyncio.run(pick_resolving(order, size, resolver))
    else:
        chosen, checked = order[:size], 0
    chosen = sorted(chosen)
    src = ATTRIBUTION.format(day=day or date.today().isoformat(), seed=seed,
                             dns="; only domains that resolved in DNS" if resolving_only else
                             "; not DNS-checked (run validate-domains --tag-segments)")
    rows = [{"row_id": f"Y{i:03d}", "segment": "random", "company_name": d, "input_value": d, "clean_domain": d,
             "source": src, "hand_check": "0", "majestic_rank": rank.get(d, "")} for i, d in enumerate(chosen, 1)]
    stats = {"majestic_domains": len(majestic), "plain_com": len(pool), "dns_checked": checked,
             "resolving_share": round(100 * len(chosen) / checked, 1) if checked else None, "sample": len(rows)}
    return rows, stats


def download(snapshot: bool = False) -> tuple[list[tuple[str, int]], str]:
    """Today's list from majestic.com, or the frozen 12 December 2026 copy on GitHub."""
    import httpx
    if not snapshot:
        try:
            print(f"Downloading the Majestic Million from {MAJESTIC_URL} (about 80 MB) ...")
            r = httpx.get(MAJESTIC_URL, timeout=300, follow_redirects=True)
            r.raise_for_status()
            return read_majestic(r.content), date.today().isoformat()
        except httpx.HTTPError as e:
            print(f"  majestic.com not reachable ({type(e).__name__}) - using the 12 December 2026 copy instead.")
    out = []
    for url in MIRROR_PARTS:
        print(f"Downloading {url.rsplit('/', 1)[-1]} ...")
        r = httpx.get(url, timeout=300, follow_redirects=True)
        r.raise_for_status()
        out += read_majestic(r.content)
    return out, "2026-12-12"


def main(root: Path, size: int = 500, seed: int = 2026, resolving_only: bool = True, force: bool = False,
         snapshot: bool = False) -> None:
    dest = root / "data" / "random_majestic.csv"
    if dest.exists() and not force:
        print(f"{dest} already exists (it ships with the project). Add --force to draw a new one (it is replaced).")
        return
    exclude = set()
    main_ds = root / "data" / "domains.csv"
    if main_ds.exists():
        with open(main_ds, encoding="utf-8", newline="") as f:
            exclude = {r["clean_domain"].strip().lower() for r in csv.DictReader(f)}
    majestic, day = download(snapshot)
    print(f"  {len(majestic):,} domains. Picking {size} plain .com domains"
          + (" that resolve in DNS (checking as it goes) ..." if resolving_only else " ..."))
    rows, st = build(majestic, exclude, size, seed, resolving_only, day=day)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, restval="")
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {dest}: {st['sample']} domains (plain .com in the list: {st['plain_com']:,}; "
          + (f"DNS-checked {st['dns_checked']}, {st['resolving_share']}% resolved)" if resolving_only else "no DNS check)"))
    print("Next: a run named e.g. 'random' with dataset random_majestic.csv. Source: Majestic Million, CC BY 3.0 "
          "- keep the attribution if you publish the file.")
