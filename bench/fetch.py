"""Stage 1: call every provider for every row and save the raw responses.

* Every response is written to runs/<run>/raw/<provider>/<row_id>.json before
  anything else happens, so a crash never loses paid-for data.
* Rows that already have a found / not_found result are skipped, which makes
  the run resumable and guarantees no domain is paid for twice.
* Providers run at the same time (same time window), each with its own rate
  limit, concurrency and retry policy.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .providers.base import ERROR, FOUND, HALT, NOT_FOUND, RETRY, Provider

FINAL = (FOUND, NOT_FOUND)


# ---------------------------------------------------------------- storage helpers
def raw_path(run_dir: Path, provider: str, row_id: str) -> Path:
    return run_dir / "raw" / provider / f"{row_id}.json"


def load_record(run_dir: Path, provider: str, row_id: str) -> dict | None:
    p = raw_path(run_dir, provider, row_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_record(run_dir: Path, record: dict) -> None:
    p = raw_path(run_dir, record["provider"], record["row_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)  # atomic: a half-written file can never exist


# ---------------------------------------------------------------- rate limiting
class RateLimiter:
    """Spaces request *starts* at least 60/rpm seconds apart."""

    def __init__(self, rpm: float):
        self.interval = 60.0 / rpm if rpm and rpm > 0 else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = self._next - now
            if delay > 0:
                await asyncio.sleep(delay)
            self._next = max(now, self._next) + self.interval


def _backoff(attempt: int, resp: httpx.Response | None) -> float:
    if resp is not None:
        ra = resp.headers.get("retry-after")
        if ra and ra.replace(".", "", 1).isdigit():
            return min(float(ra), 120.0)
    return min(2 ** attempt + random.random(), 60.0)


def _parse_body(resp: httpx.Response) -> Any:
    if not resp.content:
        return None
    try:
        return resp.json()
    except (json.JSONDecodeError, ValueError):
        return {"_non_json_body": resp.text[:2000]}


# ---------------------------------------------------------------- core
def _safe_params(params: dict) -> dict:
    """Request parameters as saved with each response (never a key or token)."""
    return {k: ("***" if any(w in k.lower() for w in ("key", "token", "secret", "auth")) else v)
            for k, v in (params or {}).items()}


def _archive(run_dir: Path, provider: str, row_id: str) -> None:
    """Keep the previous answer when a row is fetched again (--refetch)."""
    p = raw_path(run_dir, provider, row_id)
    if p.exists():
        dest = run_dir / "raw_previous" / provider / f"{row_id}.json"
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(p, dest)


async def fetch_provider(provider: Provider, rows: list[dict], run_dir: Path, input_column: str,
                         retry_errors: bool = True, max_found: int | None = None,
                         transport: httpx.AsyncBaseTransport | None = None,
                         progress_every: int = 25, refetch: bool = False) -> dict:
    s = provider.settings
    limiter = RateLimiter(s["requests_per_minute"])
    sem = asyncio.Semaphore(max(1, int(s["concurrency"])))
    state = {"halt_reason": None, "called": 0, "skipped": 0, "warm": False,
             FOUND: 0, NOT_FOUND: 0, ERROR: 0}

    # resume: what do we already have?
    todo = []
    found_so_far = 0
    requests_so_far = 0      # responses received earlier (every one of them may have cost money)
    for r in rows:
        rec = load_record(run_dir, provider.name, r["row_id"])
        if rec and rec.get("http_status") is not None:
            requests_so_far += 1
        if rec and rec.get("status") == FOUND:
            found_so_far += 1
        if rec and refetch and provider.needs_refetch(rec):
            todo.append(r)
            if rec.get("status") == FOUND:
                found_so_far -= 1        # its new answer is counted again below
        elif rec and (rec.get("status") in FINAL or (rec.get("status") == ERROR and not retry_errors)):
            state["skipped"] += 1
        else:
            todo.append(r)
    state["found_total"] = found_so_far
    state["requests_total"] = requests_so_far
    max_requests = s.get("max_requests")

    async with httpx.AsyncClient(timeout=s["timeout_s"], transport=transport,
                                 follow_redirects=True) as client:

        async def one(row: dict) -> None:
            async with sem:
                if state["halt_reason"]:
                    return
                if max_found is not None and state["found_total"] >= max_found:
                    state["halt_reason"] = f"budget reached (max_found={max_found})"
                    return
                if max_requests is not None and state["requests_total"] >= max_requests:
                    state["halt_reason"] = f"budget reached (max_requests={max_requests})"
                    return
                value = str(row.get(input_column, ""))  # sent exactly as in the dataset
                req = provider.build_request(value)
                attempts, total_start = 0, None
                resp, body, http_status, err, elapsed_ms = None, None, None, None, None
                while True:
                    attempts += 1
                    await limiter.wait()
                    t0 = time.perf_counter()
                    if total_start is None:
                        total_start = t0  # excludes the rate-limiter wait before the first try
                    try:
                        resp = await client.request(req.method, req.url, params=req.params,
                                                    headers=req.headers, json=req.json)
                        elapsed_ms = (time.perf_counter() - t0) * 1000
                        http_status, body, err = resp.status_code, _parse_body(resp), None
                        outcome = provider.classify(http_status, body)
                    except (httpx.TimeoutException, httpx.TransportError) as e:
                        elapsed_ms = (time.perf_counter() - t0) * 1000
                        resp, http_status, body = None, None, None
                        err = f"{type(e).__name__}: {e}".replace(provider.api_key or "\0", "***")
                        outcome = RETRY
                    if outcome == RETRY and attempts <= s["max_retries"]:
                        await asyncio.sleep(_backoff(attempts, resp))
                        continue
                    break

                if outcome == RETRY:
                    outcome, err = ERROR, err or f"gave up after {attempts} attempts (HTTP {http_status})"
                if outcome == HALT:
                    state["halt_reason"] = f"HTTP {http_status}: {str(body)[:300]}"
                    outcome, err = ERROR, f"halted: HTTP {http_status}"

                record = {
                    "row_id": row["row_id"],
                    "provider": provider.name,
                    "input_sent": value,
                    "request_params": _safe_params(req.params),
                    "status": outcome,
                    "http_status": http_status,
                    "latency_ms": round(elapsed_ms, 1) if elapsed_ms is not None else None,
                    "total_ms": round((time.perf_counter() - total_start) * 1000, 1),
                    "attempts": attempts,
                    # first request of a session also pays the TLS handshake -> excluded from latency stats
                    "cold": not state["warm"],
                    "error": err,
                    "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "body": body,
                }
                if refetch:
                    _archive(run_dir, provider.name, row["row_id"])
                save_record(run_dir, record)
                if http_status is not None:
                    state["requests_total"] += 1
                state["warm"] = True
                state["called"] += 1
                state[outcome] += 1
                if outcome == FOUND:
                    state["found_total"] += 1
                if state["called"] % progress_every == 0:
                    print(f"  [{provider.name}] {state['called']}/{len(todo)} called "
                          f"(found {state[FOUND]}, not found {state[NOT_FOUND]}, errors {state[ERROR]})",
                          flush=True)

        await asyncio.gather(*(one(r) for r in todo))
    state["todo"] = len(todo)
    return state


def order_rows(rows: list[dict], seed: int = 1234) -> list[dict]:
    """Hand-check rows first, then the rest in a fixed random order.

    If a provider runs out of credits part-way, the rows it did process are
    still a random mix of segments instead of 'all large companies, no messy ones'.
    """
    rng = random.Random(seed)
    first = [r for r in rows if r["hand_check"]]
    rest = [r for r in rows if not r["hand_check"]]
    rng.shuffle(first)
    rng.shuffle(rest)
    return first + rest


async def fetch_all(providers: list[Provider], rows: list[dict], run_dir: Path, cfg: dict,
                    retry_errors: bool = True, transport=None, refetch: list[str] | None = None) -> dict:
    rows = order_rows(rows, cfg.get("order_seed", 1234))
    refetch = refetch or []
    tasks = [fetch_provider(p, rows, run_dir, cfg["input_column"], retry_errors,
                            (cfg["providers"].get(p.name) or {}).get("max_found"),
                            transport=transport, refetch=p.name in refetch) for p in providers]
    results = await asyncio.gather(*tasks)
    return {p.name: r for p, r in zip(providers, results)}


def plan(providers: list[Provider], rows: list[dict], run_dir: Path, cfg: dict,
         refetch: list[str] | None = None, retry_errors: bool = True) -> list[dict]:
    """What a fetch would do, per provider, without calling anything: rows still to request and
    the most it could cost (a company found costs credits; Exa charges every request)."""
    refetch = refetch or []
    out = []
    for p in providers:
        todo = saved = 0
        for r in rows:
            rec = load_record(run_dir, p.name, r["row_id"])
            if rec and p.name in refetch and p.needs_refetch(rec):
                todo += 1
            elif rec and (rec.get("status") in FINAL or (rec.get("status") == ERROR and not retry_errors)):
                saved += 1
            else:
                todo += 1
        s = p.settings
        per = 1 + len(getattr(p, "expand", []) or []) if p.name == "companyenrich" else 1
        usd_credit = (cfg.get("providers", {}).get(p.name) or {}).get("usd_per_credit")
        if getattr(p, "cost_basis", "found") == "request":
            cost = f"up to {todo} requests (~${todo * 0.012:.2f}, charged found or not)"
        else:
            cr = todo * per
            cost = f"up to {cr} credits" + (f" (~${cr * float(usd_credit):.2f} at list price)" if usd_credit else "") \
                + (" - only companies found are charged" if todo else "")
        mins = todo / s["requests_per_minute"] if s.get("requests_per_minute") else 0
        out.append({"provider": p.name, "to_request": todo, "already_saved": saved,
                    "max_cost": cost if todo else "nothing", "minutes": round(mins, 1)})
    return out
