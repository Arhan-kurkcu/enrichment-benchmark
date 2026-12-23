"""Company enrichment benchmark - command line entry point.

  python benchmark.py app                              (control panel in your browser: keys, fetch, analyze, results)
  python benchmark.py check                            (is everything set up? which providers will run?)
  python benchmark.py run                              (fetch + analyze + review sheet, all in one)

  python benchmark.py fetch          --run main [--providers a,b] [--limit 10] [--segment large] [--hand-check-only]
  python benchmark.py status         --run main
  python benchmark.py analyze        --run main            (normalize + coverage / latency / fill rate)
  python benchmark.py review         --run main            (the hand-check website)
  python benchmark.py review-import  --run main            (score the hand-check -> accuracy, tiers)
  python benchmark.py validate-domains                     (DNS / website check of the dataset, free)

Run `python benchmark.py <command> -h` for every option.
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 9):
    sys.exit(f"Python 3.9 or newer is required (this is {sys.version.split()[0]}). Install it from python.org.")

# Never crash on a character the console can't show (Windows code pages, redirected output)
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

try:
    import httpx, pandas, yaml, openpyxl, dotenv  # noqa: E401,F401
except ImportError as _e:
    sys.exit(f"Missing package '{_e.name}'. Run:  pip install -r requirements.txt  "
             "(or use run_benchmark.bat / run_benchmark.sh, which do it for you)")

import argparse
import asyncio
import json
import platform
from pathlib import Path
from datetime import datetime, timezone

from bench.analyze import build_normalized, run_analysis
from bench.config import ENV_STATUS, ROOT, enabled_providers, load_config, load_dataset, provider_status, run_dir
from bench.fetch import fetch_all, load_record


def select_rows(rows, args):
    if getattr(args, "segment", None):
        rows = [r for r in rows if r["segment"] in args.segment.split(",")]
    if getattr(args, "hand_check_only", False):
        rows = [r for r in rows if r["hand_check"]]
    if getattr(args, "rows", None):
        wanted = set(args.rows.split(","))
        rows = [r for r in rows if r["row_id"] in wanted]
    return rows


def providers_in_run(cfg, rd, only):
    if only:
        return only
    names = [p.name for p in enabled_providers(cfg, need_keys=False)]
    raw = rd / "raw"
    if raw.exists():
        names += [d.name for d in raw.iterdir() if d.is_dir() and d.name not in names]
    return names


def cmd_fetch(cfg, args):
    only = args.providers.split(",") if args.providers else None
    providers = enabled_providers(cfg, only)
    rows = select_rows(load_dataset(cfg), args)
    if args.limit:
        from bench.fetch import order_rows
        rows = order_rows(rows, cfg.get("order_seed", 1234))[: args.limit]
    if args.input_column:
        cfg["input_column"] = args.input_column
    rd = run_dir(cfg, args.run)
    print(f"Run '{args.run}': {len(rows)} rows x {len(providers)} providers "
          f"({', '.join(p.name for p in providers)}), sending column '{cfg['input_column']}'")
    for p in providers:
        s = p.settings
        mins = len(rows) / s["requests_per_minute"] if s["requests_per_minute"] else 0
        print(f"  {p.name:<16} {s['requests_per_minute']} req/min, concurrency {s['concurrency']}"
              f"  -> up to ~{mins:.1f} min for new rows")
    refetch = [x for x in (getattr(args, "refetch", None) or "").split(",") if x]
    from bench.fetch import plan
    for p in plan(providers, rows, rd, cfg, refetch, retry_errors=not args.no_retry_errors):
        print(f"  {p['provider']:<16} to request {p['to_request']:>4} (already saved {p['already_saved']:>4})"
              f" -> {p['max_cost']}")
    if args.dry_run:
        print("Dry run: nothing was called.")
        return

    meta_path = rd / "run_meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"sessions": []}
    session = {"started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "providers": [p.name for p in providers], "rows": len(rows),
               "settings": {p.name: {k: v for k, v in p.settings.items()} for p in providers},
               "python": sys.version.split()[0], "platform": platform.platform()}
    if refetch:
        print(f"Re-requesting saved rows for: {', '.join(refetch)} (old answers -> raw_previous/)")
    results = asyncio.run(fetch_all(providers, rows, rd, cfg, retry_errors=not args.no_retry_errors,
                                    refetch=refetch))
    session["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    session["results"] = results
    meta["sessions"].append(session)
    meta_path.write_text(json.dumps(meta, indent=1, default=str), encoding="utf-8")

    print("\nDone.")
    for name, r in results.items():
        line = (f"  {name:<16} called {r['called']:>4} | found {r['found']:>4} | not found {r['not_found']:>4}"
                f" | errors {r['error']:>3} | skipped (already saved) {r['skipped']:>4}")
        print(line)
        if r.get("halt_reason"):
            print(f"  !! {name} stopped early: {r['halt_reason']}")


def cmd_status(cfg, args):
    rd = run_dir(cfg, args.run)
    rows = load_dataset(cfg)
    for name in providers_in_run(cfg, rd, None):
        counts = {}
        for r in rows:
            rec = load_record(rd, name, r["row_id"])
            k = rec["status"] if rec else "not_attempted"
            counts[k] = counts.get(k, 0) + 1
        print(f"  {name:<16} " + "  ".join(f"{k}: {v}" for k, v in sorted(counts.items())))


def cmd_analyze(cfg, args):
    from bench.analyze import USABLE_FIELDS, USABLE_MIN
    from bench.report import build_report
    rd = run_dir(cfg, args.run)
    explicit = args.providers.split(",") if args.providers else None
    names = providers_in_run(cfg, rd, explicit)
    rows = load_dataset(cfg)
    df_all = build_normalized(rows, names, rd, cfg.get("providers") or {})
    if not df_all["status"].isin(["found", "not_found", "error"]).any():
        raise SystemExit(f"No saved API results in {rd} yet - run `python benchmark.py fetch` first.")
    df_all.to_csv(rd / "normalized.csv", index=False, encoding="utf-8-sig")  # -sig: Excel shows ç, ş, ü correctly
    if args.exclude_segment:
        df_all = df_all[~df_all["segment"].isin(args.exclude_segment.split(","))]
    fields = cfg.get("fill_rate_fields") or ["name", "employees_range", "employees_alt", "industry", "country",
                                              "city", "linkedin_url", "founded_year", "revenue", "description"]
    usable_fields = cfg.get("usable_fields") or USABLE_FIELDS
    usable_min = cfg.get("usable_min_fields") or USABLE_MIN

    # Providers listed under report.side_providers (e.g. one that only covered part of the dataset)
    # are left out of the main comparison and compared separately, so they don't shrink it.
    side = [] if explicit else [p for p in (cfg.get("report") or {}).get("side_providers") or [] if p in names]
    main = [n for n in names if n not in side]
    jobs = [(args.out or "results", main, "")]
    if side:
        jobs.append(((args.out or "results") + "_with_" + "_".join(side), names,
                     f"Side comparison: {', '.join(side)} only covered part of the dataset, so this comparison "
                     "is limited to the domains every provider answered."))
        jobs[0] = (jobs[0][0], main, f"Not in this comparison: {', '.join(side)} (see the separate "
                   f"`{jobs[1][0]}` folder, which uses only the domains it covered).")
    compared_by_folder = {}
    for folder, provs, note in jobs:
        df = df_all[df_all["provider"].isin(provs)]
        out = rd / folder
        basic = run_analysis(df, out, fields, common_only=not args.all_rows,
                             usable_fields=usable_fields, usable_min=usable_min)
        compared = df[df["row_id"].isin(_common_ids(df, args))]
        compared_by_folder[folder] = compared
        if not args.no_report:
            build_report(compared, basic, cfg, rd, out, ROOT / cfg["dataset"], fields, usable_fields,
                         usable_min, side_note=note)
        print(f"Wrote {out}/")
    if side and not args.no_report:
        # the partial provider(s) also appear in the MAIN report.html, in their own section
        from bench.report import insert_section, side_section_html
        side_folder = jobs[1][0]
        insert_section(rd / jobs[0][0] / "report.html",
                       side_section_html(rd / side_folder, compared_by_folder[side_folder], side, cfg,
                                         usage_df=df_all,
                                         main_rows=compared_by_folder[jobs[0][0]]["row_id"].nunique()))
    print(f"Wrote {rd / 'normalized.csv'}\n")
    main_out = rd / jobs[0][0]
    print((main_out / "summary.md").read_text(encoding="utf-8"))
    if not args.no_report:
        print(f"Full report with charts: {main_out / 'report.html'}  (open it in a browser)")


def _common_ids(df, args):
    from bench.analyze import _attempted_everywhere
    if args.all_rows:
        return set(df.loc[df["status"] != "not_attempted", "row_id"])
    return _attempted_everywhere(df)


def _review_inputs(cfg, args):
    import pandas as pd
    from bench.review_store import ReviewStore
    rd = run_dir(cfg, args.run)
    norm_path = rd / "normalized.csv"
    if not norm_path.exists():
        raise SystemExit("Run `python benchmark.py analyze` first (the review page reads its results).")
    norm = pd.read_csv(norm_path, encoding="utf-8-sig", low_memory=False)
    return rd, norm, ReviewStore(rd / "review")


def cmd_review_export(cfg, args):
    """Prepare review/review.json: every hand-check company and every other-website answer.
    Answers already given (also those in an old Excel review sheet) are kept."""
    from bench.review_store import prepare, progress
    rd, norm, store = _review_inputs(cfg, args)
    stats = prepare(store, norm, load_dataset(cfg), legacy_sheet=rd / "review" / "review_sheet.xlsx")
    p = progress(store)
    print(f"Review ready: {rd / 'review' / 'review.json'}")
    if stats["migrated"]:
        print(f"  copied {stats['migrated']} companies' answers from the old Excel sheet (review_sheet.xlsx)")
    print(f"  companies: {p['checked']} checked by you, {p['claude']} pre-filled by Claude, "
          f"{p['reference']} from an answer key, {p['todo']} to do")
    print(f"Open the review page with:  python benchmark.py review --run {args.run}")
    print("Don't open review/blind_key.json until you're done - it reveals which letter is which provider.")


def cmd_review(cfg, args):
    """The hand-check website (separate from the control panel): check companies, then score them."""
    from urllib.parse import quote
    from bench.app import serve
    if not (run_dir(cfg, args.run) / "normalized.csv").exists():
        print(f"Note: run '{args.run}' has no analyzed results yet - in the control panel, run Fetch and Analyze "
              "first. The page lets you pick another run.")
    path = f"/?run={quote(args.run)}" + (f"&dataset={quote(cfg['dataset'])}" if getattr(args, "dataset", None) else "")
    serve(Path(args.config), port=args.port, open_browser=not args.no_browser, start_path=path, mode="review")


def cmd_app(cfg, args):
    """The control panel: keys, fetch / analyze / scoring with a live log, hand-check and results."""
    from bench.app import serve
    serve(Path(args.config), port=args.port, open_browser=not args.no_browser)


def cmd_review_import(cfg, args):
    """Score the hand-check -> results/accuracy.csv, success.csv (with tiers), domain_mismatch*.csv."""
    from bench.review_store import score, write_mismatch, write_results
    rd, norm, store = _review_inputs(cfg, args)
    if not store.path.exists():
        raise SystemExit("No review yet - run `python benchmark.py review` first.")
    include = ("checked", "reference") if args.checked_only else ("claude", "checked", "reference")
    side = (cfg.get("report") or {}).get("side_providers") or []
    folders = {"results": [p for p in sorted(norm["provider"].unique()) if p not in side]}
    if side and set(side) & set(norm["provider"].unique()):
        folders["results_with_" + "_".join(side)] = sorted(norm["provider"].unique())
    for folder, provs in folders.items():
        res = score(store, norm[norm["provider"].isin(provs)], include=include, main_providers=provs)
        write_results(res, rd / folder)
        write_mismatch(store, norm[norm["provider"].isin(provs)], rd / folder)
        if folder == "results":
            a = res["accuracy"]
            print(a[a.field == "ALL_FIELDS"].to_string(index=False))
            if not res["success"].empty:
                print("\nSuccess rate (Openbenchmarks' 5 fields; blank = wrong) and tiers:")
                print(res["success"].to_string(index=False))
    print(f"\nWrote accuracy.csv, success.csv, accuracy_detail.csv in {rd / 'results'}"
          + (" (only companies checked by you)" if args.checked_only else ""))
    print("Run `python benchmark.py analyze` to put them in report.html.")


def cmd_validate(cfg, args):
    from bench.validate import tag_segments, validate
    rows = load_dataset(cfg)
    out = ROOT / "data" / (Path(cfg["dataset"]).stem + "_domain_check.csv")
    res = asyncio.run(validate(rows, out))
    counts = {}
    for r in res:
        counts[r["live_status"]] = counts.get(r["live_status"], 0) + 1
    print(f"Wrote {out}: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    print(f"DNS resolves: {sum(bool(r['dns_ok']) for r in res)} of {len(res)}")
    if args.tag_segments:
        n = tag_segments(ROOT / cfg["dataset"], res)
        print(f"Segments set in {cfg['dataset']}: 'resolves' / 'no_dns' ({n} rows) - coverage by segment "
              "now shows the DNS-resolved set separately (CompanyEnrich's benchmark used only those).")


def cmd_get_random(cfg, args):
    """Download CompanyEnrich's 500 random domains (not included in this project: no licence to copy them)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("get_random_domains", ROOT / "tools" / "get_random_domains.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(ROOT / "data" / "random_domains.csv")


def cmd_make_random(cfg, args):
    """Our own random sample from the Majestic Million (CC BY 3.0), CompanyEnrich's method + a fixed seed."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_random_domains", ROOT / "tools" / "make_random_domains.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(ROOT, size=args.size, seed=args.seed, resolving_only=not args.no_dns_filter, force=args.force,
             snapshot=args.snapshot)


def cmd_check(cfg, args):
    print(f"Python      {sys.version.split()[0]} on {platform.system()} {platform.release()}")
    print(f"Folder      {ROOT}")
    print(f"Keys file   {ENV_STATUS['file'] or 'NOT FOUND - copy .env.example to .env and add your keys'}")
    rows = load_dataset(cfg)
    print(f"Dataset     {cfg['dataset']}  ({len(rows)} rows, {sum(r['hand_check'] for r in rows)} hand-check)")
    print("\nProviders (a provider runs when its key is set, unless config.yaml says enabled: false):")
    for p in provider_status(cfg):
        state = "WILL RUN" if p["will_run"] else ("skipped (enabled: false)" if p["has_key"] else "no key")
        print(f"  {p['name']:<16} {p['env_key']:<26} {'key set' if p['has_key'] else '-':<8} {state}")
    if not any(p["will_run"] for p in provider_status(cfg)):
        print("\nNothing will run yet: add at least one API key to .env")


def cmd_run(cfg, args):
    """Everything in one go: fetch (resumable) -> analyze -> review sheet."""
    args.providers = args.providers if hasattr(args, "providers") else None
    for attr, default in (("limit", None), ("segment", None), ("rows", None), ("hand_check_only", False),
                          ("no_retry_errors", False), ("dry_run", False), ("input_column", None),
                          ("out", None), ("exclude_segment", None), ("all_rows", False),
                          ("no_report", False)):
        if not hasattr(args, attr):
            setattr(args, attr, default)
    cmd_fetch(cfg, args)
    if args.dry_run:
        return
    print("\n=== analyze ===")
    providers_arg = args.providers
    args.providers = None   # analyze every provider saved in this run, not only the ones just fetched
    cmd_analyze(cfg, args)
    args.providers = providers_arg
    print("\n=== hand-check ===")
    cmd_review_export(cfg, args)
    if any(k.startswith("truth_") for k in (load_dataset(cfg) or [{}])[0]):
        # the dataset carries its own answer key (e.g. calibration_openbenchmarks.csv): score it right away
        print("\n=== scoring against the dataset's answer key ===")
        args.checked_only = False
        cmd_review_import(cfg, args)
        args.providers = None
        cmd_analyze(cfg, args)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--dataset", help="use another dataset CSV, e.g. data/random_domains.csv "
                                      "(give it its own --run name)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dataset", default=argparse.SUPPRESS, help="use another dataset CSV, e.g. "
                        "data/random_domains.csv (give it its own --run name)")
    _add = sub.add_parser
    sub.add_parser = lambda *a, **k: _add(*a, parents=[common], **k)

    sub.add_parser("check", help="show setup: Python, keys file, dataset, which providers will run")
    ap_ = sub.add_parser("app", help="the control panel in your browser: keys, fetch, analyze, results")
    ap_.add_argument("--port", type=int, default=8765)
    ap_.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    r = sub.add_parser("run", help="fetch + analyze + review sheet in one go (resumable)")
    r.add_argument("--run", default="main")
    r.add_argument("--providers", help="comma list; default = every provider with an API key")
    r.add_argument("--limit", type=int, help="only the first N rows (hand-check rows come first)")
    r.add_argument("--dry-run", action="store_true", help="show the plan, call nothing")

    f = sub.add_parser("fetch", help="call the APIs and save raw responses (resumable)")
    f.add_argument("--run", default="main")
    f.add_argument("--providers", help="comma list; default = every provider with an API key")
    f.add_argument("--limit", type=int, help="only the first N rows (hand-check rows come first)")
    f.add_argument("--segment", help="comma list of segments")
    f.add_argument("--rows", help="comma list of row_ids")
    f.add_argument("--hand-check-only", action="store_true")
    f.add_argument("--no-retry-errors", action="store_true", help="don't re-call rows that errored before")
    f.add_argument("--dry-run", action="store_true", help="show the plan, call nothing")
    f.add_argument("--input-column", choices=["input_value", "clean_domain"],
                   help="override config: send the raw input or the cleaned domain")
    f.add_argument("--refetch", help="comma list of providers to ask again for rows already saved "
                   "(companyenrich: only rows saved without the expansions in config.yaml); "
                   "old answers are kept in raw_previous/")

    s = sub.add_parser("status", help="how many rows each provider has done")
    s.add_argument("--run", default="main")

    a = sub.add_parser("analyze", help="normalize + metrics (free, no API calls)")
    a.add_argument("--run", default="main")
    a.add_argument("--providers")
    a.add_argument("--out", help="results folder name inside the run (default: results)")
    a.add_argument("--exclude-segment", help="comma list of segments to leave out, e.g. messy")
    a.add_argument("--no-report", action="store_true", help="only the basic tables, no charts / report.html")
    a.add_argument("--all-rows", action="store_true",
                   help="use every attempted row instead of only rows all providers finished")

    e = sub.add_parser("review-export", help="prepare the hand-check (review/review.json)")
    e.add_argument("--run", default="main")
    rv = sub.add_parser("review", help="the hand-check website (its own page, separate from the control panel)")
    rv.add_argument("--run", default="main")
    rv.add_argument("--port", type=int, default=8766)
    rv.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    i = sub.add_parser("review-import", help="score the hand-check -> accuracy, success rate, tiers")
    i.add_argument("--run", default="main")
    i.add_argument("--checked-only", action="store_true",
                   help="score only companies you checked yourself (leave out Claude's pre-filled ones)")

    sub.add_parser("get-random-domains", help="download CompanyEnrich's 500 random .com domains into data/")
    mr = sub.add_parser("make-random-domains", help="draw our own random .com sample from the Majestic Million "
                                                     "(same method as CompanyEnrich, fixed seed, DNS-checked)")
    mr.add_argument("--size", type=int, default=500)
    mr.add_argument("--seed", type=int, default=2026)
    mr.add_argument("--no-dns-filter", action="store_true", help="keep domains that don't resolve (like their raw 500)")
    mr.add_argument("--force", action="store_true", help="replace an existing data/random_majestic.csv")
    mr.add_argument("--snapshot", action="store_true",
                    help="use the frozen 12 December 2026 list on GitHub (with --no-dns-filter: rebuilds the shipped list exactly)")
    vd = sub.add_parser("validate-domains", help="DNS + website check of every dataset domain (free)")
    vd.add_argument("--tag-segments", action="store_true",
                    help="write 'resolves' / 'no_dns' into the dataset's segment column (for random domains)")

    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.dataset:
        cfg["dataset"] = args.dataset
    {"check": cmd_check, "run": cmd_run, "fetch": cmd_fetch, "status": cmd_status, "analyze": cmd_analyze, "review-export": cmd_review_export,
     "review-import": cmd_review_import, "review": cmd_review, "app": cmd_app,
     "get-random-domains": cmd_get_random, "make-random-domains": cmd_make_random, "validate-domains": cmd_validate}[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
