"""Optional: check every dataset domain - does it resolve, does the website answer, where does it redirect?

Useful context for the 'defunct' segment (dead site vs. redirect to an acquirer)
and to catch typos in the curated lists. Costs no API credits.
"""
from __future__ import annotations

import asyncio
import csv
import socket
from pathlib import Path

import httpx

from .domain_utils import clean_domain


async def _check(client: httpx.AsyncClient, sem: asyncio.Semaphore, domain: str) -> dict:
    async with sem:
        out = {"clean_domain": domain, "dns_ok": False, "http_status": "", "final_domain": "",
               "redirected_elsewhere": "", "live_status": "dead"}
        try:
            await asyncio.get_running_loop().getaddrinfo(domain, 443)
            out["dns_ok"] = True
        except socket.gaierror:
            return out
        for scheme in ("https", "http"):
            try:
                r = await client.get(f"{scheme}://{domain}", follow_redirects=True)
                final = clean_domain(str(r.url))
                out.update(http_status=r.status_code, final_domain=final,
                           redirected_elsewhere=final != domain)
                out["live_status"] = ("redirects" if final != domain else "live") if r.status_code < 500 else "server_error"
                return out
            except httpx.HTTPError:
                continue
        out["live_status"] = "no_http_response"
        return out


async def validate(rows: list[dict], out_path: Path, concurrency: int = 20) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)
    headers = {"User-Agent": "Mozilla/5.0 (benchmark domain check)"}
    async with httpx.AsyncClient(timeout=15, headers=headers) as client:
        results = await asyncio.gather(*(_check(client, sem, r["clean_domain"]) for r in rows))
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    return results


def tag_segments(dataset_path: Path, results: list[dict]) -> int:
    """Set segment = resolves / no_dns from a DNS check (used for the random-domain dataset)."""
    ok = {r["clean_domain"]: bool(r["dns_ok"]) for r in results}
    with open(dataset_path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        cols, rows = reader.fieldnames, list(reader)
    for r in rows:
        r["segment"] = "resolves" if ok.get(r["clean_domain"]) else "no_dns"
    with open(dataset_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    return len(rows)
