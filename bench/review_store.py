"""The hand-check, stored as review/review.json and filled in through the browser review page.

review.json holds only what a person decided:
  companies[row_id]      truth values for one company, notes (sources), and a status:
                           todo      nothing entered yet
                           claude    pre-filled by Claude's web research, not yet confirmed by you
                           checked   entered or confirmed by you
                           reference taken from an external answer key (e.g. Openbenchmarks' public set)
  answers[row_id][label] your verdicts on one provider answer, for the fields the rules can't settle
                         (industry, an unclear city, a numeric LinkedIn id) - see bench/grading.py
  other_domain[row_id][label]  for answers about a different website than the one asked:
                         same_company / acquirer / subsidiary_or_country_site / wrong_company

Provider answers are shown under letters (A, B, C ...) shuffled per company; review/blind_key.json
says which letter is which provider. Everything else is computed from normalized.csv each time,
so re-running `analyze` never loses an answer.
"""
from __future__ import annotations

import json
import os
import random
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import grading as G

TRUTH_FIELDS = ["name", "country", "city", "employees", "industry", "linkedin_url", "linkedin_alternates",
                "founded_year"]
# fields scored for every provider answer
SCORED = ["name", "hq", "country", "city", "employees", "employees_alt", "industry", "linkedin_url",
          "founded_year"]
OPTIONAL = {"employees_alt"}             # only some providers have it; not in the totals
ALL_FIELDS = ["name", "country", "city", "employees", "industry", "linkedin_url", "founded_year"]
SUCCESS_FIELDS = ["hq", "industry", "employees", "founded_year", "linkedin_url"]   # Openbenchmarks' five
HUMAN_FIELDS = {"hq", "industry", "linkedin_url"}   # where a 'review' verdict waits for a person
MISMATCH_VERDICTS = ["same_company", "acquirer", "subsidiary_or_country_site", "wrong_company"]
STATUSES = ["todo", "claude", "checked", "reference"]
LABELS = "ABCDEFGHIJ"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _blank(v: Any) -> bool:
    return G._blank(v)


def _clean(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float):
        if v != v:
            return None
        return int(v) if v.is_integer() else v
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if v != v else (int(v) if float(v).is_integer() else float(v))
    return v


# ---------------------------------------------------------------- storage
class ReviewStore:
    def __init__(self, review_dir: Path):
        self.dir = Path(review_dir)
        self.path = self.dir / "review.json"
        self.key_path = self.dir / "blind_key.json"
        self.data = {"version": 2, "companies": {}, "answers": {}, "other_domain": {}}
        self.key: dict[str, dict[str, str]] = {}
        self._backed_up = False
        if self.path.exists():
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
        if self.key_path.exists():
            self.key = json.loads(self.key_path.read_text(encoding="utf-8"))

    # -- writing (atomic, with one backup per session)
    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and not self._backed_up:
            b = self.dir / "backups"
            b.mkdir(exist_ok=True)
            shutil.copy2(self.path, b / f"review-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json")
            self._backed_up = True
        self.data["updated_at"] = now()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def save_key(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.key_path.write_text(json.dumps(self.key, indent=1), encoding="utf-8")

    # -- access
    def company(self, rid: str) -> dict:
        return self.data["companies"].setdefault(rid, {"truth": {}, "notes": "", "status": "todo"})

    def answer(self, rid: str, label: str) -> dict:
        return self.data["answers"].setdefault(rid, {}).setdefault(label, {})

    def other(self, rid: str, label: str) -> dict:
        return self.data["other_domain"].get(rid, {}).get(label, {})

    def label_of(self, rid: str, provider: str) -> str | None:
        return next((lab for lab, p in self.key.get(rid, {}).items() if p == provider), None)

    def ensure_labels(self, rid: str, providers: list[str], rng: random.Random) -> None:
        """Give every provider a letter for this company; existing letters never change."""
        cur = self.key.setdefault(rid, {})
        missing = [p for p in providers if p not in cur.values()]
        rng.shuffle(missing)
        free = [lab for lab in LABELS if lab not in cur]
        for p, lab in zip(missing, free):
            cur[lab] = p


# ---------------------------------------------------------------- preparing the review
def prepare(store: ReviewStore, norm: pd.DataFrame, dataset_rows: list[dict], seed: int = 99,
            legacy_sheet: Path | None = None) -> dict:
    """Make sure every hand-check company and every other-domain answer is in the review.
    Answers already given are kept. Truth columns in the dataset (truth_*) are copied in as
    'reference' values (an external answer key)."""
    rng = random.Random(seed)
    stats = {"new_companies": 0, "migrated": 0, "reference": 0}
    if legacy_sheet and legacy_sheet.exists() and not store.data["companies"]:
        stats["migrated"] = migrate_legacy(store, legacy_sheet)
    ds = {r["row_id"]: r for r in dataset_rows}
    providers = sorted(norm["provider"].unique())
    hc_ids = [r["row_id"] for r in dataset_rows if r["hand_check"]]
    for rid in hc_ids:
        if rid not in store.data["companies"]:
            stats["new_companies"] += 1
        c = store.company(rid)
        ref = {f: ds[rid].get(f"truth_{f}") for f in TRUTH_FIELDS if not _blank(ds[rid].get(f"truth_{f}"))}
        if ref and c["status"] == "todo":
            c["truth"].update(ref)
            c["status"] = "reference"
            c["notes"] = c.get("notes") or f"Reference answer key: {ds[rid].get('source', '')}"
            stats["reference"] += 1
        store.ensure_labels(rid, providers, rng)
    mism = norm[(norm["status"] == "found") & (norm["domain_match"] == False)]  # noqa: E712
    for rid in sorted(mism["row_id"].unique()):
        store.ensure_labels(rid, providers, rng)
    store.save()
    store.save_key()
    return stats


def migrate_legacy(store: ReviewStore, sheet: Path) -> int:
    """Copy answers from the old Excel review sheet (v1) into review.json."""
    from openpyxl import load_workbook

    def df(ws):
        rows = list(ws.values)
        return pd.DataFrame(rows[1:], columns=rows[0])

    wb = load_workbook(sheet, data_only=True)
    n = 0
    if store.key_path.exists():
        store.key = json.loads(store.key_path.read_text(encoding="utf-8"))
    if "Truth" in wb.sheetnames:
        for _, r in df(wb["Truth"]).iterrows():
            t = {"name": r.get("truth_name"), "country": r.get("truth_country"), "city": r.get("truth_city"),
                 "employees": r.get("truth_employees"), "industry": r.get("truth_industry"),
                 "linkedin_url": r.get("truth_linkedin_url"), "founded_year": r.get("truth_founded_year")}
            t = {k: _clean(v) for k, v in t.items() if not _blank(v)}
            notes = "" if _blank(r.get("truth_notes")) else str(r.get("truth_notes"))
            if not t and not notes:
                continue
            c = store.company(r["row_id"])
            c["truth"].update(t)
            c["notes"] = notes
            c["status"] = "claude" if "[Claude research]" in notes else "checked"
            n += 1
    if "Providers" in wb.sheetnames:
        for _, r in df(wb["Providers"]).iterrows():
            v = "" if _blank(r.get("industry_verdict")) else str(r.get("industry_verdict")).strip().lower()
            note = "" if _blank(r.get("notes")) else str(r.get("notes")).strip()
            if v or note:
                a = store.answer(r["row_id"], r["provider_label"])
                if v in ("correct", "wrong"):
                    a["industry"] = v
                    a["industry_by"] = "claude" if note.startswith("[Claude research]") else "you"
                if note:
                    a["note"] = note
    if "Other domain" in wb.sheetnames:
        rng = random.Random(7)
        for _, r in df(wb["Other domain"]).iterrows():
            v = "" if _blank(r.get("mismatch_verdict")) else str(r.get("mismatch_verdict")).strip()
            if not v:
                continue
            rid, prov = r["row_id"], r["provider"]
            lab = store.label_of(rid, prov)
            if lab is None:
                store.ensure_labels(rid, [prov], rng)
                lab = store.label_of(rid, prov)
            note = "" if _blank(r.get("notes")) else str(r.get("notes")).strip()
            store.data["other_domain"].setdefault(rid, {})[lab] = {"verdict": v, "note": note}
    return n


# ---------------------------------------------------------------- one provider answer
def provider_values(rec: dict) -> dict:
    """What the provider said, in the form shown on the review page and used for grading."""
    def g(k):
        return _clean(rec.get(k))
    emp = g("x_raw_employees_range") or g("employees_range") or g("x_raw_employees_exact") or g("employees_exact")
    return {
        "name": g("name"), "domain": g("domain"), "country": g("country"), "city": g("city"),
        "employees": emp, "employees_exact": g("employees_exact"),
        "employees_alt": g("x_raw_employees_alt") or g("employees_alt"),
        "industry": g("industry"), "linkedin_url": g("linkedin_url"), "founded_year": g("founded_year"),
    }


def grade_answer(truth: dict, vals: dict | None, human: dict | None, status: str) -> dict:
    """Verdict per field: correct / wrong / missing / not_found / review / no_truth."""
    human = human or {}
    t = truth or {}
    out = {}
    if status != "found" or vals is None:
        for f in SCORED:
            has = {"hq": not (_blank(t.get("country")) and _blank(t.get("city"))),
                   "employees_alt": not _blank(t.get("employees"))}.get(f, not _blank(t.get(f)))
            out[f] = "not_found" if has else "no_truth"
        return out
    out["name"] = _grade_name(t.get("name"), vals.get("name"))
    out["country"] = G.grade_country(t.get("country"), vals.get("country"))
    city = G.grade_city(t.get("city"), vals.get("city"), t.get("country"))
    hq = G.grade_hq(t.get("country"), t.get("city"), vals.get("country"), vals.get("city"))
    if hq == "review" and human.get("hq") in ("correct", "wrong"):
        hq = human["hq"]
    if city == "review" and human.get("hq") in ("correct", "wrong"):
        city = human["hq"]
    out["hq"], out["city"] = hq, city
    out["employees"] = G.grade_employees(t.get("employees"), vals.get("employees"))
    out["employees_alt"] = G.grade_employees(t.get("employees"), vals.get("employees_alt"))
    out["industry"] = G.grade_industry(t.get("industry"), vals.get("industry"), human.get("industry"))
    li = G.grade_linkedin(t.get("linkedin_url"), vals.get("linkedin_url"), t.get("linkedin_alternates"))
    if li == "review" and human.get("linkedin_url") in ("correct", "wrong"):
        li = human["linkedin_url"]
    out["linkedin_url"] = li
    out["founded_year"] = G.grade_founded_year(t.get("founded_year"), vals.get("founded_year"))
    return out


def _grade_name(truth, pred) -> str:
    if _blank(truth):
        return "no_truth"
    if _blank(pred):
        return "missing"
    from .review import score_field
    return score_field("name", pred, truth)


# ---------------------------------------------------------------- scoring everything
def score(store: ReviewStore, norm: pd.DataFrame, include: tuple = ("claude", "checked", "reference"),
          main_providers: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """accuracy (per field), detail (per answer and field), success (per provider, with tiers)."""
    recs = {(r["row_id"], r["provider"]): r for r in norm.to_dict("records")}
    providers = main_providers or sorted(norm["provider"].unique())
    detail = []
    for rid, c in store.data["companies"].items():
        if c.get("status") not in include or not c.get("truth"):
            continue
        for prov in providers:
            rec = recs.get((rid, prov))
            if rec is None or rec.get("status") in (None, "not_attempted"):
                continue
            lab = store.label_of(rid, prov)
            human = store.data["answers"].get(rid, {}).get(lab, {}) if lab else {}
            vals = provider_values(rec) if rec["status"] == "found" else None
            grades = grade_answer(c["truth"], vals, human, rec["status"])
            for f, v in grades.items():
                if f == "employees_alt" and prov != "companyenrich":
                    continue          # only CompanyEnrich returns a second headcount
                if rec["status"] == "error" and v == "not_found":
                    v = "error"
                detail.append({"row_id": rid, "segment": rec.get("segment"), "provider": prov, "field": f,
                               "verdict": v, "provided": _shown(vals or {}, f),
                               "truth": _shown(c["truth"], f), "truth_by": c.get("status")})
    d = pd.DataFrame(detail, columns=["row_id", "segment", "provider", "field", "verdict", "provided",
                                      "truth", "truth_by"])
    return {"detail": d, "accuracy": accuracy_table(d), "success": success_table(d),
            "success_by_company": success_by_company(d)}


def _shown(vals: dict, f: str):
    if f == "hq":
        return ", ".join(str(vals[k]) for k in ("city", "country") if not _blank(vals.get(k))) or None
    if f == "employees_alt" and "employees_alt" not in vals:
        return vals.get("employees")
    return vals.get(f)


def accuracy_table(d: pd.DataFrame) -> pd.DataFrame:
    rows = []
    groups = list(d.groupby(["provider", "field"])) + \
        [((p, "ALL_FIELDS"), g) for p, g in d[d.field.isin(ALL_FIELDS)].groupby("provider")]
    for (provider, field), g in groups:
        c, w = int((g.verdict == "correct").sum()), int((g.verdict == "wrong").sum())
        m, nf = int((g.verdict == "missing").sum()), int(g.verdict.isin(["not_found", "error"]).sum())
        rows.append({"provider": provider, "field": field, "correct": c, "wrong": w, "missing": m,
                     "not_found": nf, "unscored": int((g.verdict == "review").sum()),
                     "accuracy_pct": round(100 * c / (c + w), 1) if c + w else None,
                     "strict_accuracy_pct": round(100 * c / (c + w + m + nf), 1) if c + w + m + nf else None})
    return pd.DataFrame(rows)


def success_by_company(d: pd.DataFrame) -> pd.DataFrame:
    """Openbenchmarks' per-company score: correct fields / fields with a reference answer.
    Missing, wrong and not-found all count as not correct; fields still waiting for a verdict
    ('review') are left out until decided."""
    s = d[d.field.isin(SUCCESS_FIELDS) & ~d.verdict.isin(["no_truth", "review"])]
    if s.empty:
        return pd.DataFrame(columns=["row_id", "segment", "provider", "fields", "correct", "success_pct"])
    g = s.groupby(["row_id", "segment", "provider"])
    out = g.agg(fields=("verdict", "size"), correct=("verdict", lambda v: int((v == "correct").sum())))
    out["success_pct"] = (100 * out["correct"] / out["fields"]).round(1)
    pend = d[d.field.isin(SUCCESS_FIELDS) & (d.verdict == "review")].groupby(["row_id", "segment", "provider"]).size()
    out["pending_review"] = pend.reindex(out.index).fillna(0).astype(int)
    return out.reset_index()


def success_table(d: pd.DataFrame, reps: int = 10_000, seed: int = 7) -> pd.DataFrame:
    """Success rate per provider = mean of the per-company scores, on the companies every provider
    was asked about, with a 95% bootstrap interval and Openbenchmarks-style tiers (paired bootstrap:
    a provider joins the leader's tier when the 95% interval of its gap to the leader includes 0)."""
    sc = success_by_company(d)
    if sc.empty:
        return pd.DataFrame()
    wide = sc.pivot_table(index="row_id", columns="provider", values="success_pct")
    wide = wide.dropna()                       # same companies for everyone (paired)
    if wide.empty:
        return pd.DataFrame()
    rng = np.random.default_rng(seed)
    n = len(wide)
    draws = rng.integers(0, n, size=(reps, n))
    vals = {p: wide[p].to_numpy() for p in wide.columns}
    means = {p: v.mean() for p, v in vals.items()}
    boot = {p: v[draws].mean(axis=1) for p, v in vals.items()}
    tier_of, vs = {}, {}
    left = sorted(vals, key=lambda p: (-means[p], p))
    tier = 0
    while left:
        tier += 1
        lead = left.pop(0)
        tier_of[lead] = tier
        for p in list(left):
            gap = boot[lead] - boot[p]
            lo, hi = np.percentile(gap, [2.5, 97.5])
            if lo <= 0 <= hi:
                tier_of[p] = tier
                vs[p] = (lead, means[lead] - means[p], lo, hi)
                left.remove(p)
    pend = sc.groupby("provider")["pending_review"].sum()
    rows = []
    for p in sorted(vals, key=lambda p: (tier_of[p], -means[p])):
        lo, hi = np.percentile(boot[p], [2.5, 97.5])
        lead = vs.get(p)
        rows.append({"provider": p, "companies": n, "success_pct": round(means[p], 1),
                     "success_ci95": f"{lo:.1f}-{hi:.1f}", "tier": tier_of[p],
                     "tied_with": f"{lead[0]} (gap {lead[1]:.1f}, 95% {lead[2]:.1f} to {lead[3]:.1f})" if lead else "",
                     "fields_waiting_for_review": int(pend.get(p, 0))})
    return pd.DataFrame(rows)


def write_results(res: dict[str, pd.DataFrame], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    res["detail"].to_csv(out_dir / "accuracy_detail.csv", index=False, encoding="utf-8-sig")
    res["accuracy"].to_csv(out_dir / "accuracy.csv", index=False, encoding="utf-8-sig")
    res["success"].to_csv(out_dir / "success.csv", index=False, encoding="utf-8-sig")
    res["success_by_company"].to_csv(out_dir / "success_by_company.csv", index=False, encoding="utf-8-sig")


def write_mismatch(store: ReviewStore, norm: pd.DataFrame, out_dir: Path) -> pd.DataFrame:
    """Other-domain verdicts in the v1 file format (domain_mismatch*.csv), read by the report."""
    mism = norm[(norm["status"] == "found") & (norm["domain_match"] == False)]  # noqa: E712
    rows = []
    for _, r in mism.iterrows():
        lab = store.label_of(r["row_id"], r["provider"])
        o = store.other(r["row_id"], lab) if lab else {}
        rows.append({"row_id": r["row_id"], "segment": r["segment"], "company_name": r["company_name"],
                     "asked_domain": r["clean_domain"], "provider": r["provider"], "returned_name": r.get("name"),
                     "returned_domain": r.get("domain"), "mismatch_verdict": o.get("verdict") or "unchecked",
                     "notes": o.get("note", "")})
    o = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    if not o.empty:
        o.to_csv(out_dir / "domain_mismatch_detail.csv", index=False, encoding="utf-8-sig")
        (o.groupby(["provider", "mismatch_verdict"]).size().unstack(fill_value=0).reset_index()
         .to_csv(out_dir / "domain_mismatch.csv", index=False, encoding="utf-8-sig"))
    return o


def progress(store: ReviewStore) -> dict:
    st = [c.get("status", "todo") for c in store.data["companies"].values()]
    return {s: st.count(s) for s in STATUSES}
