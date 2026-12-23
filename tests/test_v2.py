"""Tests for the v2 additions: Openbenchmarks grading rules, browser review (review.json),
success rate + tiers, CompanyEnrich expansions / refetch / credits, data depth, subsidiary and
rebrand checks. Offline (httpx.MockTransport), like test_pipeline.py.
"""
import asyncio
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bench import fetch as fetch_mod  # noqa: E402
from bench import grading as G  # noqa: E402
from bench import review_store as RS  # noqa: E402
from bench.analyze import build_normalized  # noqa: E402
from bench.providers import REGISTRY  # noqa: E402
from bench.report import depth_table, identity_table  # noqa: E402
from bench.review_app import ReviewApp  # noqa: E402


# ---------------------------------------------------------------- grading rules
def test_hq_rules():
    assert G.grade_hq("United States", "Bellevue", "US", "Seattle") == "correct"          # same metro
    assert G.grade_hq("US", "Stony Brook", "United States", "New York") == "wrong"        # different metro
    assert G.grade_hq("Turkey", "Istanbul", "Türkiye", "İstanbul") == "correct"           # spelling
    assert G.grade_hq("Germany", "Frankfurt am Main", "DE", "Frankfurt") == "correct"     # one name
    assert G.grade_hq("Germany", "Espelkamp", "Germany", "Bielefeld") == "review"         # a person decides
    assert G.grade_hq("US", "Austin", "US", None) == "missing"                            # city not given
    assert G.grade_hq("US", "Austin", "Germany", "Berlin") == "wrong"
    assert G.grade_hq("Singapore", "", "SG", "Singapore") == "correct"
    assert G.grade_hq(None, None, "US", "Austin") == "no_truth"


def test_employee_rules():
    assert G.grade_employees("201-500", "200-500") == "correct"          # ends within 1
    assert G.grade_employees("1001-5000", "1K-5K") == "correct"
    assert G.grade_employees(350, "201-500") == "correct"                # count inside band
    assert G.grade_employees(78000, "10001+") == "correct"               # count -> its standard band
    assert G.grade_employees(78000, "over-10K") == "correct"
    assert G.grade_employees(1000, 1040) == "correct"                    # within 5%
    assert G.grade_employees(1000, 1100) == "wrong"
    assert G.grade_employees("51-200", "11-50") == "wrong"
    assert G.grade_employees("51-200", None) == "missing"
    assert G.grade_employees(None, "11-50") == "no_truth"


def test_linkedin_year_industry_rules():
    assert G.grade_linkedin("https://www.linkedin.com/company/stripe", "linkedin.com/company/stripe/") == "correct"
    assert G.grade_linkedin("linkedin.com/company/meta", "linkedin.com/company/facebook",
                            "linkedin.com/company/facebook") == "correct"                   # alternate page
    assert G.grade_linkedin("stripe", "linkedin.com/company/2135371") == "review"          # numeric id
    assert G.grade_linkedin("stripe", "linkedin.com/company/stripe-payments") == "wrong"
    assert G.grade_founded_year(2010, "2010-05-01") == "correct"
    assert G.grade_founded_year(2010, 2011) == "wrong"
    assert G.grade_industry("Software Development", "software development") == "correct"
    assert G.grade_industry("Fintech", "Financial Services") == "review"
    assert G.grade_industry("Fintech", "Financial Services", "correct") == "correct"
    assert G.grade_industry("Fintech", None) == "missing"


# ---------------------------------------------------------------- CompanyEnrich expansions
CE_BODY = {
    "id": "x1", "name": "Acme", "domain": "acme.com", "website": "https://acme.com", "logoUrl": "https://l/x.png",
    "description": "Makes things", "type": "private", "foundedYear": 2010, "employees": "11-50",
    "reportedEmployees": "51-200", "revenue": "1m-10m", "industry": "Software", "categories": ["b2b"],
    "location": {"country": {"code": "US", "name": "United States"}, "city": {"id": 1, "name": "Austin"},
                 "phone": "+1 555"},
    "socials": {"linkedinUrl": "https://www.linkedin.com/company/acme", "twitterUrl": "https://x.com/acme"},
    "updatedAt": "2026-12-01T00:00:00Z",
}


def ce_api(request: httpx.Request) -> httpx.Response:
    body = dict(CE_BODY)
    expand = request.url.params.get_list("expand")
    if "technologies" in expand:
        body["technologies"] = ["React"]
    if "financial" in expand:
        body["financial"] = {"totalFunding": 1000000, "funding": [{"type": "Seed"}]}
    if "keywords" in expand:
        body["keywords"] = ["widgets"]
    return httpx.Response(200, json=body)


def test_companyenrich_expand_refetch_credits_depth(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_mod, "_backoff", lambda a, r: 0)
    transport = httpx.MockTransport(ce_api)
    rows = [{"row_id": "T001", "segment": "large", "company_name": "Acme", "input_value": "acme.com",
             "clean_domain": "acme.com", "hand_check": True}]
    base = REGISTRY["companyenrich"]("k", {"requests_per_minute": 0})
    asyncio.run(fetch_mod.fetch_provider(base, rows, tmp_path, "input_value", transport=transport))
    rec = json.loads((tmp_path / "raw" / "companyenrich" / "T001.json").read_text())
    assert rec["request_params"]["domain"] == "acme.com" and "k" not in json.dumps(rec["request_params"])
    assert base.credits(rec) == 1.0

    full = REGISTRY["companyenrich"]("k", {"requests_per_minute": 0,
                                          "expand": ["financial", "keywords", "naicsCodes", "technologies"]})
    assert full.build_request("acme.com").params["expand"] == ["financial", "keywords", "naicsCodes", "technologies"]
    assert full.needs_refetch(rec)
    # without --refetch nothing is asked again; with it the row is re-requested and the old one archived
    r1 = asyncio.run(fetch_mod.fetch_provider(full, rows, tmp_path, "input_value", transport=transport))
    assert r1["called"] == 0
    r2 = asyncio.run(fetch_mod.fetch_provider(full, rows, tmp_path, "input_value", transport=transport,
                                              refetch=True))
    assert r2["called"] == 1 and (tmp_path / "raw_previous" / "companyenrich" / "T001.json").exists()
    rec2 = json.loads((tmp_path / "raw" / "companyenrich" / "T001.json").read_text())
    assert full.credits(rec2) == 5.0 and not full.needs_refetch(rec2)
    r3 = asyncio.run(fetch_mod.fetch_provider(full, rows, tmp_path, "input_value", transport=transport,
                                              refetch=True))
    assert r3["called"] == 0                       # already has the expansions: no double charge

    d = full.depth(rec2["body"])
    assert len(d) == 27
    assert d["technologies"] == 1 and d["funding_data"] == 1 and d["twitter_x"] == 1
    assert d["instagram"] == 0 and d["sic"] == 0
    df = build_normalized(rows, ["companyenrich"], tmp_path, {"companyenrich": {"expand": full.expand}})
    assert df.iloc[0]["x_credits"] == 5.0 and df.iloc[0]["d_technologies"] == 1
    dt = depth_table(df).set_index("provider")
    assert dt.loc["companyenrich", "found"] == 1 and dt.loc["companyenrich", "technology_pct"] == 100.0
    # funding is not revenue
    assert full.normalize(rec2["body"])["revenue"] == "1m-10m"


# ---------------------------------------------------------------- review store + scoring + tiers
def _norm(n_companies=12):
    """Three providers; A always right, B right except headcount, C mostly not found."""
    recs = []
    for i in range(n_companies):
        rid = f"H{i:03d}"
        base = {"row_id": rid, "segment": "large", "hand_check": True, "company_name": f"Co{i}",
                "input_value": f"co{i}.com", "clean_domain": f"co{i}.com"}
        good = {"status": "found", "name": f"Co{i}", "domain": f"co{i}.com", "domain_match": True,
                "country": "United States", "city": "Austin", "employees_range": "51-200",
                "x_raw_employees_range": "51-200", "industry": "Software",
                "linkedin_url": f"linkedin.com/company/co{i}", "founded_year": 2010}
        recs.append({**base, "provider": "alpha", **good})
        recs.append({**base, "provider": "beta", **good, "employees_range": "1001-5000",
                     "x_raw_employees_range": "1001-5000"})
        recs.append({**base, "provider": "gamma", "status": "not_found" if i % 3 else "found",
                     **({} if i % 3 else {k: v for k, v in good.items() if k != "status"}),
                     "domain_match": None if i % 3 else True})
    # one answer about another website
    recs.append({"row_id": "O001", "segment": "defunct", "hand_check": False, "company_name": "Old",
                 "input_value": "old.com", "clean_domain": "old.com", "provider": "beta", "status": "found",
                 "name": "Buyer", "domain": "buyer.com", "domain_match": False})
    return pd.DataFrame(recs)


def _rows(norm):
    return [{"row_id": r, "segment": s, "company_name": n, "input_value": v, "clean_domain": d, "hand_check": bool(h)}
            for r, s, n, v, d, h in norm.drop_duplicates("row_id")[
                ["row_id", "segment", "company_name", "input_value", "clean_domain", "hand_check"]].values]


def test_review_store_score_and_tiers(tmp_path):
    norm = _norm()
    store = RS.ReviewStore(tmp_path / "review")
    RS.prepare(store, norm, _rows(norm))
    assert len(store.data["companies"]) == 12 and "O001" in store.key       # other-website row labelled
    for rid, c in store.data["companies"].items():
        c["truth"] = {"name": "x", "country": "US", "city": "Austin", "employees": "51-200",
                      "industry": "Software", "linkedin_url": f"linkedin.com/company/co{rid[1:].lstrip('0') or '0'}",
                      "founded_year": "2010"}
        c["truth"]["linkedin_url"] = f"linkedin.com/company/co{int(rid[1:])}"
        c["status"] = "checked"
    store.save()
    res = RS.score(RS.ReviewStore(tmp_path / "review"), norm)
    acc = res["accuracy"].set_index(["provider", "field"])
    assert acc.loc[("alpha", "hq"), "accuracy_pct"] == 100.0
    assert acc.loc[("beta", "employees"), "wrong"] == 12
    succ = res["success"].set_index("provider")
    assert succ.loc["alpha", "success_pct"] == 100.0 and succ.loc["alpha", "tier"] == 1
    assert succ.loc["beta", "success_pct"] == 80.0                     # 4 of 5 fields
    assert succ.loc["gamma", "tier"] > succ.loc["beta", "tier"]        # mostly not found -> lower tier
    assert succ.loc["alpha", "companies"] == 12
    # only companies checked by the reviewer
    store.data["companies"]["H000"]["status"] = "claude"
    store.save()
    res2 = RS.score(RS.ReviewStore(tmp_path / "review"), norm, include=("checked",))
    assert res2["success"].iloc[0]["companies"] == 11


def test_review_app_and_http(tmp_path):
    norm = _norm(3)
    store = RS.ReviewStore(tmp_path / "review")
    RS.prepare(store, norm, _rows(norm))
    app = ReviewApp(store, norm, _rows(norm))
    idx = app.index()
    assert {i["id"] for i in idx["items"]} == {"H000", "H001", "H002", "O001"}
    assert next(i for i in idx["items"] if i["id"] == "O001")["waiting"] == 1
    c = app.save_truth({"id": "H000", "truth": {"country": "United States", "city": "Round Rock",
                                                 "industry": "Computer software", "bogus": "x"},
                        "notes": "site", "status": "checked"})
    assert c["status"] == "checked" and "bogus" not in c["truth"]
    a = next(a for a in c["answers"] if a["status"] == "found")
    assert a["grades"]["hq"] == "correct"                      # Round Rock is in the Austin metro
    assert a["grades"]["industry"] == "review"
    c = app.save_verdict({"id": "H000", "label": a["label"], "field": "industry", "verdict": "correct"})
    assert next(x for x in c["answers"] if x["label"] == a["label"])["grades"]["industry"] == "correct"
    lab = next(iter(store.key["O001"]))
    lab = next(lb for lb, p in store.key["O001"].items() if p == "beta")
    app.save_other({"id": "O001", "label": lab, "verdict": "acquirer"})
    assert app.index()["items"][-1]["waiting"] == 0
    with pytest.raises(ValueError):
        app.save_verdict({"id": "H000", "label": "A", "field": "name", "verdict": "correct"})
    saved = json.loads((tmp_path / "review" / "review.json").read_text())
    assert saved["companies"]["H000"]["truth"]["city"] == "Round Rock"
    assert "alpha" not in json.dumps(saved)                    # blind: no provider names in review.json
    mm = RS.write_mismatch(RS.ReviewStore(tmp_path / "review"), norm, tmp_path / "results")
    assert mm.iloc[0]["mismatch_verdict"] == "acquirer"



def test_control_panel_http(tmp_path, monkeypatch):
    """The control panel: token + host checks, keys into .env, datasets/runs, hand-check API, report files."""
    import shutil
    from bench import app as A
    from bench import config as C
    norm = _norm(3)
    (tmp_path / "data").mkdir()
    pd.DataFrame(_rows(norm)).assign(hand_check=lambda d: d.hand_check.astype(int)).to_csv(
        tmp_path / "data" / "ds.csv", index=False)
    shutil.copy(ROOT / "config.yaml", tmp_path / "config.yaml")
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    rd = tmp_path / "runs" / "r1"
    (rd / "results").mkdir(parents=True)
    norm.to_csv(rd / "normalized.csv", index=False, encoding="utf-8-sig")
    (rd / "results" / "report.html").write_text("<html>report</html>")
    (rd / "results" / "manifest.json").write_text(json.dumps({"dataset": {"path": "data/ds.csv"}}))
    monkeypatch.setattr(C, "ROOT", tmp_path)
    for k in ("COMPANYENRICH_API_KEY", "EXA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    panel = A.Panel(tmp_path / "config.yaml")                     # control panel
    hc = A.Panel(tmp_path / "config.yaml", mode="review")          # the separate hand-check site
    server = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(panel, {}))
    server2 = ThreadingHTTPServer(("127.0.0.1", 0), A.make_handler(hc, {}))
    for srv in (server, server2):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    base2 = f"http://127.0.0.1:{server2.server_address[1]}"

    def call(path, body=None, token=True, host=None, site=None):
        site = site or panel
        b = base if site is panel else base2
        h = {"X-Token": site.token} if token else {}
        if host:
            h["Host"] = host
        if body is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(b + path, data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    try:
        code, page = call("/", token=False)
        assert code == 200 and panel.token.encode() in page          # token is put into the page
        assert call("/api/state", token=False)[0] == 403              # no token -> refused
        assert call("/api/state", host="evil.example")[0] == 403      # DNS-rebinding guard
        st = json.loads(call("/api/state")[1])
        assert [d["path"] for d in st["datasets"]] == ["data/ds.csv"]
        assert st["runs"][0]["name"] == "r1" and st["runs"][0]["dataset"] == "data/ds.csv"
        # keys: written to .env, never returned
        code, body = call("/api/keys", {"keys": {"COMPANYENRICH_API_KEY": "abc123secret"}})
        assert code == 200 and b"abc123secret" not in body
        assert "COMPANYENRICH_API_KEY=abc123secret" in (tmp_path / ".env").read_text()
        assert next(p for p in json.loads(body)["providers"] if p["name"] == "companyenrich")["has_key"]
        assert call("/api/keys", {"keys": {"PATH": "x"}})[0] == 400                  # only known key names
        assert call("/api/keys", {"keys": {"EXA_API_KEY": "has space"}})[0] == 400
        # the hand-check lives on its own site, not in the control panel
        assert call("/api/review/index?run=r1")[0] == 404
        code, page2 = call("/", token=False, site=hc)
        assert code == 200 and b"Hand-check" in page2 and hc.token.encode() in page2
        assert call("/api/review/index?run=r1", site=hc, token=False)[0] == 403
        assert call("/api/review/index?run=r1", site=hc)[0] == 200 and call("/api/review/index?run=r1")[0] == 404
        assert [r["name"] for r in json.loads(call("/api/runs", site=hc)[1])["runs"]] == ["r1"]
        idx = json.loads(call("/api/review/index?run=r1", site=hc)[1])
        assert {i["id"] for i in idx["items"]} == {"H000", "H001", "H002", "O001"}
        c = json.loads(call("/api/review/truth", {"run": "r1", "id": "H001", "truth": {"founded_year": "2010"},
                                                  "status": "checked"}, site=hc)[1])
        assert c["status"] == "checked"
        assert call("/api/review/index?run=../x", site=hc)[0] == 400
        # the hand-check site can only score; keys, files and fetching belong to the control panel
        assert call("/api/keys", {"keys": {"EXA_API_KEY": "x"}}, site=hc)[0] == 404
        assert call("/api/job", {"action": "fetch", "run": "r1"}, site=hc)[0] == 400
        assert call("/files/r1/results/report.html", token=False, site=hc)[0] == 404
        # result files, but nothing outside runs/
        assert call("/files/r1/results/report.html", token=False)[1] == b"<html>report</html>"
        assert call("/files/../.env", token=False)[0] == 404
        assert call("/files/r1/../../.env", token=False)[0] == 404
        # commands are checked before anything runs
        assert call("/api/job", {"action": "rm"})[0] == 400
        assert call("/api/job", {"action": "fetch", "run": "a b"})[0] == 400
        assert call("/api/job", {"action": "fetch", "run": "r1", "dataset": "../config.yaml"})[0] == 400
    finally:
        server.shutdown()
        server2.shutdown()


def test_panel_job_runs_a_command(monkeypatch):
    """A command runs as its own benchmark.py process; the log streams back."""
    from bench import app as A
    job = A.Job()
    job.start(["--help"], "help")
    for _ in range(100):
        if not job.running():
            break
        import time
        time.sleep(0.1)
    st = job.state()
    assert st["returncode"] == 0 and any("control panel" in line for line in st["lines"])
    assert st["lines"][-1] == "Finished."
    # a chain (score = review-import then analyze) stops at the first failing command
    job.start([["no-such-command"], ["--help"]], "chain")
    for _ in range(100):
        if not job.running():
            break
        time.sleep(0.1)
    st = job.state()
    assert st["returncode"] != 0 and sum(line.startswith("$ ") for line in st["lines"]) == 1


def test_legacy_excel_migration(tmp_path):
    from bench.review import export_sheet
    from openpyxl import load_workbook
    from bench.review import SHOWN_FIELDS
    norm = _norm(2)
    for f in SHOWN_FIELDS:
        if f not in norm.columns:
            norm[f] = None
    rows = _rows(norm)
    export_sheet(norm, rows, tmp_path / "review")
    path = tmp_path / "review" / "review_sheet.xlsx"
    wb = load_workbook(path)
    t, p = wb["Truth"], wb["Providers"]
    th, ph = [c.value for c in t[1]], [c.value for c in p[1]]
    t.cell(2, th.index("truth_city") + 1, "Austin")
    t.cell(2, th.index("truth_notes") + 1, "[Claude research] company site")
    p.cell(2, ph.index("industry_verdict") + 1, "wrong")
    wb.save(path)
    store = RS.ReviewStore(tmp_path / "review")
    stats = RS.prepare(store, norm, rows, legacy_sheet=path)
    assert stats["migrated"] == 1
    c = store.data["companies"]["H000"]
    assert c["truth"]["city"] == "Austin" and c["status"] == "claude"
    label = p.cell(2, ph.index("provider_label") + 1).value
    assert store.data["answers"]["H000"][label]["industry"] == "wrong"


def test_reference_answer_key_dataset(tmp_path):
    norm = _norm(2)
    rows = _rows(norm)
    rows[0].update({"truth_country": "United States", "truth_city": "Austin", "truth_employees": "79",
                    "source": "answer key"})
    store = RS.ReviewStore(tmp_path / "review")
    st = RS.prepare(store, norm, rows)
    assert st["reference"] == 1 and store.data["companies"]["H000"]["status"] == "reference"


# ---------------------------------------------------------------- subsidiaries and rebrands
def test_identity_table(tmp_path):
    ds = tmp_path / "d.csv"
    pd.DataFrame([
        {"row_id": "B1", "segment": "subsidiary", "company_name": "Instagram", "parent_names": "Meta;Facebook",
         "parent_domains": "meta.com", "old_names": "", "old_domains": ""},
        {"row_id": "N1", "segment": "rebrand", "company_name": "X", "parent_names": "", "parent_domains": "",
         "old_names": "Twitter", "old_domains": "twitter.com"},
        {"row_id": "N2", "segment": "rebrand", "company_name": "Zoom Communications", "parent_names": "",
         "parent_domains": "", "old_names": "Zoom Video Communications", "old_domains": "zoom.us"},
    ]).to_csv(ds, index=False)
    df = pd.DataFrame([
        {"row_id": "B1", "segment": "subsidiary", "provider": "p", "status": "found", "name": "Meta Platforms, Inc.", "domain": "meta.com"},
        {"row_id": "B1", "segment": "subsidiary", "provider": "q", "status": "found", "name": "Instagram", "domain": "instagram.com"},
        {"row_id": "N1", "segment": "rebrand", "provider": "p", "status": "found", "name": "Twitter", "domain": "twitter.com"},
        {"row_id": "N1", "segment": "rebrand", "provider": "q", "status": "found", "name": "X Corp.", "domain": "x.com"},
        {"row_id": "N2", "segment": "rebrand", "provider": "p", "status": "found", "name": "Zoom Video Communications, Inc.", "domain": "zoom.us"},
        {"row_id": "N2", "segment": "rebrand", "provider": "q", "status": "found", "name": "Zoom Communications", "domain": "zoom.com"},
    ])
    t = identity_table(df, ds).set_index(["segment", "provider"])
    assert t.loc[("subsidiary", "p"), "named_parent_pct"] == 100.0
    assert t.loc[("subsidiary", "q"), "named_the_company_pct"] == 100.0
    assert t.loc[("rebrand", "p"), "named_old_name_pct"] == 100.0
    assert t.loc[("rebrand", "q"), "named_the_company_pct"] == 100.0


def test_dataset_v2_segments():
    d = pd.read_csv(ROOT / "data" / "domains.csv", dtype=str).fillna("")
    assert d.row_id.is_unique and d.clean_domain.is_unique
    assert (d.segment == "subsidiary").sum() == 40 and (d.segment == "rebrand").sum() == 40
    hc = d[d.hand_check == "1"].groupby("segment").size()
    assert (hc == 15).all() and len(hc) == 7
    assert (d.loc[d.segment == "subsidiary", "parent_names"] != "").all()
    assert (d.loc[d.segment == "rebrand", "old_names"] != "").all()
    # our own random sample ships with the project
    rm = pd.read_csv(ROOT / "data" / "random_majestic.csv", dtype=str)
    assert len(rm) == 500 and rm.clean_domain.is_unique and rm.row_id.is_unique
    assert not set(rm.clean_domain) & set(d.clean_domain) and rm.source.str.contains("CC BY 3.0").all()
    # CompanyEnrich's exact list is downloaded on demand (not in the repo); check the converter instead
    import importlib.util
    spec = importlib.util.spec_from_file_location("grd", ROOT / "tools" / "get_random_domains.py")
    grd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(grd)
    rows = grd.build("domain\nExample.com\nexample.com\nfoo.com\n")
    assert [r["clean_domain"] for r in rows] == ["example.com", "foo.com"] and rows[1]["row_id"] == "Z002"
    c = pd.read_csv(ROOT / "data" / "calibration_openbenchmarks.csv")
    assert len(c) == 10 and c.truth_city.notna().all()


def test_make_random_domains_offline():
    """Our Majestic sample: CompanyEnrich's filters and diversity rule, fixed seed, only resolving domains."""
    import importlib.util
    import random
    import string
    from collections import Counter
    spec = importlib.util.spec_from_file_location("mrd", ROOT / "tools" / "make_random_domains.py")
    mrd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mrd)
    r = random.Random(1)
    names = set()
    while len(names) < 6000:
        names.add("".join(r.choice(string.ascii_lowercase) for _ in range(r.randint(2, 10)))
                  + r.choice([".com", ".com", ".org", ".de"]))
    csv_text = "GlobalRank,TldRank,Domain,TLD\n" + "\n".join(
        f"{i},{i},{d},x" for i, d in enumerate(sorted(names) + ["ab1.com", "x-y.com", "a.b.com", "apple.com"], 1))
    maj = mrd.read_majestic(csv_text.encode())
    mirror = mrd.read_majestic(b"global_rank,tld_rank,domain,tld\n1,1,google.com,com\n")   # GitHub mirror columns
    assert mirror == [("google.com", 1)]
    live = {d for d, _ in maj if sum(map(ord, d)) % 10 < 7}          # ~70% "resolve"

    async def fake_dns(d, sem):
        return d in live
    rows, st = mrd.build(maj, {"apple.com"}, 300, 2026, True, fake_dns)
    again, _ = mrd.build(maj, {"apple.com"}, 300, 2026, True, fake_dns)
    doms = [x["clean_domain"] for x in rows]
    assert len(doms) == 300 and doms == [x["clean_domain"] for x in again]          # same seed, same list
    assert all(mrd.is_valid_com(d) and d in live for d in doms) and "apple.com" not in doms
    assert max(Counter(d[:2] for d in doms).values()) <= 3
    assert st["dns_checked"] > 300 and "CC BY 3.0" in rows[0]["source"]
    assert not mrd.is_valid_com("ab1.com") and not mrd.is_valid_com("x-y.com") and not mrd.is_valid_com("a.b.com")
