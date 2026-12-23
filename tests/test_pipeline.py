"""Offline end-to-end test: fake APIs (httpx.MockTransport), real adapters and pipeline.

Run:  python -m pytest -q
"""
import asyncio
import json
import re
import sys
from pathlib import Path

import httpx
import pandas as pd
import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bench import fetch as fetch_mod  # noqa: E402
from bench.analyze import build_normalized, run_analysis  # noqa: E402
from bench.providers import REGISTRY  # noqa: E402
from bench.review import export_sheet, import_sheet, score_field  # noqa: E402
from bench.schema import employees_to_bucket  # noqa: E402

KNOWN = {"acme.com", "globex.de", "initech.com.tr"}
FLAKY = {"flaky.io"}          # 429 once, then OK
BROKEN = {"broken.io"}        # always 500
calls = {"n": 0, "flaky": 0}


def fake_api(request: httpx.Request) -> httpx.Response:
    calls["n"] += 1
    host, url = request.url.host, request.url
    if host == "api.companyenrich.com":
        d = url.params["domain"]
    elif host == "api.exa.ai":
        d = re.search(r"website (\S+)", json.loads(request.content)["query"]).group(1)
    else:  # thecompaniesapi
        d = url.path.rsplit("/", 1)[-1]
    if d in BROKEN:
        return httpx.Response(500, json={"error": "boom"})
    if d in FLAKY and calls["flaky"] == 0:
        calls["flaky"] += 1
        return httpx.Response(429, json={"title": "slow down"})
    found = d in KNOWN or d in FLAKY

    if host == "api.companyenrich.com":
        if not found:
            return httpx.Response(404, json={"title": "Not Found"})
        return httpx.Response(200, json={
            "id": "x", "name": d.split(".")[0].title() + " Inc.", "domain": d, "website": f"https://{d}",
            "logoUrl": "", "updatedAt": "2026-01-01", "employees": "11-50", "reportedEmployees": "51-200", "industry": "Software",
            "foundedYear": 2010, "location": {"country": {"code": "US", "name": "United States"},
                                              "city": {"id": 1, "name": "Austin"}},
            "socials": {"linkedinUrl": f"https://www.linkedin.com/company/{d.split('.')[0]}/"}})
    if host == "api.exa.ai":
        assert request.headers["x-api-key"] == "test-key"
        content = {"company_found": found, "name": d.split(".")[0].title() if found else "",
                   "domain": d if found else "", "employee_count": 120 if found else 0,
                   "industry": "Software" if found else "", "hq_country": "United States" if found else "",
                   "hq_city": "Austin" if found else "", "founded_year": 2010 if found else 0,
                   "linkedin_url": f"https://www.linkedin.com/company/{d.split('.')[0]}" if found else "",
                   "description": "x" if found else ""}
        return httpx.Response(200, json={"requestId": "r1", "results": [],
                                         "output": {"content": content, "grounding": []},
                                         "costDollars": {"total": 0.012}})
    # thecompaniesapi: empty object when not found
    if not found:
        return httpx.Response(200, json={})
    return httpx.Response(200, json={
        "about": {"name": d.split(".")[0].title(), "totalEmployees": "200-500", "yearFounded": 2011,
                  "industries": ["software"]},
        "domain": {"domain": d}, "locations": {"headquarters": {"country": {"name": "Germany"}}},
        "socials": {"linkedin": {"url": None}}})


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_mod, "_backoff", lambda a, r: 0)
    calls.update(n=0, flaky=0)
    domains = sorted(KNOWN | FLAKY | BROKEN | {"nobody.com", "ghost.net"})
    rows = [{"row_id": f"T{i:03d}", "segment": "large" if i % 2 else "startup", "company_name": d,
             "input_value": d, "clean_domain": d, "country": "", "hand_check": i < 4,
             "ref_team_size": "", "ref_location": "", "ref_industry": ""} for i, d in enumerate(domains)]
    settings = {"requests_per_minute": 0, "concurrency": 2, "timeout_s": 5, "max_retries": 2}
    providers = [REGISTRY[n]("test-key", settings) for n in ("companyenrich", "exa", "thecompaniesapi")]
    cfg = {"input_column": "input_value", "order_seed": 1, "providers": {}}
    transport = httpx.MockTransport(fake_api)
    return rows, providers, cfg, tmp_path, transport


def test_fetch_resume_analyze_review(setup):
    rows, providers, cfg, rd, transport = setup

    res = asyncio.run(fetch_mod.fetch_all(providers, rows, rd, cfg, transport=transport))
    for name, r in res.items():
        assert r["found"] == 4, (name, r)          # 3 known + flaky (after retry)
        assert r["error"] == 1, (name, r)          # broken.io
        assert r["not_found"] == 2, (name, r)

    rec = json.loads((rd / "raw" / "companyenrich" / "T002.json").read_text())
    assert rec["status"] in ("found", "not_found", "error") and rec["latency_ms"] is not None
    assert "test-key" not in json.dumps(rec)          # keys never stored

    # resume: only the errored rows are called again
    before = calls["n"]
    res2 = asyncio.run(fetch_mod.fetch_all(providers, rows, rd, cfg, transport=transport))
    assert all(r["skipped"] == 6 and r["called"] == 1 for r in res2.values())
    assert calls["n"] - before == 3 * 3              # 3 providers x (1 + 2 retries) on broken.io

    df = build_normalized(rows, [p.name for p in providers], rd)
    ce = df[(df.provider == "companyenrich") & (df.clean_domain == "acme.com")].iloc[0]
    assert ce["employees_range"] == "51-200" and ce["employees_alt"] == "11-50" and ce["country"] == "United States"
    assert ce["linkedin_url"] == "linkedin.com/company/acme" and ce["domain_match"]
    db = df[(df.provider == "exa") & (df.clean_domain == "acme.com")].iloc[0]
    assert db["employees_range"] == "51-200" and db["founded_year"] == 2010 and db["domain_match"]
    tca = df[(df.provider == "thecompaniesapi") & (df.clean_domain == "acme.com")].iloc[0]
    assert tca["employees_range"] == "201-500" and pd.isna(tca["linkedin_url"])

    tables = run_analysis(df, rd / "results", ["name", "employees_range", "linkedin_url"])
    cov = tables["coverage"].set_index(["segment", "provider"])
    assert cov.loc[("ALL", "exa"), "found"] == 4
    fr = tables["fill_rate"].set_index(["provider", "field"])
    assert fr.loc[("thecompaniesapi", "linkedin_url"), "fill_rate_of_found_pct"] == 0
    assert (rd / "results" / "summary.md").exists()

    # review round trip
    df.to_csv(rd / "normalized.csv", index=False, encoding="utf-8-sig")
    path = export_sheet(pd.read_csv(rd / "normalized.csv", encoding="utf-8-sig"), rows, rd / "review")
    wb = load_workbook(path)
    t = wb["Truth"]
    head = [c.value for c in t[1]]
    for r in range(2, t.max_row + 1):
        name = t.cell(r, head.index("company_name") + 1).value
        t.cell(r, head.index("truth_name") + 1, name.split(".")[0].title())
        t.cell(r, head.index("truth_employees") + 1, 150)
        t.cell(r, head.index("truth_country") + 1, "USA")
    p = wb["Providers"]
    ph = [c.value for c in p[1]]
    for r in range(2, p.max_row + 1):
        p.cell(r, ph.index("industry_verdict") + 1, "correct")
    wb.save(path)
    acc = import_sheet(path, rd / "review" / "blind_key.json", rd / "results").set_index(["provider", "field"])
    assert acc.loc[("companyenrich", "country"), "wrong"] == 0
    assert acc.loc[("thecompaniesapi", "country"), "correct"] == 0     # said Germany
    assert acc.loc[("thecompaniesapi", "employees"), "wrong"] >= 1     # 201-500 vs 150


def test_halt_on_out_of_credits(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_mod, "_backoff", lambda a, r: 0)
    transport = httpx.MockTransport(lambda req: httpx.Response(402, json={"title": "Payment Required"}))
    p = REGISTRY["companyenrich"]("k", {"requests_per_minute": 0, "concurrency": 1, "max_retries": 2})
    rows = [{"row_id": f"R{i}", "input_value": f"x{i}.com", "hand_check": False} for i in range(10)]
    res = asyncio.run(fetch_mod.fetch_provider(p, rows, tmp_path, "input_value", transport=transport))
    assert res["called"] == 1 and "402" in res["halt_reason"]


def test_budget_guard(tmp_path, monkeypatch):
    transport = httpx.MockTransport(fake_api)
    p = REGISTRY["companyenrich"]("k", {"requests_per_minute": 0, "concurrency": 1})
    rows = [{"row_id": f"R{i}", "input_value": d, "hand_check": False} for i, d in enumerate(sorted(KNOWN))]
    res = asyncio.run(fetch_mod.fetch_provider(p, rows, tmp_path, "input_value", max_found=2, transport=transport))
    assert res["found"] == 2 and "budget" in res["halt_reason"]


@pytest.mark.parametrize("value,bucket", [
    ("1-10", "1-10"), ("200-500", "201-500"), ("201-500", "201-500"), ("1K-5K", "1001-5000"),
    ("over-10K", "10001+"), ("10001+", "10001+"), (350, "201-500"), ("5001-10,000", "5001-10000"),
    ("51 - 200 employees", "51-200"), (None, None), ("unknown", None),
])
def test_employee_buckets(value, bucket):
    assert employees_to_bucket(value) == bucket


def test_scoring_rules():
    assert score_field("name", "Acme, Inc.", "ACME") == "correct"
    assert score_field("name", "Globex GmbH", "Initech") == "wrong"
    assert score_field("country", "TR", "Türkiye") == "correct"
    assert score_field("country", "United States of America", "USA") == "correct"
    assert score_field("city", "İstanbul", "Istanbul") == "correct"
    assert score_field("linkedin_url", "https://www.linkedin.com/company/acme/", "linkedin.com/company/acme") == "correct"
    assert score_field("employees", "51-200", "120") == "correct"
    assert score_field("employees", "201-500", "120") == "wrong"
    assert score_field("founded_year", "d2010-03-01", 2010) == "correct"
    assert score_field("founded_year", None, 2010) == "missing"
    assert score_field("founded_year", 2010, None) == "no_truth"


# ---------------------------------------------------------------- real responses from the first live run
FIX = ROOT / "tests" / "fixtures"


def _body(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))["body"]


def test_real_thecompaniesapi_responses():
    tca = REGISTRY["thecompaniesapi"]("", {})
    h = tca.normalize(_body("tca_R013.json"))
    assert h["country"] == "Germany" and h["city"] == "Espelkamp"
    assert h["employees_range"] == "1001-5000" and h["employees_exact"] == 1250
    assert h["linkedin_url"] == "linkedin.com/company/59173" and h["phone"] == "(773) 761-4100"
    w = tca.normalize(_body("tca_R014.json"))
    assert w["country"] is None and w["industry"] is None and w["phone"] == "+49 5231 14-0"
    assert tca.classify(404, _body("tca_S005.json")) == "not_found"
    assert tca.classify(200, _body("tca_X009.json")) == "found"


def test_real_companyenrich_responses():
    ce = REGISTRY["companyenrich"]("", {})
    w = ce.normalize(_body("ce_R014.json"))
    # headcount: reported (agreed default) -> reportedEmployees is THE headcount, the estimate is kept as alt
    assert w["employees_range"] == "1001-5000" and w["employees_alt"] == "11-50"
    assert ce.extras(_body("ce_R014.json"))["x_headcount_source"] == "reported"
    est = REGISTRY["companyenrich"]("", {"headcount": "estimate"}).normalize(_body("ce_R014.json"))
    assert est["employees_range"] == "11-50" and est["employees_alt"] == "1001-5000"
    # reportedEmployees missing -> stays empty (both figures recorded, never mixed) ...
    body = dict(_body("ce_R014.json")); body.pop("reportedEmployees", None)
    n = ce.normalize(body)
    assert n["employees_range"] is None and n["employees_alt"] == "11-50"
    # ... unless the fallback is switched on, which is then recorded
    fb = REGISTRY["companyenrich"]("", {"headcount_fallback": True})
    assert fb.normalize(body)["employees_range"] == "11-50"
    assert fb.extras(body)["x_headcount_source"] == "fallback_estimate"
    assert w["linkedin_url"] == "linkedin.com/company/weidmüller-interface-gmbh-&-co.-kg"
    a = ce.normalize(_body("ce_X008.json"))
    assert a["domain"] == "atom.com"   # beatdeck.com resolved to a different company


def test_usable_coverage_and_numeric_linkedin():
    from bench.analyze import coverage_table
    df = pd.DataFrame([
        {"segment": "x", "provider": "p", "status": "found", "domain_match": True,
         "employees_range": "1-10", "industry": "a", "country": "b", "linkedin_url": None, "founded_year": None},
        {"segment": "x", "provider": "p", "status": "found", "domain_match": True,
         "employees_range": None, "industry": None, "country": None, "linkedin_url": None, "founded_year": None},
    ])
    cov = coverage_table(df).set_index("segment").loc["ALL"]
    assert cov["found"] == 2 and cov["usable"] == 1
    assert score_field("linkedin_url", "https://www.linkedin.com/company/59173", "linkedin.com/company/harting") == "unverifiable"


# ---------------------------------------------------------------- portability
def test_providers_auto_enable_by_key(monkeypatch):
    from bench.config import enabled_providers
    cfg = {"providers": {"companyenrich": {"enabled": "auto"}, "thecompaniesapi": {"enabled": "auto"},
                         "exa": {"enabled": False}}}
    for k in ("COMPANYENRICH_API_KEY", "THECOMPANIESAPI_API_KEY", "EXA_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit, match="No provider has an API key"):
        enabled_providers(cfg)
    monkeypatch.setenv("THECOMPANIESAPI_API_KEY", "k1")
    monkeypatch.setenv("EXA_API_KEY", "k2")              # has a key but is switched off
    assert [p.name for p in enabled_providers(cfg)] == ["thecompaniesapi"]


def test_review_export_keeps_typed_answers(setup):
    rows, providers, cfg, rd, transport = setup
    asyncio.run(fetch_mod.fetch_all(providers[:2], rows, rd, cfg, transport=transport))
    df = build_normalized(rows, ["companyenrich", "exa"], rd)
    path = export_sheet(df, rows, rd / "review")
    wb = load_workbook(path)
    t = wb["Truth"]; th = [c.value for c in t[1]]
    t.cell(2, th.index("truth_country") + 1, "Turkey")
    p = wb["Providers"]; ph = [c.value for c in p[1]]
    key = json.loads((rd / "review" / "blind_key.json").read_text())
    rid, label = p.cell(2, 1).value, p.cell(2, ph.index("provider_label") + 1).value
    p.cell(2, ph.index("industry_verdict") + 1, "wrong")
    wb.save(path)
    typed_for = key[rid][label]

    # a new provider joins -> export again
    asyncio.run(fetch_mod.fetch_all(providers, rows, rd, cfg, transport=transport))
    df = build_normalized(rows, ["companyenrich", "exa", "thecompaniesapi"], rd)
    export_sheet(df, rows, rd / "review")
    assert export_sheet.carried["truth"] == 1 and export_sheet.carried["providers"] == 1
    assert any((rd / "review" / "backups").glob("review_sheet-*.xlsx"))
    wb = load_workbook(rd / "review" / "review_sheet.xlsx")
    t = wb["Truth"]; assert t.cell(2, th.index("truth_country") + 1).value == "Turkey"
    key = json.loads((rd / "review" / "blind_key.json").read_text())
    p = wb["Providers"]
    kept = [r for r in p.iter_rows(min_row=2, values_only=True)
            if r[0] == rid and key[rid][r[ph.index("provider_label")]] == typed_for]
    assert kept and kept[0][ph.index("industry_verdict")] == "wrong"
    assert p.max_row - 1 == len([r for r in rows if r["hand_check"]]) * 3


def test_exa_modes_and_request_budget(tmp_path):
    exa = REGISTRY["exa"]("k", {})
    req = exa.build_request("https://www.acme.com/about")
    assert req.method == "POST" and req.json["type"] == "deep" and len(req.json["outputSchema"]["properties"]) <= 10
    # company_found=false or an empty name -> not found; content as JSON string is accepted
    assert exa.classify(200, {"output": {"content": {"company_found": False, "name": ""}}}) == "not_found"
    assert exa.classify(200, {"output": {"content": '{"company_found": true, "name": "Acme", "employee_count": 40}'}}) == "found"
    n = exa.normalize({"output": {"content": {"company_found": True, "name": "Acme", "employee_count": 40,
                                              "hq_country": "Germany", "founded_year": 0}}})
    assert n["employees_range"] == "11-50" and n["country"] == "Germany" and n["founded_year"] is None
    assert exa.classify(402, {"error": "out of credits"}) == "halt"

    ent = REGISTRY["exa"]("k", {"mode": "entities"})
    assert ent.build_request("ACME.com").json["includeDomains"] == ["acme.com"]
    body = {"results": [{"url": "https://acme.com/", "entities": [{"type": "company", "properties": {
        "name": "Acme", "foundedYear": 2001, "workforce": {"total": 300},
        "headquarters": {"city": "Berlin", "country": "Germany"}}}]}]}
    n = ent.normalize(body)
    assert ent.classify(200, body) == "found" and n["employees_range"] == "201-500" and n["domain"] == "acme.com"

    # max_requests counts every response (Exa charges for misses too)
    transport = httpx.MockTransport(fake_api)
    p = REGISTRY["exa"]("test-key", {"requests_per_minute": 0, "concurrency": 1, "max_requests": 2})
    rows = [{"row_id": f"R{i}", "input_value": d, "hand_check": False} for i, d in enumerate(["x.io", "y.io", "acme.com"])]
    res = asyncio.run(fetch_mod.fetch_provider(p, rows, tmp_path, "input_value", transport=transport))
    assert res["called"] == 2 and "max_requests" in res["halt_reason"]


def test_stats_helpers():
    from bench.stats import bootstrap_median_ci, mcnemar_exact, wilson_ci
    assert wilson_ci(50, 100) == (40.4, 59.6)
    assert wilson_ci(100, 100)[1] == 100.0 and wilson_ci(0, 0) == (None, None)
    assert mcnemar_exact(0, 0) is None
    assert mcnemar_exact(5, 5) == 1.0
    assert mcnemar_exact(219, 10) < 1e-6
    lo, hi = bootstrap_median_ci([100, 200, 300, 400, 500] * 20)
    assert lo <= 300 <= hi
    assert bootstrap_median_ci([1, 2, 3]) == bootstrap_median_ci([1, 2, 3])   # seeded = repeatable


def test_outcomes_ranking_and_full_report(tmp_path):
    """End to end: fake fetch -> analyze with report -> verdicts change verified coverage."""
    import pandas as pd
    from bench.analyze import build_normalized, run_analysis
    from bench.report import build_report, outcome_table, paired_tests
    transport = httpx.MockTransport(fake_api)
    providers = [REGISTRY[n]("test-key", {"requests_per_minute": 0, "concurrency": 1})
                 for n in ("companyenrich", "exa", "thecompaniesapi")]
    rows = [{"row_id": f"R{i}", "segment": seg, "company_name": d, "input_value": d, "clean_domain": d,
             "hand_check": i < 2}
            for i, (d, seg) in enumerate([("acme.com", "large"), ("globex.io", "startup"),
                                          ("missing.dev", "defunct"), ("acme-old.com", "defunct")])]
    for p in providers:
        asyncio.run(fetch_mod.fetch_provider(p, rows, tmp_path, "input_value", transport=transport))
    names = [p.name for p in providers]
    df = build_normalized(rows, names, tmp_path, {})
    assert "x_cost_usd" in df.columns and df.loc[df.provider == "exa", "x_cost_usd"].notna().all()
    assert "x_raw_employees_exact" in df.columns   # original headcount text kept next to the bucket
    # pretend exa answered acme-old.com with another domain and it was checked as the acquirer
    df.loc[(df.provider == "exa") & (df.row_id == "R3"), ["status", "domain_match"]] = ["found", False]
    verdicts = pd.DataFrame([{"row_id": "R3", "provider": "exa", "mismatch_verdict": "acquirer"}])
    o = outcome_table(df, verdicts).set_index("provider")
    assert o.loc["exa", "acquirer"] == 1 and o.loc["exa", "verified_found"] == o.loc["exa", "found"]
    wrong = verdicts.assign(mismatch_verdict="wrong_company")
    assert outcome_table(df, wrong).set_index("provider").loc["exa", "verified_found"] == o.loc["exa", "found"] - 1
    pt = paired_tests(df, verdicts, "companyenrich")
    assert set(pt.comparison) == {"companyenrich vs exa", "companyenrich vs thecompaniesapi"}

    cfg = {"providers": {}, "report": {"ranking_weights": {"coverage": 0.5, "accuracy": 0.3, "fill_rate": 0.2}}}
    out = tmp_path / "results"
    fields = ["name", "employees_range", "industry", "country", "linkedin_url", "founded_year", "phone", "revenue"]
    basic = run_analysis(df, out, fields)
    fr = basic["fill_rate"].set_index(["provider", "field"])
    assert fr.loc[("exa", "phone"), "fill_rate_of_found_pct"] == "n/a"      # Exa doesn't offer phone
    ds = tmp_path / "domains.csv"
    ds.write_text("row_id\nR0\n")
    t = build_report(df, basic, cfg, tmp_path, out, ds, fields, ["employees_range", "industry", "country"], 2)
    for f in ("report.html", "methodology.md", "manifest.json", "outcomes.csv", "ranking.csv",
              "charts/1_verified_coverage.png", "charts/5_fill_rate.png", "charts/7_overall_score.png",
              "headcount.csv"):
        assert (out / f).exists(), f
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "Verified coverage" in html and "test-key" not in html
    assert "accuracy" in (out / "methodology.md").read_text(encoding="utf-8")   # skipped-metric note
    rk = t["ranking"]
    assert list(rk["rank"]) == [1, 2, 3] and "accuracy_score" not in rk.columns
