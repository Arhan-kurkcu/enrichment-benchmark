"""Stage 4: the extended report - everything that makes the numbers defensible.

Runs after the basic tables (analyze.run_analysis) on the same rows, with no API calls:

  verified coverage   found records checked against the "Other domain" verdicts: a record that
                      belongs to a different company is not counted; a record of the company's
                      acquirer counts as found but is listed separately ("company was acquired").
  paired tests        is a coverage difference real? (exact McNemar on the same domains)
  latency ranges      95% bootstrap range for each median response time
  cost                what was charged and the cost per usable record
  freshness           how old each provider's record was when we fetched it
  depth / status      filled fields per record; does the record say the company closed / was acquired
  confidence check    Exa's own confidence level vs. hand-checked accuracy
  ranking             overall score from the measured metrics, weights shown, plus an
                      equal-weights check
  charts + report     PNG charts, methodology.md, manifest.json and a single report.html
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import platform
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .analyze import _md, _usable
from .providers import REGISTRY
from .providers.base import ERROR, FOUND, NOT_FOUND
from .schema import is_empty
from .stats import bootstrap_median_ci, mcnemar_exact, significance_label, wilson_ci

COUNTS_AS_FOUND = {"same_company", "acquirer", "subsidiary_or_country_site", "unchecked"}
CORE_FIELDS = ["employees_range", "industry", "country", "linkedin_url", "founded_year"]
DEFAULT_WEIGHTS = {"coverage": 0.35, "accuracy": 0.35, "fill_rate": 0.20, "speed": 0.10}
STATUS_WORDS = re.compile(
    r"\b(?:defunct|shut ?down|shutdown|shuttered|inactive|ceased|no longer (?:operat|activ|in business)|"
    r"wound down|closed (?:down|in|its)|acquired|acqui-?hired?|merged (?:with|into)|now part of|"
    r"was a |formerly)\b", re.I)

# Fixed provider colours (validated categorical palette, slot order) - a provider keeps its
# colour in every chart, whatever subset is shown.
PROVIDER_COLORS = {
    "companyenrich": "#257de0", "thecompaniesapi": "#f47230", "exa": "#00b894",
    "peopledatalabs": "#f2a600", "coresignal": "#ee7fac",
}
EXTRA_COLORS = ["#008a17", "#6a4ce2", "#ec4647"]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"

def _blanks(frame: "pd.DataFrame") -> "pd.DataFrame":
    """Empty cells as "" for display, without pandas' object-downcasting warning."""
    return frame.astype(object).where(frame.notna(), "")



def color_for(provider: str, order: list[str]) -> str:
    if provider in PROVIDER_COLORS:
        return PROVIDER_COLORS[provider]
    unknown = [p for p in order if p not in PROVIDER_COLORS]
    return EXTRA_COLORS[unknown.index(provider) % len(EXTRA_COLORS)]


# ================================================================= inputs
def load_mismatch_verdicts(run_dir: Path, out_dir: Path | None = None) -> pd.DataFrame:
    """Other-website verdicts: written by review-import (domain_mismatch_detail.csv); an old
    Excel review sheet is read only when there is nothing newer."""
    cols = ["row_id", "provider", "mismatch_verdict"]
    for folder in [out_dir, run_dir / "results"]:
        csv = folder / "domain_mismatch_detail.csv" if folder is not None else None
        if csv is not None and csv.exists() and (run_dir / "review" / "review.json").exists():
            o = pd.read_csv(csv, encoding="utf-8-sig")
            o["mismatch_verdict"] = o["mismatch_verdict"].fillna("unchecked").astype(str).str.lower()
            return o[cols]
    sheet = run_dir / "review" / "review_sheet.xlsx"
    if sheet.exists():
        try:
            o = pd.read_excel(sheet, sheet_name="Other domain")
            if {"row_id", "provider"}.issubset(o.columns):
                o["mismatch_verdict"] = (o.get("mismatch_verdict").fillna("unchecked")
                                         .astype(str).str.strip().str.lower())
                return o[cols]
        except (ValueError, KeyError, OSError):
            pass
    csv = run_dir / "results" / "domain_mismatch_detail.csv"
    if csv.exists():
        o = pd.read_csv(csv, encoding="utf-8-sig")
        o["mismatch_verdict"] = o["mismatch_verdict"].fillna("unchecked").str.lower()
        return o[cols]
    return pd.DataFrame(columns=cols)


def load_accuracy(run_dir: Path, out_dir: Path | None = None) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
    res = out_dir if out_dir is not None and (out_dir / "accuracy.csv").exists() else run_dir / "results"
    acc = res / "accuracy.csv"
    det = res / "accuracy_detail.csv"
    a = pd.read_csv(acc, encoding="utf-8-sig") if acc.exists() else None
    d = pd.read_csv(det, encoding="utf-8-sig") if det.exists() else None
    if a is not None and a.get("correct") is not None and (a["correct"] + a["wrong"]).sum() == 0:
        a = None   # sheet imported but nothing filled in yet
    return a, d


def load_success(run_dir: Path, out_dir: Path | None = None) -> pd.DataFrame | None:
    for folder in [out_dir, run_dir / "results"]:
        f = folder / "success.csv" if folder is not None else None
        if f is not None and f.exists() and f.stat().st_size > 5:
            t = pd.read_csv(f, encoding="utf-8-sig")
            return t if len(t) else None
    return None


# ================================================================= tables
def _name_tokens(s) -> set[str]:
    from .review import _company_name
    return set(_company_name(s).split()) if isinstance(s, str) and s.strip() else set()


def _name_score(returned, candidates: list[str]) -> int:
    """2 = same name, 1 = one name's words all inside the other's, 0 = different."""
    from .review import _company_name
    r = _company_name(returned) if isinstance(returned, str) else ""
    best = 0
    for c in candidates:
        cn = _company_name(c)
        if not r or not cn:
            continue
        if r == cn:
            return 2
        a, b = set(r.split()), set(cn.split())
        if (a <= b or b <= a) and len(min(r, cn, key=len)) >= 3:
            best = 1
    return best


def identity_table(df: pd.DataFrame, dataset_path: Path) -> pd.DataFrame:
    """Subsidiary and rebrand segments: did the provider describe the company asked about,
    its parent company, or (for a rebrand) the company under its OLD name?"""
    try:
        ds = pd.read_csv(dataset_path, encoding="utf-8", dtype=str).fillna("").set_index("row_id")
    except (OSError, ValueError):
        return pd.DataFrame()
    if "parent_names" not in ds.columns and "old_names" not in ds.columns:
        return pd.DataFrame()
    from .domain_utils import clean_domain
    rows = []
    for (seg, prov), g in df[df.segment.isin(["subsidiary", "rebrand"])].groupby(["segment", "provider"]):
        own = other_co = other = 0
        found = g[g.status == FOUND]
        for _, r in found.iterrows():
            meta = ds.loc[r.row_id] if r.row_id in ds.index else {}
            alt_col, alt_dom = ("parent_names", "parent_domains") if seg == "subsidiary" else ("old_names", "old_domains")
            alt = [x for x in str(meta.get(alt_col, "")).split(";") if x]
            alt_d = {x for x in str(meta.get(alt_dom, "")).split(";") if x}
            names = [x for x in [str(meta.get("company_name", ""))] if x]
            s_own, s_alt = _name_score(r.get("name"), names), _name_score(r.get("name"), alt)
            if clean_domain(str(r.get("domain") or "")) in alt_d:
                s_alt = max(s_alt, 2)
            if s_alt > s_own:
                other_co += 1
            elif s_own > 0:
                own += 1
            else:
                other += 1
        n = len(found)
        pct = lambda k: round(100 * k / n, 1) if n else None  # noqa: E731
        label = "parent" if seg == "subsidiary" else "old_name"
        rows.append({"segment": seg, "provider": prov, "asked": len(g), "found": n,
                     "named_the_company_pct": pct(own), f"named_{label}_pct": pct(other_co),
                     "other_name_pct": pct(other)})
    t = pd.DataFrame(rows)
    return t if t.empty else _blanks(t)


def depth_table(df: pd.DataFrame) -> pd.DataFrame:
    """CompanyEnrich's 27-field data-depth method: fields present per returned profile, and each
    category's coverage as a share of ALL domains asked (so not-found counts as empty)."""
    from .schema import DEPTH_FIELDS
    cols = [f"d_{f}" for _, f in DEPTH_FIELDS]
    if not any(c in df.columns for c in cols):
        return pd.DataFrame()
    cats = {}
    for cat, f in DEPTH_FIELDS:
        cats.setdefault(cat, []).append(f"d_{f}")
    rows = []
    for prov, g in df.groupby("provider"):
        asked = int(g.status.isin([FOUND, NOT_FOUND, ERROR]).sum())
        f = g[g.status == FOUND]
        have = [c for c in cols if c in f.columns]
        if not have or f[have].isna().all().all():
            continue
        per = f.reindex(columns=cols).fillna(0).astype(float).sum(axis=1)
        row = {"provider": prov, "asked": asked, "found": len(f),
               "avg_fields_per_profile": round(per.mean(), 1) if len(f) else None,
               "median_fields_per_profile": float(per.median()) if len(f) else None,
               "fields_per_domain_asked": round(per.sum() / asked, 1) if asked else None}
        for cat, cc in cats.items():
            v = f.reindex(columns=cc).fillna(0).astype(float)
            row[f"{cat}_pct"] = round(100 * v.values.sum() / (asked * len(cc)), 1) if asked else None
        rows.append(row)
    return pd.DataFrame(rows).sort_values("avg_fields_per_profile", ascending=False)


def outcome_table(df: pd.DataFrame, verdicts: pd.DataFrame) -> pd.DataFrame:
    """Every row of every provider sorted into exactly one outcome."""
    v = verdicts.set_index(["row_id", "provider"])["mismatch_verdict"].to_dict() if len(verdicts) else {}
    out = []
    for prov, p in df.groupby("provider"):
        n = len(p)
        counts = dict.fromkeys(["found_same_domain", "same_company", "acquirer",
                                "subsidiary_or_country_site", "wrong_company", "unchecked",
                                "not_found", "error"], 0)
        for r in p.itertuples(index=False):
            if r.status == FOUND:
                if r.domain_match is False:
                    verdict = v.get((r.row_id, prov), "unchecked")
                    counts[verdict if verdict in counts else "unchecked"] += 1
                else:
                    counts["found_same_domain"] += 1
            elif r.status == NOT_FOUND:
                counts["not_found"] += 1
            elif r.status == ERROR:
                counts["error"] += 1
        found = n - counts["not_found"] - counts["error"]
        verified = found - counts["wrong_company"]
        lo, hi = wilson_ci(verified, n)
        out.append({"provider": prov, "rows": n, "found": found, **counts,
                    "verified_found": verified,
                    "verified_coverage_pct": round(100 * verified / n, 1) if n else None,
                    "verified_ci95": f"{lo}-{hi}" if n else None,
                    # strict view: only records of the original company itself
                    "original_company_pct": round(100 * (verified - counts["acquirer"]) / n, 1) if n else None})
    return pd.DataFrame(out)


def paired_tests(df: pd.DataFrame, verdicts: pd.DataFrame, reference: str) -> pd.DataFrame:
    """Reference provider vs each other one on the same domains (verified found)."""
    wrong = set(map(tuple, verdicts.loc[verdicts.mismatch_verdict == "wrong_company",
                                        ["row_id", "provider"]].values)) if len(verdicts) else set()
    ok = df.assign(hit=[(s == FOUND and (r, p) not in wrong)
                        for s, r, p in zip(df.status, df.row_id, df.provider)])
    wide = ok.pivot_table(index="row_id", columns="provider", values="hit", aggfunc="first")
    if reference not in wide.columns:
        return pd.DataFrame()
    out = []
    for other in [c for c in wide.columns if c != reference]:
        both = wide[[reference, other]].dropna().astype(bool)
        a, b = both[reference], both[other]
        only_ref, only_other = int((a & ~b).sum()), int((~a & b).sum())
        p = mcnemar_exact(only_ref, only_other)
        out.append({"comparison": f"{reference} vs {other}", "domains": len(both),
                    "both_found": int((a & b).sum()), f"only_{reference}": only_ref,
                    "only_other": only_other, "neither": int((~a & ~b).sum()),
                    "p_value": None if p is None else round(p, 4), "result": significance_label(p)})
    return pd.DataFrame(out)


def latency_ci_table(df: pd.DataFrame) -> pd.DataFrame:
    timed = df[df["latency_ms"].notna() & df["status"].isin([FOUND, NOT_FOUND]) & (df["cold"] != True)]  # noqa: E712
    out = []
    for prov, p in timed.groupby("provider"):
        s = p["latency_ms"].astype(float)
        lo, hi = bootstrap_median_ci(s.tolist())
        out.append({"provider": prov, "n": len(s), "p50_ms": round(s.median(), 1),
                    "p50_ci95_ms": f"{lo}-{hi}" if lo is not None else None,
                    "p90_ms": round(s.quantile(.9), 1), "p95_ms": round(s.quantile(.95), 1),
                    "share_under_1s_pct": round(100 * (s < 1000).mean(), 1)})
    return pd.DataFrame(out)


def cost_table(df: pd.DataFrame, provider_cfg: dict, usable_fields, usable_min) -> pd.DataFrame:
    """Credits actually used (read from each saved answer: CompanyEnrich expansions add credits) times
    the list price in config.yaml (usd_per_credit), or Exa's own dollar amount per request."""
    out = []
    for prov, p in df.groupby("provider"):
        cls = REGISTRY.get(prov)
        basis = getattr(cls, "cost_basis", "found")
        cfg = provider_cfg.get(prov) or {}
        asked = int(p["status"].isin([FOUND, NOT_FOUND, ERROR]).sum())
        found = int((p.status == FOUND).sum())
        usable = int(_usable(p, usable_fields, usable_min).sum())
        credits = None
        if "x_credits" in p.columns and p["x_credits"].notna().any():
            credits = float(p["x_credits"].fillna(0).sum())
        elif basis == "found":
            credits = float(found)
        usd = None
        if "x_cost_usd" in p.columns and p["x_cost_usd"].notna().any():
            usd = float(p["x_cost_usd"].fillna(0).sum())
        elif cfg.get("usd_per_credit") not in (None, "") and credits is not None:
            usd = credits * float(cfg["usd_per_credit"])
        listed = usd is not None and not ("x_cost_usd" in p.columns and p["x_cost_usd"].notna().any())
        out.append({"provider": prov, "charged_per": basis, "credits_used": credits,
                     "usd_per_credit": cfg.get("usd_per_credit") if listed else "",
                     "usd_total": None if usd is None else round(usd, 2),
                     "usd_per_company_asked": None if usd is None or not asked else round(usd / asked, 4),
                     "usable_records": usable,
                     "usd_per_1000_usable": None if usd is None or not usable else round(1000 * usd / usable, 2)})
    return pd.DataFrame(out)


def freshness_table(df: pd.DataFrame) -> pd.DataFrame:
    if "x_updated_at" not in df.columns:
        return pd.DataFrame()
    f = df[(df.status == FOUND)].copy()
    f["upd"] = pd.to_datetime(f["x_updated_at"], errors="coerce", utc=True)
    f["fet"] = pd.to_datetime(f["fetched_at"], errors="coerce", utc=True)
    out = []
    for prov, p in f.groupby("provider"):
        age = (p["fet"] - p["upd"]).dt.total_seconds() / 86400
        age = age[age.notna()]
        if age.empty:
            continue
        out.append({"provider": prov, "records_with_date": len(age), "found": len(p),
                    "median_age_days": round(age.median(), 1),
                    "updated_within_30d_pct": round(100 * (age <= 30).mean(), 1),
                    "updated_within_1y_pct": round(100 * (age <= 365).mean(), 1),
                    "older_than_1y_pct": round(100 * (age > 365).mean(), 1)})
    return pd.DataFrame(out)


def depth_status_table(df: pd.DataFrame, fields: list[str], verdicts: pd.DataFrame) -> pd.DataFrame:
    acq = verdicts[verdicts.mismatch_verdict == "acquirer"] if len(verdicts) else verdicts
    out = []
    for prov, p in df.groupby("provider"):
        f = p[p.status == FOUND]
        if f.empty:
            continue
        filled = sum(f[c].map(lambda v: not is_empty(v)).astype(int) for c in fields if c in f.columns)
        complete = sum(f[c].map(lambda v: not is_empty(v)).astype(int) for c in CORE_FIELDS) == len(CORE_FIELDS)
        dead = f[f.segment == "defunct"]
        mentions = dead["description"].fillna("").astype(str).str.contains(STATUS_WORDS)
        out.append({"provider": prov, "found": len(f),
                    "avg_fields_filled": round(filled.mean(), 2), "of_fields": len(fields),
                    "complete_core_profile_pct": round(100 * complete.mean(), 1),
                    "defunct_found": len(dead),
                    "defunct_status_mentioned": int(mentions.sum()),
                    "defunct_status_mentioned_pct": round(100 * mentions.mean(), 1) if len(dead) else None,
                    "answered_with_acquirer": int((acq.provider == prov).sum()) if len(acq) else 0})
    return pd.DataFrame(out)


def confidence_table(df: pd.DataFrame, acc_detail: pd.DataFrame | None) -> pd.DataFrame:
    """Provider-reported confidence per field; with hand-check results, accuracy per level."""
    conf_cols = [c for c in df.columns if c.startswith("x_conf_")]
    if not conf_cols:
        return pd.DataFrame()
    rows = []
    long = df[df.status == FOUND].melt(id_vars=["row_id", "provider"], value_vars=conf_cols,
                                       var_name="field", value_name="confidence").dropna()
    long["field"] = long["field"].str.replace("x_conf_", "", regex=False)
    field_to_scored = {"employees_range": "employees"}
    if acc_detail is not None and len(acc_detail):
        long["scored_field"] = long["field"].map(lambda f: field_to_scored.get(f, f))
        long = long.merge(acc_detail[["row_id", "provider", "field", "verdict"]]
                          .rename(columns={"field": "scored_field"}),
                          on=["row_id", "provider", "scored_field"], how="left")
    for (prov, conf), g in long.groupby(["provider", "confidence"]):
        row = {"provider": prov, "confidence": conf, "field_values": len(g)}
        if "verdict" in g:
            c, w = int((g.verdict == "correct").sum()), int((g.verdict == "wrong").sum())
            row.update({"hand_checked": c + w, "correct": c,
                        "accuracy_pct": round(100 * c / (c + w), 1) if c + w else None})
        rows.append(row)
    return pd.DataFrame(rows)


def headcount_table(df: pd.DataFrame, provider_cfg: dict, accuracy: pd.DataFrame | None) -> pd.DataFrame:
    """Every headcount figure each provider returned, one row per figure (all are recorded).

    compared = the figure used for coverage, fill rate and accuracy; the other figures are shown
    with how often they land in the same size bucket as the compared one."""
    from .schema import employees_to_bucket
    out = []
    for prov, p in df.groupby("provider"):
        f = p[p.status == FOUND]
        if f.empty or prov not in REGISTRY:
            continue
        fmap = REGISTRY[prov]("", provider_cfg.get(prov) or {}).FIELD_MAP
        figures = []
        if fmap.get("employees_range"):
            figures.append(("compared", fmap["employees_range"][0], f["employees_range"]))
            if fmap.get("employees_exact"):
                figures.append(("other (exact count)", fmap["employees_exact"][0],
                                f["employees_exact"].map(lambda v: None if is_empty(v) else employees_to_bucket(v))))
        elif fmap.get("employees_exact"):
            figures.append(("compared (exact count)", fmap["employees_exact"][0], f["employees_range"]))
        if fmap.get("employees_alt"):
            figures.append(("other", fmap["employees_alt"][0], f["employees_alt"]))
        main = figures[0][2] if figures else None
        acc = (accuracy[accuracy.provider == prov].set_index("field")["accuracy_pct"]
               if accuracy is not None else None)
        for role, src, vals in figures:
            has = vals.map(lambda v: not is_empty(v))
            row = {"provider": prov, "figure": role, "api_field": src, "found": len(f),
                   "filled_pct": round(100 * has.mean(), 1)}
            if not role.startswith("compared") and main is not None:
                both = has & main.map(lambda v: not is_empty(v))
                row["both_filled"] = int(both.sum())
                row["same_size_bucket_as_compared_pct"] = (
                    round(100 * (vals[both] == main[both]).mean(), 1) if both.any() else None)
            if acc is not None:
                key = "employees" if role.startswith("compared") else ("employees_alt" if role == "other" else None)
                row["accuracy_pct"] = acc.get(key) if key else None
            out.append(row)
    return pd.DataFrame(out)


def _speed_score(p50_ms: float | None) -> float | None:
    """1.0 at <=100 ms, 0.0 at >=10 s, linear in log10 between (fixed scale, not relative)."""
    if p50_ms is None or p50_ms != p50_ms:
        return None
    return max(0.0, min(1.0, 1 - (math.log10(max(p50_ms, 1)) - 2) / 2))


def ranking_table(outcomes, fill, latency, accuracy, weights: dict, core_fields) -> tuple[pd.DataFrame, str]:
    metrics = {}
    for r in outcomes.itertuples(index=False):
        metrics.setdefault(r.provider, {})["coverage"] = r.verified_coverage_pct / 100
    for prov, g in fill[fill.field.isin(core_fields)].groupby("provider"):
        # a core field the provider doesn't offer counts as 0% filled (it can't supply it)
        vals = pd.to_numeric(g["fill_rate_of_found_pct"], errors="coerce").fillna(0)
        metrics.setdefault(prov, {})["fill_rate"] = vals.mean() / 100
    for r in latency.itertuples(index=False):
        metrics.setdefault(r.provider, {})["speed"] = _speed_score(r.p50_ms)
    if accuracy is not None:
        allf = accuracy[accuracy.field == "ALL_FIELDS"]
        for r in allf.itertuples(index=False):
            if r.accuracy_pct == r.accuracy_pct and r.accuracy_pct is not None:
                metrics.setdefault(r.provider, {})["accuracy"] = r.accuracy_pct / 100
    used = {k: float(v) for k, v in weights.items()
            if v and all(metrics[p].get(k) is not None for p in metrics)}
    note = ""
    missing = [k for k in weights if k not in used and weights.get(k)]
    if missing:
        note = (f"Not in the score yet (no data for every provider): {', '.join(missing)}. "
                "The remaining weights were scaled up to add to 100%.")
    total = sum(used.values()) or 1
    equal = 1 / max(len(used), 1)
    rows = []
    for prov, m in metrics.items():
        row = {"provider": prov}
        for k in used:
            row[f"{k}_score"] = round(100 * m[k], 1)
        row["weighted_score"] = round(100 * sum(m[k] * w / total for k, w in used.items()), 1)
        row["equal_weights_score"] = round(100 * sum(m[k] * equal for k in used), 1)
        rows.append(row)
    t = pd.DataFrame(rows).sort_values("weighted_score", ascending=False).reset_index(drop=True)
    t.insert(0, "rank", range(1, len(t) + 1))
    t["rank_equal_weights"] = t["equal_weights_score"].rank(ascending=False, method="min").astype(int)
    weights_txt = ", ".join(f"{k} {100 * w / total:.0f}%" for k, w in used.items())
    same = (t["rank"] == t["rank_equal_weights"]).all()
    note = (f"Weights: {weights_txt}. Equal-weights check: "
            + ("same order - the ranking does not depend on the chosen weights." if same else
               ("the order changes with equal weights (first place: "
                + ", ".join(t.loc[t["rank_equal_weights"] == 1, "provider"]) + "), so the ranking "
                "depends on the chosen weights and the leaders should be read as close.")) + (" " + note if note else ""))
    return t, note


# ================================================================= charts
def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": TEXT2,
        "xtick.color": TEXT2, "ytick.color": TEXT2, "axes.titlecolor": TEXT, "axes.titlesize": 12,
        "axes.titleweight": "bold", "axes.titlelocation": "left", "figure.facecolor": "white",
        "axes.facecolor": "white", "axes.spines.top": False, "axes.spines.right": False,
        "savefig.facecolor": "white", "savefig.dpi": 160,
    })
    return plt


def _hbar_with_ci(ax, labels, values, lows, highs, colors, unit="%"):
    y = list(range(len(labels)))[::-1]
    ax.barh(y, values, height=0.55, color=colors, edgecolor="white", linewidth=2, zorder=2)
    err = [[max(0, v - lo) for v, lo in zip(values, lows)], [max(0, hi - v) for v, hi in zip(values, highs)]]
    ax.errorbar(values, y, xerr=err, fmt="none", ecolor=TEXT2, elinewidth=1.2, capsize=4, zorder=3)
    for yi, v, hi in zip(y, values, highs):
        ax.text(hi + 1.2, yi, f"{v:.1f}{unit}", va="center", color=TEXT, fontsize=10)
    ax.set_yticks(y, labels)
    ax.grid(axis="x", color=GRID, zorder=0)
    ax.tick_params(axis="y", length=0)


def success_chart(out_dir: Path, success: pd.DataFrame, order: list[str]) -> Path:
    """8: success rate per provider with its 95% range, labelled with its tier."""
    plt = _plt()
    sc = success.sort_values(["tier", "success_pct"], ascending=[True, False])
    provs = sc.provider.tolist()
    lo_hi = [tuple(float(x) for x in str(r).split("-")) for r in sc.success_ci95]
    fig, ax = plt.subplots(figsize=(8, 0.65 * len(provs) + 1.8))
    _hbar_with_ci(ax, [f"{p}  (tier {t})" for p, t in zip(provs, sc.tier)], sc.success_pct.tolist(),
                  [a for a, _ in lo_hi], [b for _, b in lo_hi], [color_for(p, order) for p in provs])
    ax.set_xlim(0, 112)
    ax.set_xlabel("success rate (% of reference fields right; blank = wrong), line = 95% range")
    ax.set_title(f"Hand-check success rate - {int(sc.companies.iloc[0])} companies, same tier = tied")
    fig.tight_layout()
    cdir = out_dir / "charts"
    cdir.mkdir(parents=True, exist_ok=True)
    return _save(fig, cdir / "8_success_tiers.png", plt)


def make_charts(out_dir: Path, outcomes: pd.DataFrame, coverage: pd.DataFrame, latency_ci: pd.DataFrame,
                fill: pd.DataFrame, fields: list[str], accuracy: pd.DataFrame | None,
                ranking: pd.DataFrame, order: list[str]) -> list[Path]:
    plt = _plt()
    cdir = out_dir / "charts"
    cdir.mkdir(parents=True, exist_ok=True)
    made = []
    provs = [p for p in order if p in set(outcomes.provider)]
    cols = [color_for(p, order) for p in provs]

    # 1. verified coverage with 95% ranges
    o = outcomes.set_index("provider").loc[provs]
    lo_hi = [tuple(float(x) for x in s.split("-")) for s in o["verified_ci95"]]
    fig, ax = plt.subplots(figsize=(8, 0.65 * len(provs) + 1.6))
    _hbar_with_ci(ax, provs, o["verified_coverage_pct"].tolist(), [a for a, _ in lo_hi],
                  [b for _, b in lo_hi], cols)
    ax.set_xlim(0, 112)
    ax.set_xlabel("verified coverage (% of domains), line = 95% range")
    ax.set_title(f"Verified coverage - {int(o['rows'].iloc[0])} domains")
    fig.tight_layout()
    made.append(_save(fig, cdir / "1_verified_coverage.png", plt))

    # 2. what "found" is made of
    parts = [("found_same_domain", "found, same domain", "#0e3d7e"),
             ("same_company", "same company, other domain", "#6aabf1"),
             ("subsidiary_or_country_site", "subsidiary / country site", "#6a4ce2"),
             ("acquirer", "acquirer (company was acquired)", "#00b894"),
             ("unchecked", "other domain, not checked", "#b0b0b0"),
             ("wrong_company", "wrong company", "#ec4647"),
             ("not_found", "not found", "#e6e6e6"),
             ("error", "input rejected (error)", "#666666")]
    fig, ax = plt.subplots(figsize=(9, 0.6 * len(provs) + 2.2))
    y = list(range(len(provs)))[::-1]
    left = [0.0] * len(provs)
    for key, label, colr in parts:
        vals = [100 * o.loc[p, key] / o.loc[p, "rows"] for p in provs]
        if not any(vals):
            continue
        ax.barh(y, vals, left=left, height=0.55, color=colr, edgecolor="white", linewidth=2, label=label)
        for yi, l, v in zip(y, left, vals):
            if v >= 6:
                ax.text(l + v / 2, yi, f"{v:.0f}%", ha="center", va="center", fontsize=8,
                        color="white" if colr in ("#0e3d7e", "#6a4ce2", "#ec4647", "#666666") else TEXT)
        left = [a + b for a, b in zip(left, vals)]
    ax.set_yticks(y, provs)
    ax.set_xlim(0, 100)
    ax.set_xlabel("% of domains")
    ax.set_title("What each provider's answers were")
    ax.tick_params(axis="y", length=0)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=3, frameon=False, fontsize=8)
    fig.tight_layout()
    made.append(_save(fig, cdir / "2_answer_breakdown.png", plt))

    # 3. coverage by segment
    seg = coverage[coverage.segment != "ALL"].pivot(index="segment", columns="provider", values="coverage_pct")
    seg = seg[[p for p in provs if p in seg.columns]]
    fig, ax = plt.subplots(figsize=(9, 4))
    width = 0.8 / max(len(seg.columns), 1)
    for i, p in enumerate(seg.columns):
        xs = [j + (i - (len(seg.columns) - 1) / 2) * width for j in range(len(seg))]
        ax.bar(xs, seg[p].fillna(0), width=width * 0.9, color=color_for(p, order), label=p,
               edgecolor="white", linewidth=1, zorder=2)
    ax.set_xticks(range(len(seg)), seg.index)
    ax.set_ylim(0, 105)
    ax.set_ylabel("coverage %")
    ax.grid(axis="y", color=GRID, zorder=0)
    ax.set_title("Coverage by segment")
    ax.legend(frameon=False, ncol=len(seg.columns), loc="upper center", bbox_to_anchor=(0.5, -0.1), fontsize=9)
    fig.tight_layout()
    made.append(_save(fig, cdir / "3_coverage_by_segment.png", plt))

    # 4. response time (median with range, p90 marker), log scale
    lat = latency_ci.set_index("provider").reindex(provs).dropna(subset=["p50_ms"])
    if len(lat):
        fig, ax = plt.subplots(figsize=(8, 0.65 * len(lat) + 1.6))
        yy = list(range(len(lat)))[::-1]
        for yi, (p, r) in zip(yy, lat.iterrows()):
            if isinstance(r.p50_ci95_ms, str):
                lo, hi = (float(x) for x in r.p50_ci95_ms.split("-"))
                ax.plot([lo, hi], [yi, yi], color=TEXT2, linewidth=1.2, zorder=2)
            ax.scatter([r.p50_ms], [yi], s=90, color=color_for(p, order), edgecolor="white", linewidth=2, zorder=3)
            ax.scatter([r.p90_ms], [yi], s=40, marker="|", color=TEXT2, zorder=3)
            ax.text(r.p90_ms * 1.15, yi, f"median {r.p50_ms:,.0f} ms", va="center", fontsize=9, color=TEXT)
        ax.set_xscale("log")
        ax.set_yticks(yy, lat.index)
        ax.set_xlim(left=max(50, lat.p50_ms.min() / 3), right=lat.p90_ms.max() * 6)
        ax.set_xlabel("response time, ms (log scale) - dot = median, line = 95% range, tick = p90")
        ax.grid(axis="x", color=GRID, which="both", zorder=0)
        ax.tick_params(axis="y", length=0)
        ax.set_title("Response time")
        fig.tight_layout()
        made.append(_save(fig, cdir / "4_response_time.png", plt))

    # 5. fill-rate heatmap (single-hue sequential)
    from matplotlib.colors import LinearSegmentedColormap
    cmap = LinearSegmentedColormap.from_list("blue", ["#f4f8fd", "#cce3fd", "#84b9f3", "#338ced", "#1757ac", "#0e3d7e"])
    fr = fill.pivot(index="field", columns="provider", values="fill_rate_of_found_pct").reindex(fields)
    fr = fr[[p for p in provs if p in fr.columns]].apply(pd.to_numeric, errors="coerce")
    for p in fr.columns:   # a field the provider does not offer at all is "n/a", not 0%
        fmap = REGISTRY[p]("", {}).FIELD_MAP if p in REGISTRY else {}
        for f in fr.index:
            offered = fmap.get(f) or (f == "employees_range" and fmap.get("employees_exact"))
            if not offered:
                fr.loc[f, p] = float("nan")
    fig, ax = plt.subplots(figsize=(1.6 * len(fr.columns) + 2.5, 0.42 * len(fr) + 1.4))
    ax.imshow(fr.fillna(0).values, cmap=cmap, vmin=0, vmax=100, aspect="auto")
    for i in range(len(fr)):
        for j in range(len(fr.columns)):
            v = fr.iloc[i, j]
            ax.text(j, i, "n/a" if pd.isna(v) else f"{v:.0f}", ha="center", va="center", fontsize=9,
                    color="white" if (not pd.isna(v) and v >= 60) else TEXT)
    ax.set_xticks(range(len(fr.columns)), fr.columns)
    ax.set_yticks(range(len(fr)), fr.index)
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_title("Fill rate - % of found records (n/a = field not offered)")
    fig.tight_layout()
    made.append(_save(fig, cdir / "5_fill_rate.png", plt))

    # 6. accuracy by field (only once the hand-check is imported)
    if accuracy is not None:
        a = accuracy[accuracy.field != "ALL_FIELDS"].pivot(index="field", columns="provider", values="accuracy_pct")
        a = a[[p for p in provs if p in a.columns]]
        if len(a):
            fig, ax = plt.subplots(figsize=(9, 4))
            width = 0.8 / max(len(a.columns), 1)
            for i, p in enumerate(a.columns):
                xs = [j + (i - (len(a.columns) - 1) / 2) * width for j in range(len(a))]
                ax.bar(xs, a[p].fillna(0), width=width * 0.9, color=color_for(p, order), label=p, zorder=2,
                       edgecolor="white", linewidth=1)
            ax.set_xticks(range(len(a)), a.index, rotation=20)
            ax.set_ylim(0, 105)
            ax.set_ylabel("accuracy % (of values given)")
            ax.grid(axis="y", color=GRID, zorder=0)
            ax.set_title("Hand-checked accuracy by field")
            ax.legend(frameon=False, ncol=len(a.columns), loc="upper center", bbox_to_anchor=(0.5, -0.22), fontsize=9)
            fig.tight_layout()
            made.append(_save(fig, cdir / "6_accuracy.png", plt))

    # 7. ranking
    rk = ranking.set_index("provider")
    rprov = list(rk.index)
    fig, ax = plt.subplots(figsize=(8, 0.65 * len(rprov) + 1.6))
    yy = list(range(len(rprov)))[::-1]
    ax.barh(yy, rk["weighted_score"], height=0.55, color=[color_for(p, order) for p in rprov],
            edgecolor="white", linewidth=2, zorder=2)
    ax.scatter(rk["equal_weights_score"], yy, marker="D", s=30, color=TEXT, zorder=3, label="equal weights")
    for yi, v, e in zip(yy, rk["weighted_score"], rk["equal_weights_score"]):
        ax.text(max(v, e) + 2, yi, f"{v:.1f}", va="center", fontsize=10, color=TEXT)
    ax.set_yticks(yy, rprov)
    ax.set_xlim(0, 105)
    ax.set_xlabel("overall score (0-100), diamond = score with equal weights")
    ax.grid(axis="x", color=GRID, zorder=0)
    ax.tick_params(axis="y", length=0)
    ax.set_title("Overall score")
    fig.tight_layout()
    made.append(_save(fig, cdir / "7_overall_score.png", plt))
    return made


def _save(fig, path: Path, plt) -> Path:
    fig.savefig(path)
    plt.close(fig)
    return path


# ================================================================= methodology / manifest
def write_manifest(out_dir: Path, cfg: dict, dataset_path: Path, df: pd.DataFrame) -> dict:
    import importlib.metadata as md

    def ver(pkg):
        try:
            return md.version(pkg)
        except md.PackageNotFoundError:
            return None
    fetch = (df.dropna(subset=["fetched_at"]).groupby("provider")["fetched_at"]
             .agg(["min", "max"]).to_dict("index") if "fetched_at" in df else {})
    safe_cfg = json.loads(json.dumps(cfg, default=str))   # config.yaml never contains keys
    m = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataset": {"path": str(dataset_path.name), "rows": int(df["row_id"].nunique()),
                    "sha256": hashlib.sha256(dataset_path.read_bytes()).hexdigest()},
        "providers": {p: {"first_request": str(v["min"]), "last_request": str(v["max"])} for p, v in fetch.items()},
        "config": safe_cfg,
        "software": {"python": platform.python_version(), "platform": platform.platform(),
                     **{k: ver(k) for k in ("pandas", "httpx", "openpyxl", "matplotlib")}},
    }
    (out_dir / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    return m


def field_mapping_table(providers: list[str], provider_cfg: dict) -> pd.DataFrame:
    rows = []
    for p in providers:
        a = REGISTRY[p]("", provider_cfg.get(p) or {})
        for f, paths in a.FIELD_MAP.items():
            rows.append({"provider": p, "field": f, "source_paths": " > ".join(paths) if paths else "(not offered)"})
    return pd.DataFrame(rows).pivot(index="field", columns="provider", values="source_paths").reset_index()


# ================================================================= orchestrate
def build_report(df: pd.DataFrame, basic: dict, cfg: dict, run_dir: Path, out_dir: Path,
                 dataset_path: Path, fields: list[str], usable_fields, usable_min,
                 side_note: str = "") -> dict:
    provider_cfg = cfg.get("providers") or {}
    order = [p for p in list(PROVIDER_COLORS) + sorted(df.provider.unique()) if p in set(df.provider)]
    order = list(dict.fromkeys(order))
    reference = (cfg.get("report") or {}).get("reference_provider", "companyenrich")
    weights = (cfg.get("report") or {}).get("ranking_weights") or DEFAULT_WEIGHTS

    verdicts = load_mismatch_verdicts(run_dir, out_dir)
    verdicts = verdicts[verdicts.provider.isin(order)] if len(verdicts) else verdicts
    accuracy, acc_detail = load_accuracy(run_dir, out_dir)
    success = load_success(run_dir, out_dir)
    if success is not None:
        success = success[success.provider.isin(order)]
    if accuracy is not None:
        accuracy = accuracy[accuracy.provider.isin(order)]
    if acc_detail is not None:
        acc_detail = acc_detail[acc_detail.provider.isin(order)]

    t = {
        "outcomes": outcome_table(df, verdicts),
        "paired_tests": paired_tests(df, verdicts, reference),
        "latency_ci": latency_ci_table(df),
        "cost": cost_table(df, provider_cfg, usable_fields, usable_min),
        "freshness": freshness_table(df),
        "depth_status": depth_status_table(df, fields, verdicts),
        "confidence": confidence_table(df, acc_detail),
        "identity": identity_table(df, dataset_path),
        "depth": depth_table(df),
        "success": success,
    }
    t["ranking"], ranking_note = ranking_table(t["outcomes"], basic["fill_rate"], t["latency_ci"], accuracy,
                                               weights, CORE_FIELDS)
    t["field_mapping"] = field_mapping_table(order, provider_cfg)
    t["headcount"] = headcount_table(df, provider_cfg, accuracy)
    for name, tab in t.items():
        if tab is not None and len(tab):
            tab.to_csv(out_dir / f"{name}.csv", index=False, encoding="utf-8-sig")

    charts = make_charts(out_dir, t["outcomes"], basic["coverage"], t["latency_ci"], basic["fill_rate"],
                         fields, accuracy, t["ranking"], order)
    if success is not None and len(success):
        charts.append(success_chart(out_dir, success, order))
    manifest = write_manifest(out_dir, cfg, dataset_path, df)
    md_text = _methodology(df, t, basic, cfg, fields, usable_fields, usable_min, verdicts, accuracy,
                           ranking_note, manifest, side_note, run_dir)
    (out_dir / "methodology.md").write_text(md_text, encoding="utf-8")
    _html(out_dir, df, t, basic, accuracy, charts, ranking_note, md_text, fields)
    return t


def _methodology(df, t, basic, cfg, fields, usable_fields, usable_min, verdicts, accuracy, ranking_note,
                 manifest, side_note, run_dir: Path = Path(".")) -> str:
    n_rows = df.row_id.nunique()
    seg = df.drop_duplicates("row_id").segment.value_counts().to_dict()
    hc = (cfg.get("providers") or {}).get("companyenrich", {}).get("headcount", "reported")
    unchecked = int(t["outcomes"]["unchecked"].sum())
    lines = [
        "# Methodology", "",
        f"Generated {manifest['generated_at']} from dataset `{manifest['dataset']['path']}` "
        f"(sha256 `{manifest['dataset']['sha256'][:16]}...`).", "",
        "## Dataset", "",
        f"{n_rows} domains compared, in {len(seg)} segments: "
        + ", ".join(f"{k} {v}" for k, v in sorted(seg.items())) + ". "
        + ("The subsidiary segment sends a company's own website (e.g. a brand owned by a group); the rebrand "
           "segment sends the current website of a company that changed its name (2017-2026). Both test whether "
           "a provider returns the company asked about rather than its parent or its old identity. "
           if {"subsidiary", "rebrand"} & set(seg) else "") +
        "Every provider received exactly the same inputs in the same order. Messy inputs (URLs, e-mail "
        "addresses, capitals, paths) were sent as-is, to test how each API handles real-world input.", "",
        "## Which rows are counted", "",
        "Only domains that **every** provider in the comparison has a result for are compared, so all "
        "percentages share one denominator. Responses were saved and never re-requested once a provider "
        "answered found or not found. Errors (input rejected with HTTP 400/422) count as not covered.",
    ]
    if side_note:
        lines += ["", side_note]
    lines += [
        "", "## Definitions", "",
        "- **Coverage**: found / domains compared. The 95% range is a Wilson interval.",
        f"- **Usable coverage**: found with at least {usable_min} of: {', '.join(usable_fields)}.",
        "- **Verified coverage**: found records minus those judged *wrong company* in the Other domain "
        "check. Records of the company's **acquirer count as found, and are listed separately** "
        "(\"company was acquired\") - agreed with the supervisor. *Original company* shows the strict "
        "view without acquirer answers.",
        "- **Response time**: time of the HTTP request that produced the final answer, the first request of "
        "each provider excluded (connection warm-up). Median with a 95% bootstrap range (2,000 resamples, "
        "fixed seed).",
        "- **Fill rate**: share of found records with the field filled; empty strings, 0, 'unknown' etc. "
        "count as empty.",
        f"- **Headcount**: CompanyEnrich gives two figures and **both are recorded**: `reportedEmployees` "
        "and `employees` (CompanyEnrich's own estimate), each left empty when not returned. The compared "
        f"headcount is `{'reportedEmployees' if hc == 'reported' else 'employees'}` (agreed with the "
        "supervisor); headcount.csv shows both side by side, how often they agree and, after the hand-check, "
        "the accuracy of each. Headcounts are compared as size buckets (1-10, 11-50, ... 10001+); the exact "
        "text the API returned is kept in normalized.csv (x_raw_ columns).",
        "- **Paired test**: exact McNemar test on the same domains; only domains where exactly one of the "
        "two providers found the company carry information. p < 0.05 = the difference is unlikely to be chance.",
        "- **Cost**: credits used, read from each saved answer (CompanyEnrich: 1 per company found plus 1 per "
        "requested expansion; The Companies API and PDL: 1 per company found), times the entry self-serve list "
        "price in config.yaml (`usd_per_credit`); Exa charges every request and states the amount itself. "
        "Free allowances, taxes and volume discounts are left out.",
        "- **Data depth**: CompanyEnrich's published method - 27 canonical fields in 8 categories, a field "
        "present when the provider returned any value for it; categories as a share of all domains asked.",
        "- **Freshness**: fetch date minus the provider's own 'last updated' date for the record, where "
        "the API gives one. CompanyEnrich can refresh a record when it is requested, so its age mostly "
        "shows that refresh, not how old the stored data was.",
        "- **Defunct status**: for the defunct segment, whether the returned description says the company "
        "closed, was acquired or merged (keyword match).",
        "", "## Accuracy (hand-check)", "",
    ]
    review = _review_summary(run_dir)
    if accuracy is None:
        lines.append("Not imported yet - fill in the review page (`review`) and run `review-import`.")
    else:
        lines.append(review + " Grading follows the Openbenchmarks company-enrichment rules: HQ = same country "
                     "and city (city spellings matched through GeoNames; a suburb in the same US metro area "
                     "counts); employees = same band, a count inside the band, or two counts within 5%; founded "
                     "year exact; LinkedIn = same company page; industry = the same main business (decided by "
                     "a person when the labels differ). Provider answers were shown blind, under shuffled "
                     "letters. Accuracy = correct / (correct + wrong); strict accuracy also counts blank and "
                     "not-found answers as failures. **Success rate** (Openbenchmarks' headline) = per company, "
                     "correct fields out of the reference fields for HQ, industry, employees, founded year and "
                     "LinkedIn, averaged over the companies every provider was asked about; **tiers** come from a "
                     "paired bootstrap (10,000 resamples): a provider shares the leader's tier when the 95% "
                     "interval of its gap to the leader includes zero.")
    lines += ["", "## Other domain check", "",
              f"Found records whose domain differs from the one asked for were researched and given a "
              f"verdict. Verdicts entered: {len(verdicts) - unchecked if len(verdicts) else 0}; "
              f"still unchecked: {unchecked} (counted as found until checked).",
              "", "## Overall score", "", ranking_note,
              "Scores are on fixed scales, not relative to the other providers: coverage, accuracy and "
              "fill rate are their own percentages; speed is 100 at <= 100 ms and 0 at >= 10 s (log scale).",
              "", "## Field mapping (appendix)", "",
              "Which response field of each API was read into each common field (first non-empty wins).", "",
              _md(t["field_mapping"]), ""]
    return "\n".join(lines)


def _review_summary(run_dir: Path) -> str:
    """Who researched the reference answers (from review/review.json), for the methodology."""
    import json as _json
    f = run_dir / "review" / "review.json"
    if not f.exists():
        return "Reference answers were researched from public sources."
    data = _json.loads(f.read_text(encoding="utf-8"))
    comp = data.get("companies", {})
    st = [c.get("status") for c in comp.values() if c.get("truth")]
    n = len(st)
    parts = [f"{st.count('checked')} checked by the reviewer"]
    if st.count("claude"):
        parts.append(f"{st.count('claude')} researched by Claude (AI, web research) and not yet confirmed by the reviewer")
    if st.count("reference"):
        parts.append(f"{st.count('reference')} from an external answer key")
    by = [v for a in data.get("answers", {}).values() for x in a.values() for k, v in x.items() if k.endswith("_by")]
    judged = ""
    if by:
        judged = (f" Verdicts on answers the rules could not settle (mostly industry): {by.count('you')} by the "
                  f"reviewer, {by.count('claude')} by Claude.")
    return (f"Reference answers for {n} hand-check companies were researched from public sources (company "
            f"websites, annual reports, LinkedIn, registries, news) without looking at any provider's answer: "
            + "; ".join(parts) + ". The review notes record the source of each value." + judged)


def _html(out_dir: Path, df, t, basic, accuracy, charts, ranking_note, md_text, fields):
    def img(p: Path) -> str:
        return f'<img alt="{p.stem}" src="data:image/png;base64,{base64.b64encode(p.read_bytes()).decode()}">'

    def table(frame: pd.DataFrame) -> str:
        if frame is None or frame.empty:
            return "<p class=muted>No data.</p>"
        return _blanks(frame).to_html(index=False, border=0, classes="t", escape=True)

    o = t["outcomes"].set_index("provider")
    rk = t["ranking"]
    cards = "".join(
        f'<div class=card><div class=k>{p}</div><div class=v>{o.loc[p, "verified_coverage_pct"]:.1f}%</div>'
        f'<div class=s>verified coverage ({o.loc[p, "verified_ci95"]})</div></div>' for p in rk.provider)
    sections = [
        ("Overall score", ranking_note, [c for c in charts if c.stem.startswith("7_")], rk),
        ("Coverage", "Verified coverage: wrong-company answers removed; acquirer answers count but are shown "
         "separately.", [c for c in charts if c.stem[:2] in ("1_", "2_", "3_")], t["outcomes"]),
        ("Is the difference real?", "Exact McNemar test on the same domains.", [], t["paired_tests"]),
        ("Response time", "", [c for c in charts if c.stem.startswith("4_")], t["latency_ci"]),
        ("Fill rate", "", [c for c in charts if c.stem.startswith("5_")],
         basic["fill_rate"].pivot(index="field", columns="provider", values="fill_rate_of_found_pct")
         .reindex(fields).reset_index()),
        ("Accuracy (hand-check)", "" if accuracy is not None else "Not imported yet.",
         [c for c in charts if c.stem.startswith("6_")],
         accuracy[accuracy.field == "ALL_FIELDS"] if accuracy is not None else None),
        ("Success rate and tiers (Openbenchmarks method)",
         "Per company: correct fields out of the reference fields for HQ, industry, employees, founded year "
         "and LinkedIn; a blank or not-found answer counts as wrong. Providers in the same tier can't be told "
         "apart statistically (paired bootstrap, 10,000 resamples).",
         [c for c in charts if c.stem.startswith("8_")], t.get("success")),
        ("Subsidiaries and rebrands", "Did the provider describe the company asked about, its parent company, "
         "or the company under its old name? Matched on the returned name and website."
         + ("" if t.get("identity") is not None and len(t.get("identity")) else
            " Appears once `fetch` has run on the subsidiary and rebrand domains."), [], t.get("identity")),
        ("Data depth (CompanyEnrich's 27-field method)",
         _mixed_expand_warning(df) + "Fields present per returned profile, and each category's coverage as a share of all domains asked. "
         "Exa only returns the fields we ask for (at most 10), so its depth is capped by design. CompanyEnrich's "
         "funding, keywords, NAICS and technologies come from paid expansions (config: companyenrich.expand)."
         + ("" if t.get("depth") is not None and len(t.get("depth")) else
            " Appears after `analyze` has read the saved responses."), [], t.get("depth")),
        ("Cost", "", [], t["cost"]),
        ("Freshness", "", [], t["freshness"]),
        ("Headcount figures", "Every headcount each provider returned, recorded side by side. Compared "
         "headcount = the one used for coverage, fill rate and accuracy.", [], t["headcount"]),
        ("Depth and company status", "", [], t["depth_status"]),
        ("Provider confidence vs accuracy", "", [], t["confidence"]),
    ]
    body = "".join(
        f"<section><h2>{h}</h2>" + (f"<p>{n}</p>" if n else "") + "".join(img(c) for c in cs)
        + "<details open><summary>Table</summary>" + table(tb) + "</details></section>"
        for h, n, cs, tb in sections)
    html = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Company enrichment benchmark</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:#191919;max-width:1040px;margin:32px auto;padding:0 20px;line-height:1.5}}
h1{{font-size:26px;margin-bottom:4px}} h2{{font-size:19px;margin-top:36px;border-top:1px solid #e6e6e6;padding-top:20px}}
.muted,.s{{color:#666}} .cards{{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}}
.card{{border:1px solid #e6e6e6;border-radius:10px;padding:12px 16px;min-width:170px}}
.k{{font-weight:600}} .v{{font-size:26px;font-weight:700}} .s{{font-size:12px}}
img{{max-width:100%;margin:10px 0}} table.t{{border-collapse:collapse;font-size:13px;margin:8px 0;display:block;overflow-x:auto}}
table.t th,table.t td{{padding:5px 9px;border-bottom:1px solid #eee;text-align:left;white-space:nowrap}}
table.t th{{background:#f6f6f6}} summary{{cursor:pointer;color:#666;font-size:13px}}
pre{{white-space:pre-wrap;font-size:13px;background:#f8f8f8;padding:14px;border-radius:8px}}
</style></head><body>
<h1>Company enrichment benchmark</h1>
<p class=muted>{df.row_id.nunique()} domains, providers: {", ".join(rk.provider)}. {_headline(rk, ranking_note, t.get("success"))}</p>
<div class=cards>{cards}</div>
{body}
<section><h2>Methodology</h2><pre>{_escape(md_text)}</pre></section>
</body></html>"""
    (out_dir / "report.html").write_text(html, encoding="utf-8")


def _mixed_expand_warning(df: pd.DataFrame) -> str:
    """CompanyEnrich answers fetched partly with and partly without the paid expansions are not comparable."""
    ce = df[(df.provider == "companyenrich") & (df.status == FOUND)]
    if ce.empty or "x_credits" not in ce.columns:
        return ""
    exp = (pd.to_numeric(ce["x_credits"], errors="coerce") > 1).sum()
    if 0 < exp < len(ce):
        return (f"<b>Warning: only {exp} of {len(ce)} CompanyEnrich answers include the paid expansions</b> "
                "(funding, keywords, NAICS, technologies), so its depth and response time mix two kinds of request. "
                "Fetch again with --refetch companyenrich, or remove `expand` in config.yaml. ")
    return ""


def _headline(rk: pd.DataFrame, ranking_note: str, success) -> str:
    """One honest summary line: no single winner when the leaders can't be told apart."""
    top = rk.iloc[0]
    line = f"Highest overall score: <b>{top.provider}</b> ({top.weighted_score})"
    close = []
    if "order changes" in ranking_note:
        close.append("the order changes with equal weights")
    if len(rk) > 1 and abs(float(rk.iloc[0].weighted_score) - float(rk.iloc[1].weighted_score)) < 3:
        close.append(f"{rk.iloc[1].provider} is within 3 points")
    if success is not None and len(success) > 1 and (success.tier == success.tier.min()).sum() > 1:
        close.append("the hand-check success rate puts " + " and ".join(success[success.tier == success.tier.min()].provider)
                     + " in the same tier")
    return line + (" - but it is close: " + "; ".join(close) + "." if close else ".")


def _escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ================================================================= partial providers in the main report
def side_section_html(side_dir: Path, df_side: pd.DataFrame, side: list[str], cfg: dict,
                      usage_df: pd.DataFrame | None = None, main_rows: int | None = None) -> str:
    """A section for the MAIN report.html about providers that only covered part of the dataset
    (e.g. a free plan's monthly limit): why they are separate, their API limits, and how they did
    on the domains they covered, next to everyone else on those same domains."""
    notes = (cfg.get("report") or {}).get("side_notes") or {}
    total = int(df_side["row_id"].nunique()) if len(df_side) else 0

    def img(name):
        f = side_dir / "charts" / name
        if not f.exists():
            return ""
        return f'<img alt="{f.stem}" src="data:image/png;base64,{base64.b64encode(f.read_bytes()).decode()}">'

    def table(name):
        f = side_dir / f"{name}.csv"
        if not f.exists():
            return "<p class=muted>No data.</p>"
        return _blanks(pd.read_csv(f, encoding="utf-8-sig")).to_html(index=False, border=0, classes="t")

    parts = []
    usage_df = df_side if usage_df is None else usage_df
    for p in side:
        sub = usage_df[usage_df.provider == p]   # every response saved, not only the shared domains
        attempted = int(sub["status"].isin([FOUND, NOT_FOUND, ERROR]).sum())
        found = int((sub["status"] == FOUND).sum())
        limit = (cfg.get("providers") or {}).get(p, {}).get("max_found")
        usage = (f"<li><b>{p}</b>: {attempted} domains answered, {found} found = {found} credits used"
                 + (f" (safety stop set at {limit})" if limit else "") + "</li>")
        parts.append(usage + (f"<li>{_escape(notes[p])}</li>" if notes.get(p) else ""))
    note_html = "<ul>" + "".join(parts) + "</ul>"
    return (
        f'<section id="partial"><h2>Partial coverage: {", ".join(side)}</h2>'
        f"<p>Only {total} of the domains could be checked with {', '.join(side)} because of its API limits "
        f"(below). It is therefore kept out of the {main_rows or 'full'}-domain comparison above, which would otherwise shrink "
        f"to these {total} domains. Here every provider is compared on exactly the same {total} domains.</p>"
        f"{note_html}"
        + img("7_overall_score.png") + img("1_verified_coverage.png") + img("2_answer_breakdown.png")
        + "<details open><summary>Overall score (same domains)</summary>" + table("ranking") + "</details>"
        + "<details><summary>Answers per provider</summary>" + table("outcomes") + "</details>"
        + img("4_response_time.png")
        + "<details><summary>Response time</summary>" + table("latency_ci") + "</details>"
        + img("5_fill_rate.png")
        + "<details><summary>Headcount figures</summary>" + table("headcount") + "</details>"
        + f'<p class=muted>Full tables: the <code>{side_dir.name}</code> folder.</p></section>'
    )


def insert_section(report_html: Path, section: str) -> None:
    html = report_html.read_text(encoding="utf-8")
    marker = "<section><h2>Methodology</h2>"
    html = html.replace(marker, section + marker, 1) if marker in html else html.replace("</body>", section + "</body>")
    report_html.write_text(html, encoding="utf-8")
