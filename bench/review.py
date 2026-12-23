"""Stage 3: blind hand-check of the 50 sampled companies.

export -> review/review_sheet.xlsx + review/blind_key.json
   * "Truth" sheet: one row per company. You look the company up yourself
     (website, LinkedIn page, official registry) and type the true values.
   * "Providers" sheet: what each provider returned, labelled A/B/C/D.
     Labels are shuffled per company, so you can't tell which provider is which.
     Only industry needs a manual verdict (it is too subjective to auto-score).

import -> results/accuracy.csv, results/accuracy_detail.csv
   Every other field is scored automatically against your Truth values with
   fixed rules (see score_field), so scoring is consistent across providers.
"""
from __future__ import annotations

import difflib
import json
import random
import re
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from .providers import REGISTRY
from .providers.base import FOUND
from .schema import employees_to_bucket, is_empty, normalize_linkedin, year_from

TRUTH_COLS = ["truth_name", "truth_employees", "truth_industry", "truth_country", "truth_city",
              "truth_linkedin_url", "truth_founded_year", "truth_notes"]
SHOWN_FIELDS = ["name", "domain", "employees_exact", "employees_range", "employees_alt", "industry",
                "country", "city", "linkedin_url", "founded_year"]
SCORED_FIELDS = ["name", "employees", "employees_alt", "industry", "country", "city", "linkedin_url",
                 "founded_year"]
# Only some providers return these; scored, but left out of the ALL_FIELDS total so nobody is penalised for not having them
OPTIONAL_FIELDS = {"employees_alt"}
TRUTH_FOR = {"employees_alt": "truth_employees"}
VERDICTS = ["correct", "wrong", "unverifiable"]
# For records returned under a different domain than requested
MISMATCH_VERDICTS = ["same_company", "acquirer", "subsidiary_or_country_site", "wrong_company"]
LABELS = "ABCDEFGH"


# ---------------------------------------------------------------- export
def _previous_answers(out_dir: Path) -> dict:
    """Read what the user already typed into an existing sheet, keyed by real provider name."""
    sheet, key_path = out_dir / "review_sheet.xlsx", out_dir / "blind_key.json"
    prev = {"truth": {}, "providers": {}, "other": {}}
    if not sheet.exists():
        return prev
    wb = load_workbook(sheet, data_only=True)
    if "Truth" in wb.sheetnames:
        for _, r in _sheet_df(wb["Truth"]).iterrows():
            vals = {c: r.get(c) for c in TRUTH_COLS if not is_empty(r.get(c))}
            if vals:
                prev["truth"][r["row_id"]] = vals
    if "Providers" in wb.sheetnames and key_path.exists():
        key = json.loads(key_path.read_text(encoding="utf-8"))
        for _, r in _sheet_df(wb["Providers"]).iterrows():
            provider = key.get(r["row_id"], {}).get(r["provider_label"])
            vals = {c: r.get(c) for c in ("industry_verdict", "notes") if not is_empty(r.get(c))}
            if provider and vals:
                prev["providers"][(r["row_id"], provider)] = vals
    if "Other domain" in wb.sheetnames:
        for _, r in _sheet_df(wb["Other domain"]).iterrows():
            vals = {c: r.get(c) for c in ("mismatch_verdict", "notes") if not is_empty(r.get(c))}
            if vals:
                prev["other"][(r["row_id"], r["provider"])] = vals
    return prev


def export_sheet(norm: pd.DataFrame, dataset_rows: list[dict], out_dir: Path, seed: int = 99) -> Path:
    """Write the review workbook. If one already exists, everything already typed into it
    (truth values, verdicts, notes) is carried over and the old file is kept as a backup."""
    out_dir.mkdir(parents=True, exist_ok=True)
    prev = _previous_answers(out_dir)
    sheet_path = out_dir / "review_sheet.xlsx"
    if sheet_path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = out_dir / "backups"
        backup.mkdir(exist_ok=True)
        shutil.copy2(sheet_path, backup / f"review_sheet-{stamp}.xlsx")
        if (out_dir / "blind_key.json").exists():
            shutil.copy2(out_dir / "blind_key.json", backup / f"blind_key-{stamp}.json")
    carried = {"truth": 0, "providers": 0, "other": 0}
    hc = norm[norm["hand_check"] == True]  # noqa: E712
    providers = sorted(hc["provider"].unique())
    ds = {r["row_id"]: r for r in dataset_rows if r["hand_check"]}
    rng = random.Random(seed)

    wb = Workbook()
    ws_i = wb.active
    ws_i.title = "Instructions"
    for line in [
        "How to fill this sheet",
        "1. Truth sheet: look each company up yourself (official website, LinkedIn company page,",
        "   company registry) and type the real values. Leave a cell empty if you can't verify it.",
        "   truth_employees can be a number (e.g. 350) or a range (e.g. 201-500).",
        "2. Providers sheet: set industry_verdict for each row (correct / wrong / unverifiable).",
        "   Everything else is scored automatically from your Truth values.",
        "3. 'Other domain' sheet (not blind): records a provider returned under a DIFFERENT domain than asked.",
        "   Open both sites and pick: same_company (rebrand / alternative domain), acquirer (company that bought it,",
        "   or its parent company - e.g. Alphabet for Google), subsidiary_or_country_site (e.g. visa.co.jp for",
        "   visa.com), or wrong_company. Acquirer answers count as found but are reported separately.",
        "   For a company that was acquired or closed, note it in truth_notes (e.g. 'acquired by X, 2021').",
        "4. Don't rename sheets or columns. Save, then run:",
        "   python benchmark.py review-import --run <run>",
        "Hint columns come from the dataset source (e.g. Y Combinator directory): they are",
        "self-reported and can be outdated - verify, don't copy blindly.",
    ]:
        ws_i.append([line])
    ws_i["A1"].font = Font(bold=True, size=13)
    ws_i.column_dimensions["A"].width = 100

    # Truth sheet
    ws_t = wb.create_sheet("Truth")
    t_head = ["row_id", "segment", "company_name", "input_value", "website",
              "hint_team_size", "hint_location", "hint_industry"] + TRUTH_COLS
    ws_t.append(t_head)
    for rid in sorted(ds):
        r = ds[rid]
        old = prev["truth"].get(rid, {})
        carried["truth"] += bool(old)
        ws_t.append([rid, r["segment"], r["company_name"], r["input_value"], f"https://{r['clean_domain']}",
                     r.get("ref_team_size", ""), r.get("ref_location", "") or r.get("country", ""),
                     r.get("ref_industry", "")] + [old.get(c, "") for c in TRUTH_COLS])
    _style(ws_t, t_head, editable=set(TRUTH_COLS))

    # Providers sheet (blind)
    ws_p = wb.create_sheet("Providers")
    p_head = ["row_id", "company_name", "provider_label", "status"] + SHOWN_FIELDS + ["industry_verdict", "notes"]
    ws_p.append(p_head)
    key: dict[str, dict[str, str]] = {}
    for rid in sorted(ds):
        sub = hc[hc["row_id"] == rid].set_index("provider")
        order = providers[:]
        rng.shuffle(order)
        key[rid] = {}
        for i, prov in enumerate(order):
            label = LABELS[i]
            key[rid][label] = prov
            rec = sub.loc[prov] if prov in sub.index else None
            status = rec["status"] if rec is not None else "not_attempted"
            vals = [("" if rec is None or status != FOUND or is_empty(rec[f]) else rec[f]) for f in SHOWN_FIELDS]
            old = prev["providers"].get((rid, prov), {})
            carried["providers"] += bool(old)
            ws_p.append([rid, ds[rid]["company_name"], label, status] + vals
                        + [old.get("industry_verdict", ""), old.get("notes", "")])
    _style(ws_p, p_head, editable={"industry_verdict", "notes"})
    dv = DataValidation(type="list", formula1='"' + ",".join(VERDICTS) + '"', allow_blank=True)
    ws_p.add_data_validation(dv)
    col = p_head.index("industry_verdict") + 1
    dv.add(f"{ws_p.cell(row=2, column=col).coordinate}:{ws_p.cell(row=ws_p.max_row, column=col).coordinate}")

    # Other-domain sheet: every found record whose domain differs from the one we asked for
    ws_o = wb.create_sheet("Other domain")
    o_head = ["row_id", "segment", "company_name", "asked_domain", "provider", "returned_name",
              "returned_domain", "mismatch_verdict", "notes"]
    ws_o.append(o_head)
    mism = norm[(norm["status"] == FOUND) & (norm["domain_match"] == False)]  # noqa: E712
    for _, r in mism.sort_values(["segment", "row_id"]).iterrows():
        old = prev["other"].get((r["row_id"], r["provider"]), {})
        carried["other"] += bool(old)
        ws_o.append([r["row_id"], r["segment"], r["company_name"], r["clean_domain"], r["provider"],
                     r["name"], r["domain"], old.get("mismatch_verdict", ""), old.get("notes", "")])
    _style(ws_o, o_head, editable={"mismatch_verdict", "notes"})
    if ws_o.max_row > 1:
        dv2 = DataValidation(type="list", formula1='"' + ",".join(MISMATCH_VERDICTS) + '"', allow_blank=True)
        ws_o.add_data_validation(dv2)
        col = o_head.index("mismatch_verdict") + 1
        dv2.add(f"{ws_o.cell(row=2, column=col).coordinate}:{ws_o.cell(row=ws_o.max_row, column=col).coordinate}")

    path = sheet_path
    try:
        wb.save(path)
    except PermissionError:
        raise SystemExit(f"Can't write {path} - is it open in Excel? Close it and run again.")
    (out_dir / "blind_key.json").write_text(json.dumps(key, indent=1), encoding="utf-8")
    export_sheet.carried = carried
    return path


def _style(ws, head, editable):
    yellow = PatternFill("solid", fgColor="FFF2CC")
    for c, h in enumerate(head, start=1):
        cell = ws.cell(row=1, column=c)
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True)
        ws.column_dimensions[cell.column_letter].width = 22 if h in editable else 18
        if h in editable:
            cell.fill = yellow
    ws.freeze_panes = "B2"


# ---------------------------------------------------------------- scoring rules
_SUFFIXES = r"\b(inc|incorporated|llc|ltd|limited|gmbh|ag|se|sa|sas|plc|corp|corporation|co|company|" \
            r"a\.?s|a\.?ş|holding|holdings|group|bv|nv|oy|ab|as|kg|kgaa|s\.?a|s\.?p\.?a|pvt|pte)\b"
_COUNTRY_ALIASES = {
    "us": "united states", "usa": "united states", "united states of america": "united states",
    "u.s.": "united states", "gb": "united kingdom", "uk": "united kingdom", "england": "united kingdom",
    "great britain": "united kingdom", "tr": "turkey", "türkiye": "turkey", "turkiye": "turkey",
    "de": "germany", "deutschland": "germany", "fr": "france", "nl": "netherlands",
    "the netherlands": "netherlands", "ch": "switzerland", "es": "spain", "se": "sweden", "fi": "finland",
    "dk": "denmark", "in": "india", "jp": "japan", "kr": "south korea", "korea, republic of": "south korea",
    "republic of korea": "south korea", "tw": "taiwan", "ee": "estonia", "pl": "poland", "ca": "canada",
    "br": "brazil", "mx": "mexico", "sg": "singapore", "ng": "nigeria", "ie": "ireland", "it": "italy",
    "at": "austria", "be": "belgium", "no": "norway", "il": "israel", "ae": "united arab emirates",
    "uae": "united arab emirates", "au": "australia", "cn": "china",
}


def _plain(s) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s).strip()


def _company_name(s) -> str:
    s = _plain(s)
    s = re.sub(_SUFFIXES, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _country(s) -> str:
    raw = str(s).strip().lower()
    return _COUNTRY_ALIASES.get(raw, _COUNTRY_ALIASES.get(_plain(raw), _plain(raw)))


def score_field(field: str, provided, truth) -> str:
    """correct / wrong / missing / no_truth. Rules are deliberately simple and documented."""
    if is_empty(truth):
        return "no_truth"
    if is_empty(provided):
        return "missing"
    if field == "name":
        a, b = _company_name(provided), _company_name(truth)
        ok = a == b or (a and b and (a in b or b in a)) or difflib.SequenceMatcher(None, a, b).ratio() >= 0.85
    elif field == "employees":
        ok = employees_to_bucket(provided) == employees_to_bucket(truth)  # same size bucket
    elif field == "country":
        ok = _country(provided) == _country(truth)
    elif field == "city":
        a, b = _plain(provided), _plain(truth)
        ok = a == b or (a and b and (a in b or b in a))
    elif field == "linkedin_url":
        a, b = normalize_linkedin(provided), normalize_linkedin(truth)
        if a != b and (a.rsplit("/", 1)[-1].isdigit() or b.rsplit("/", 1)[-1].isdigit()):
            return "unverifiable"   # numeric company id vs. name slug - open the link to check by hand
        ok = a == b
    elif field == "founded_year":
        ok = year_from(provided) == year_from(truth)
    else:
        raise ValueError(field)
    return "correct" if ok else "wrong"


# ---------------------------------------------------------------- import
def import_sheet(sheet: Path, key_path: Path, out_dir: Path) -> pd.DataFrame:
    wb = load_workbook(sheet, data_only=True)
    truth = _sheet_df(wb["Truth"]).set_index("row_id")
    prov = _sheet_df(wb["Providers"])
    key = json.loads(key_path.read_text(encoding="utf-8"))

    detail = []
    for _, r in prov.iterrows():
        rid, label = r["row_id"], r["provider_label"]
        provider = key[rid][label]
        t = truth.loc[rid]
        found = r["status"] == FOUND
        for f in SCORED_FIELDS:
            truth_value = t.get(TRUTH_FOR.get(f, f"truth_{f}"))
            if f in OPTIONAL_FIELDS and not REGISTRY[provider].FIELD_MAP.get(f):
                continue  # provider doesn't offer this field at all
            if not found:
                verdict = "no_truth" if is_empty(truth_value) and f != "industry" else "not_found"
            elif f == "industry":
                v = str(r.get("industry_verdict") or "").strip().lower()
                if is_empty(r.get("industry")):
                    verdict = "missing"
                else:
                    verdict = v if v in ("correct", "wrong") else "unscored"
            elif f == "employees_alt":
                verdict = score_field("employees", r.get(f), truth_value)
            elif f == "employees":
                provided = r.get("employees_range") if not is_empty(r.get("employees_range")) else r.get("employees_exact")
                verdict = score_field("employees", provided, truth_value)
            else:
                verdict = score_field(f, r.get(f), truth_value)
            detail.append({"row_id": rid, "provider": provider, "field": f, "verdict": verdict,
                           "provided": r.get(f if f != "employees" else "employees_range"),
                           "truth": truth_value})
    d = pd.DataFrame(detail)
    out_dir.mkdir(parents=True, exist_ok=True)
    d.to_csv(out_dir / "accuracy_detail.csv", index=False, encoding="utf-8-sig")

    summary = []
    for (provider, field), g in list(d.groupby(["provider", "field"])) + \
            [((p, "ALL_FIELDS"), g) for p, g in d[~d.field.isin(OPTIONAL_FIELDS)].groupby("provider")]:
        c, w = int((g.verdict == "correct").sum()), int((g.verdict == "wrong").sum())
        m, nf = int((g.verdict == "missing").sum()), int((g.verdict == "not_found").sum())
        summary.append({
            "provider": provider, "field": field, "correct": c, "wrong": w, "missing": m, "not_found": nf,
            "unscored": int(g.verdict.isin(["unscored", "unverifiable"]).sum()),
            # accuracy = of the values the provider gave us, how many were right
            "accuracy_pct": round(100 * c / (c + w), 1) if c + w else None,
            # strict = right values out of every company where we know the truth
            "strict_accuracy_pct": round(100 * c / (c + w + m + nf), 1) if c + w + m + nf else None,
        })
    s = pd.DataFrame(summary)
    s.to_csv(out_dir / "accuracy.csv", index=False, encoding="utf-8-sig")

    if "Other domain" in wb.sheetnames:
        o = _sheet_df(wb["Other domain"])
        if not o.empty:
            o["mismatch_verdict"] = o["mismatch_verdict"].fillna("unchecked")
            o.to_csv(out_dir / "domain_mismatch_detail.csv", index=False, encoding="utf-8-sig")
            (o.groupby(["provider", "mismatch_verdict"]).size().unstack(fill_value=0).reset_index()
             .to_csv(out_dir / "domain_mismatch.csv", index=False, encoding="utf-8-sig"))
    return s


def _sheet_df(ws) -> pd.DataFrame:
    rows = list(ws.values)
    return pd.DataFrame(rows[1:], columns=rows[0])
