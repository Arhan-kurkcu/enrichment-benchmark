"""Stage 2: turn saved raw responses into a flat table and compute the metrics.

Nothing here calls an API, so it can be re-run as often as you like for free
(e.g. after fixing a field mapping in an adapter).
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .domain_utils import clean_domain
from .fetch import load_record
from .providers import REGISTRY
from .providers.base import ERROR, FOUND, NOT_FOUND
from .schema import DEPTH_FIELDS, FIELDS, as_text, first_of, is_empty

# Headcount fields whose original text (e.g. "1K-5K", 1401) is kept next to the size bucket
RAW_KEEP = ["employees_exact", "employees_range", "employees_alt"]
from .stats import wilson_ci

SEGMENTS_ALL = "ALL"


# ---------------------------------------------------------------- normalize
def build_normalized(rows: list[dict], provider_names: list[str], run_dir: Path,
                     provider_settings: dict | None = None) -> pd.DataFrame:
    """provider_settings = the providers block of config.yaml, so mapping choices made there
    (e.g. companyenrich.headcount) are applied when the saved responses are read."""
    records = []
    provider_settings = provider_settings or {}
    for name in provider_names:
        adapter = REGISTRY[name]("", provider_settings.get(name) or {})
        for r in rows:
            rec = load_record(run_dir, name, r["row_id"])
            base = {
                "row_id": r["row_id"], "segment": r["segment"], "hand_check": r["hand_check"],
                "company_name": r["company_name"], "input_value": r["input_value"],
                "clean_domain": r["clean_domain"], "provider": name,
            }
            if rec is None:
                records.append({**base, "status": "not_attempted"})
                continue
            row = {**base, "status": rec["status"], "http_status": rec.get("http_status"),
                   "latency_ms": rec.get("latency_ms"), "total_ms": rec.get("total_ms"),
                   "attempts": rec.get("attempts"), "error": rec.get("error"),
                   "cold": rec.get("cold"), "fetched_at": rec.get("fetched_at")}
            if rec["status"] == FOUND:
                try:
                    row.update(adapter.normalize(rec.get("body")))
                    obj = adapter.company_obj(rec.get("body"))
                    for f in RAW_KEEP:
                        raw = first_of(obj, adapter.FIELD_MAP.get(f, []))
                        if not is_empty(raw):
                            row[f"x_raw_{f}"] = as_text(raw)
                except Exception as e:  # a mapping bug must not kill the whole analysis
                    row["error"] = f"normalize failed: {e}"
            if rec.get("body") is not None:
                try:
                    row.update({k: v for k, v in adapter.extras(rec.get("body")).items() if v is not None})
                except Exception:  # extras are nice-to-have only
                    pass
                returned = clean_domain(row.get("domain") or "")
                row["domain_match"] = (returned == r["clean_domain"]) if returned else None
            try:
                row["x_credits"] = adapter.credits(rec)
                if rec["status"] == FOUND:
                    row.update({f"d_{k}": v for k, v in adapter.depth(rec.get("body")).items()})
            except Exception:  # depth / credits are report extras
                pass
            records.append(row)
    df = pd.DataFrame(records)
    for col in FIELDS + ["domain_match", "http_status", "latency_ms", "total_ms", "attempts", "error",
                         "cold", "fetched_at"]:
        if col not in df.columns:
            df[col] = None
    # Results saved before the 'cold' flag existed: treat each provider's earliest request as cold.
    df["cold"] = df["cold"].astype(object)
    legacy = df["cold"].isna() & df["fetched_at"].notna()
    if legacy.any():
        first = df[df["fetched_at"].notna()].groupby("provider")["fetched_at"].transform("min")
        df.loc[legacy, "cold"] = (df.loc[legacy, "fetched_at"] == first[legacy]).astype(object)
    front = ["row_id", "segment", "hand_check", "company_name", "input_value", "clean_domain",
             "provider", "status", "http_status", "latency_ms", "total_ms", "attempts", "cold", "domain_match"]
    extras = sorted(c for c in df.columns if c.startswith("x_"))
    depth = [f"d_{f}" for _, f in DEPTH_FIELDS if f"d_{f}" in df.columns]
    return df[front + FIELDS + ["error", "fetched_at"] + extras + depth]


# ---------------------------------------------------------------- metrics
def _attempted_everywhere(df: pd.DataFrame) -> set:
    """Row ids every provider has a result for - the fair comparison set."""
    ok = df[df["status"].isin([FOUND, NOT_FOUND, ERROR])]
    counts = ok.groupby("row_id")["provider"].nunique()
    return set(counts[counts == df["provider"].nunique()].index)

def _blanks(frame: "pd.DataFrame") -> "pd.DataFrame":
    """Empty cells as "" for display, without pandas' object-downcasting warning."""
    return frame.astype(object).where(frame.notna(), "")



USABLE_FIELDS = ["employees_range", "industry", "country", "linkedin_url", "founded_year"]
USABLE_MIN = 3


def _usable(p: pd.DataFrame, fields: list[str], min_filled: int) -> pd.Series:
    """A found record is 'usable' when at least min_filled of the core fields are filled."""
    filled = sum(p[f].map(lambda v: not is_empty(v)).astype(int) for f in fields)
    return (p["status"] == FOUND) & (filled >= min_filled)


def coverage_table(df: pd.DataFrame, usable_fields: list[str] = USABLE_FIELDS,
                   usable_min: int = USABLE_MIN) -> pd.DataFrame:
    out = []
    for seg, part in [(SEGMENTS_ALL, df)] + list(df.groupby("segment")):
        for prov, p in part.groupby("provider"):
            n = len(p)
            found = int((p["status"] == FOUND).sum())
            nf = int((p["status"] == NOT_FOUND).sum())
            err = int((p["status"] == ERROR).sum())
            mism = int((p["domain_match"] == False).sum())  # noqa: E712
            usable = int(_usable(p, usable_fields, usable_min).sum())
            out.append({
                "segment": seg, "provider": prov, "rows": n, "found": found, "not_found": nf,
                "errors": err, "coverage_pct": round(100 * found / n, 1) if n else None,
                "coverage_ci95": "{}-{}".format(*wilson_ci(found, n)) if n else None,
                "coverage_excl_errors_pct": round(100 * found / (found + nf), 1) if found + nf else None,
                # found, but the record belongs to a different domain (e.g. a dead site now redirecting elsewhere)
                "found_with_other_domain": mism,
                # found AND has at least usable_min of the core fields - filters out near-empty records
                "usable": usable,
                "usable_coverage_pct": round(100 * usable / n, 1) if n else None,
            })
    return pd.DataFrame(out)


def latency_table(df: pd.DataFrame) -> pd.DataFrame:
    out = []
    timed = df[df["latency_ms"].notna() & df["status"].isin([FOUND, NOT_FOUND]) & (df["cold"] != True)]  # noqa: E712
    for prov, p in timed.groupby("provider"):
        for label, sub in [("all", p), ("found", p[p.status == FOUND]), ("not_found", p[p.status == NOT_FOUND])]:
            s = sub["latency_ms"].astype(float)
            if s.empty:
                continue
            out.append({
                "provider": prov, "responses": label, "n": len(s),
                "mean_ms": round(s.mean(), 1), "p50_ms": round(s.quantile(.5), 1),
                "p90_ms": round(s.quantile(.9), 1), "p95_ms": round(s.quantile(.95), 1),
                "min_ms": round(s.min(), 1), "max_ms": round(s.max(), 1),
                "retried_requests": int((sub["attempts"] > 1).sum()),
            })
    return pd.DataFrame(out)


def offered(provider: str, field: str) -> bool:
    """Does this provider's API have the field at all? (a size bucket can come from an exact count)"""
    cls = REGISTRY.get(provider)
    if cls is None:
        return True
    fmap = cls("", {}).FIELD_MAP
    return bool(fmap.get(field) or (field == "employees_range" and fmap.get("employees_exact")))


def fill_rate_table(df: pd.DataFrame, fields: list[str]) -> pd.DataFrame:
    out = []
    for prov, p in df.groupby("provider"):
        found = p[p.status == FOUND]
        for f in fields:
            if not offered(prov, f):
                out.append({"provider": prov, "field": f, "filled": None, "found_rows": len(found),
                            "all_rows": len(p), "fill_rate_of_found_pct": "n/a", "fill_rate_of_all_pct": "n/a"})
                continue
            filled = int(found[f].map(lambda v: not is_empty(v)).sum()) if len(found) else 0
            out.append({
                "provider": prov, "field": f, "filled": filled, "found_rows": len(found), "all_rows": len(p),
                "fill_rate_of_found_pct": round(100 * filled / len(found), 1) if len(found) else None,
                "fill_rate_of_all_pct": round(100 * filled / len(p), 1) if len(p) else None,
            })
    return pd.DataFrame(out)


def overlap_table(df: pd.DataFrame) -> pd.DataFrame:
    found = df[df.status == FOUND].groupby("row_id")["provider"].apply(set)
    n_prov = df["provider"].nunique()
    out = []
    for prov in sorted(df["provider"].unique()):
        mine = found[found.map(lambda s: prov in s)]
        out.append({
            "provider": prov,
            "found": len(mine),
            "only_this_provider": int(mine.map(len).eq(1).sum()),
            "found_by_all_providers": int(mine.map(len).eq(n_prov).sum()),
        })
    return pd.DataFrame(out)


def missed_by_all(df: pd.DataFrame) -> int:
    return len(set(df["row_id"]) - set(df.loc[df.status == FOUND, "row_id"]))


def run_analysis(df: pd.DataFrame, out_dir: Path, fields: list[str], common_only: bool = True,
                 usable_fields: list[str] = USABLE_FIELDS, usable_min: int = USABLE_MIN) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    total_rows = df["row_id"].nunique()
    if common_only:
        common = _attempted_everywhere(df)
        df = df[df["row_id"].isin(common)]
    else:
        df = df[df["status"] != "not_attempted"]

    tables = {
        "coverage": coverage_table(df, usable_fields, usable_min),
        "latency": latency_table(df),
        "fill_rate": fill_rate_table(df, fields),
        "overlap": overlap_table(df),
    }
    for name, t in tables.items():
        t.to_csv(out_dir / f"{name}.csv", index=False, encoding="utf-8-sig")

    lines = [
        "# Benchmark summary", "",
        f"Rows compared: **{df['row_id'].nunique()}** of {total_rows}"
        + (" (only rows every provider has a result for)" if common_only else ""), "",
        "## Coverage (all segments)", "",
        _md(tables["coverage"][tables["coverage"].segment == SEGMENTS_ALL].drop(columns="segment")), "",
        "## Coverage by segment (coverage %)", "",
        _md(tables["coverage"][tables["coverage"].segment != SEGMENTS_ALL]
            .pivot(index="segment", columns="provider", values="coverage_pct").reset_index()), "",
        f"_usable = found with at least {usable_min} of: {', '.join(usable_fields)}_", "",
        "## Response time (found + not found responses, first request of each run excluded)", "",
        _md(tables["latency"][tables["latency"].responses == "all"].drop(columns="responses")), "",
        "## Fill rate (% of found records with the field filled)", "",
        _md(tables["fill_rate"].pivot(index="field", columns="provider",
                                      values="fill_rate_of_found_pct").reindex(fields).reset_index()), "",
        "## Overlap", "",
        _md(tables["overlap"]), "",
        f"Companies no provider found: **{missed_by_all(df)}**", "",
    ]
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    return tables


def _md(t: pd.DataFrame) -> str:
    if t is None or t.empty:
        return "_no data_"
    t = _blanks(t)
    cols = [str(c) for c in t.columns]
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    rows += ["| " + " | ".join(str(v) for v in r) + " |" for r in t.itertuples(index=False)]
    return "\n".join(rows)
