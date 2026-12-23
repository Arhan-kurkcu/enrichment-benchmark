"""Two local websites, served by the same code in two modes:

  control panel   `python benchmark.py app`    (double-click run_benchmark.bat)   port 8765
                  API keys, fetch / analyze with a live log, results reports
  hand-check      `python benchmark.py review` (double-click hand_check.bat)     port 8766
                  the blind hand-check, then scoring it and updating the report

Both only listen on this computer (127.0.0.1), check the Host header, and every API call needs a
token that is put into the page when it loads, so other websites open in your browser can't use them.

Commands run as separate `benchmark.py` processes, exactly as if typed in the terminal, so the
command line and the page always behave the same. One command runs at a time.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import config as C
from .providers import REGISTRY

HERE = Path(__file__).resolve().parent
PANEL = HERE / "panel.html"
PANEL_PORT, REVIEW_PORT = 8765, 8766
REVIEW_PAGE = HERE / "review_page.html"
RUN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SEG_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
ACTIONS = {"preview", "fetch", "analyze", "run", "review-export", "review-import", "validate-domains", "check",
           "get-random-domains", "make-random-domains"}


# ---------------------------------------------------------------- background job (one at a time)
class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.lines: list[str] = []
        self.info: dict = {}

    def running(self) -> bool:
        """A chain counts as running until its last command has ended."""
        return bool(self.info) and self.info.get("finished") is None

    def start(self, argv: list[str] | list[list[str]], label: str) -> None:
        """Run one command, or several one after the other (stops at the first error)."""
        chain = argv if argv and isinstance(argv[0], list) else [argv]
        with self.lock:
            if self.running():
                raise RuntimeError("Another command is still running - wait for it or press Stop.")
            self.lines = []
            self.info = {"label": label, "args": chain, "started": time.time(), "finished": None, "returncode": None}
            threading.Thread(target=self._run_chain, args=(chain,), daemon=True).start()

    def _run_chain(self, chain: list[list[str]]) -> None:
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        code = 0
        for argv in chain:
            if self.info.get("stopped"):
                break
            self.lines += [f"$ python benchmark.py {' '.join(argv)}", ""]
            self.proc = subprocess.Popen([sys.executable, "-u", str(C.ROOT / "benchmark.py"), *argv], cwd=C.ROOT,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                         creationflags=flags)
            for raw in iter(self.proc.stdout.readline, b""):
                self.lines.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
            code = self.proc.wait()
            self.lines.append("")
            if code != 0:
                break
        self.info["returncode"] = code
        self.lines.append("Finished." if code == 0 and not self.info.get("stopped") else
                          ("Stopped." if self.info.get("stopped") else f"Ended with an error (code {code})."))
        self.info["finished"] = time.time()

    def stop(self) -> None:
        if self.running():
            self.info["stopped"] = True
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()   # every answer is saved as soon as it arrives, so stopping loses nothing

    def state(self, since: int = 0) -> dict:
        return {"running": self.running(), **{k: v for k, v in self.info.items() if k != "args"},
                "lines": self.lines[since:], "next": len(self.lines)}


# ---------------------------------------------------------------- the panel
class Panel:
    def __init__(self, cfg_path: Path, mode: str = "panel"):
        if mode not in ("panel", "review"):
            raise ValueError(mode)
        self.mode = mode
        self.cfg_path = Path(cfg_path)
        self.token = secrets.token_urlsafe(24)
        self.job = Job()
        self._reviews: dict[str, tuple] = {}
        self.review_lock = threading.Lock()

    # -- config / keys
    def cfg(self) -> dict:
        C._load_env()
        with open(self.cfg_path, encoding="utf-8") as f:
            import yaml
            cfg = yaml.safe_load(f) or {}
        for k, v in (("dataset", "data/domains.csv"), ("input_column", "input_value"), ("runs_dir", "runs"),
                     ("providers", {})):
            cfg.setdefault(k, v)
        return cfg

    def runs_dir(self) -> Path:
        return C.ROOT / self.cfg()["runs_dir"]

    def set_keys(self, body: dict) -> dict:
        allowed = {cls.env_key for cls in REGISTRY.values()}
        updates = {k: str(v).strip() for k, v in (body.get("keys") or {}).items() if k in allowed}
        if not updates:
            raise ValueError("No known key names given.")
        for k, v in updates.items():
            if re.search(r"[\s\"'#]", v):
                raise ValueError(f"{k}: the key contains spaces or quote characters - paste only the key itself.")
        path = C.ROOT / ".env"
        if not path.exists() and (C.ROOT / ".env.example").exists():
            path.write_text((C.ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
        raw = path.read_bytes() if path.exists() else b""
        text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-8-sig", "replace")
        lines = text.splitlines()
        for k, v in updates.items():
            for i, line in enumerate(lines):
                if re.match(rf"^\s*{k}\s*=", line):
                    lines[i] = f"{k}={v}"
                    break
            else:
                lines.append(f"{k}={v}")
            os.environ[k] = v
            if not v:
                os.environ.pop(k, None)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.state()

    # -- what exists
    def datasets(self) -> list[dict]:
        import csv
        out = []
        for p in sorted((C.ROOT / "data").glob("*.csv")):
            try:
                with open(p, encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f))
            except (OSError, UnicodeDecodeError):
                continue
            if not rows or "row_id" not in rows[0] or "segment" not in rows[0]:
                continue
            segs: dict[str, int] = {}
            for r in rows:
                segs[r["segment"]] = segs.get(r["segment"], 0) + 1
            out.append({"path": f"data/{p.name}", "rows": len(rows),
                        "hand_check": sum(str(r.get("hand_check")) in ("1", "true", "True") for r in rows),
                        "segments": segs, "answer_key": any(k.startswith("truth_") for k in rows[0])})
        return out

    def runs(self) -> list[dict]:
        out = []
        rd = self.runs_dir()
        if not rd.exists():
            return out
        for d in sorted(p for p in rd.iterdir() if p.is_dir()):
            results = [{"folder": r.name, "report": (r / "report.html").exists(),
                        "updated": (r / "report.html").stat().st_mtime if (r / "report.html").exists() else None}
                       for r in sorted(d.iterdir()) if r.is_dir() and r.name.startswith("results")]
            meta = {}
            mp = d / "run_meta.json"
            if mp.exists():
                try:
                    sessions = json.loads(mp.read_text(encoding="utf-8")).get("sessions") or []
                    meta = {"sessions": len(sessions), "last": sessions[-1].get("finished_at") if sessions else None}
                except (OSError, ValueError):
                    pass
            review = None
            rj = d / "review" / "review.json"
            if rj.exists():
                try:
                    st = [c.get("status") for c in json.loads(rj.read_text(encoding="utf-8")).get("companies", {}).values()]
                    review = {s: st.count(s) for s in ("todo", "claude", "checked", "reference")}
                except (OSError, ValueError):
                    pass
            out.append({"name": d.name, "results": results, "normalized": (d / "normalized.csv").exists(),
                        "providers": sorted(p.name for p in (d / "raw").iterdir() if p.is_dir()) if (d / "raw").exists() else [],
                        "meta": meta, "review": review, "dataset": self._run_dataset(d)})
        return out

    @staticmethod
    def _run_dataset(d: Path) -> str | None:
        """The dataset a run was made with (from its manifest), so the page can preselect it."""
        for r in sorted(d.glob("results*/manifest.json")):
            try:
                path = json.loads(r.read_text(encoding="utf-8")).get("dataset", {}).get("path")
            except (OSError, ValueError):
                continue
            if path:
                name = Path(str(path).replace("\\", "/")).name      # manifests store the file name
                if (C.ROOT / "data" / name).exists():
                    return f"data/{name}"
        return None

    def run_status(self, run: str, dataset: str | None) -> dict:
        """Per provider: found / not found / error / not yet asked, for the run's dataset."""
        if not RUN_RE.match(run):
            raise ValueError("bad run name")
        cfg = self.cfg()
        if dataset:
            cfg["dataset"] = self._check_dataset(dataset)
        rows = C.load_dataset(cfg)
        rd = self.runs_dir() / run
        from .fetch import load_record
        names = sorted({*(p.name for p in (rd / "raw").iterdir() if p.is_dir())} if (rd / "raw").exists() else set())
        out = {}
        for n in names:
            counts = {"found": 0, "not_found": 0, "error": 0, "not_asked": 0}
            for r in rows:
                rec = load_record(rd, n, r["row_id"])
                counts[rec["status"] if rec and rec.get("status") in counts else "not_asked"] += 1
            out[n] = counts
        return {"run": run, "rows": len(rows), "providers": out}

    def state(self) -> dict:
        cfg = self.cfg()
        provs = C.provider_status(cfg)
        for p in provs:
            s = cfg["providers"].get(p["name"]) or {}
            p["budget"] = s.get("max_found") or s.get("max_requests")
            p["budget_kind"] = "found" if s.get("max_found") else ("requests" if s.get("max_requests") else "")
            p["expand"] = s.get("expand") or []
        return {"random_missing": not (C.ROOT / "data" / "random_domains.csv").exists(),
                "majestic_missing": not (C.ROOT / "data" / "random_majestic.csv").exists(),
                "providers": provs, "keys_file": str(C.ENV_STATUS["file"] or ""), "datasets": self.datasets(),
                "default_dataset": cfg["dataset"], "runs": self.runs(), "job": self.job.state(10**9),
                "side_providers": (cfg.get("report") or {}).get("side_providers") or []}

    # -- commands
    def _check_dataset(self, ds: str) -> str:
        ds = str(ds).replace("\\", "/")
        p = (C.ROOT / ds).resolve()
        if p.parent != (C.ROOT / "data").resolve() or p.suffix != ".csv" or not p.exists():
            raise ValueError("Dataset must be a .csv file in the data folder.")
        return f"data/{p.name}"

    def start_job(self, b: dict) -> dict:
        action = b.get("action")
        allowed = (ACTIONS | {"score"}) if self.mode == "panel" else {"score"}
        if action not in allowed:
            raise ValueError("unknown action")
        run = b.get("run") or "main"
        if not RUN_RE.match(run):
            raise ValueError("Run name: letters, digits, - and _ only (e.g. main, random, calibration).")
        if action == "score":
            # score the hand-check, then rebuild the report with it
            ds = ["--dataset", self._check_dataset(b["dataset"])] if b.get("dataset") else []
            imp = ["review-import", "--run", run, *ds] + (["--checked-only"] if b.get("checked_only") else [])
            self.job.start([imp, ["analyze", "--run", run, *ds]], "score")
            return self.job.state()
        argv: list[str] = ["fetch" if action == "preview" else action]
        if action not in ("check", "get-random-domains", "make-random-domains"):
            if action != "validate-domains":
                argv += ["--run", run]
            if b.get("dataset"):
                argv += ["--dataset", self._check_dataset(b["dataset"])]
        provs = [p for p in (b.get("providers") or []) if p in REGISTRY]
        if action in ("preview", "fetch", "run") and provs:
            argv += ["--providers", ",".join(provs)]
        if action in ("preview", "fetch", "run") and str(b.get("limit") or "").strip():
            argv += ["--limit", str(int(b["limit"]))]
        if action in ("preview", "fetch"):
            segs = [s for s in (b.get("segments") or []) if SEG_RE.match(s)]
            if segs:
                argv += ["--segment", ",".join(segs)]
            if b.get("hand_check_only"):
                argv.append("--hand-check-only")
            ref = [p for p in (b.get("refetch") or []) if p in REGISTRY]
            if ref:
                argv += ["--refetch", ",".join(ref)]
        if action in ("preview", "run"):
            if action == "preview" or b.get("dry_run"):
                argv.append("--dry-run")
        if action == "analyze":
            ex = [s for s in (b.get("exclude_segments") or []) if SEG_RE.match(s)]
            if ex:
                argv += ["--exclude-segment", ",".join(ex)]
                if b.get("out") and RUN_RE.match(b["out"]):
                    argv += ["--out", b["out"]]
        if action == "review-import" and b.get("checked_only"):
            argv.append("--checked-only")
        if action == "validate-domains" and b.get("tag_segments"):
            argv.append("--tag-segments")
        self.job.start(argv, b.get("label") or action)
        return self.job.state()

    # -- results files
    def result_file(self, rel: str) -> Path:
        base = self.runs_dir().resolve()
        p = (base / unquote(rel)).resolve()
        if base not in p.parents or not p.is_file():
            raise FileNotFoundError(rel)
        return p

    def open_folder(self, b: dict) -> dict:
        run, folder = b.get("run") or "", b.get("folder") or ""
        if not RUN_RE.match(run) or (folder and not RUN_RE.match(folder)):
            raise ValueError("bad folder")
        p = self.runs_dir() / run / folder if folder else self.runs_dir() / run
        if not p.exists():
            raise ValueError("folder not found")
        if os.name == "nt":
            os.startfile(str(p))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(p)])
        return {"ok": True}

    def review_runs(self) -> list[dict]:
        """Runs the hand-check site can open (they need analyzed results)."""
        return [{"name": r["name"], "dataset": r["dataset"], "review": r["review"], "results": r["results"]}
                for r in self.runs() if r["normalized"]]

    # -- hand-check (one ReviewApp per run, rebuilt when normalized.csv changes)
    def review(self, run: str, dataset: str | None = None):
        import pandas as pd
        from .review_app import ReviewApp
        from .review_store import ReviewStore, prepare
        if not RUN_RE.match(run or ""):
            raise ValueError("bad run name")
        rd = self.runs_dir() / run
        norm = rd / "normalized.csv"
        if not norm.exists():
            raise ValueError(f"Run '{run}' has no results yet - run Analyze first.")
        cfg = self.cfg()
        cfg["dataset"] = self._check_dataset(dataset or self._run_dataset(rd) or cfg["dataset"])
        key = (norm.stat().st_mtime, cfg["dataset"])
        with self.review_lock:
            cached = self._reviews.get(run)
            if cached and cached[0] == key:
                return cached[1]
            df = pd.read_csv(norm, encoding="utf-8-sig", low_memory=False)
            rows = C.load_dataset(cfg)
            store = ReviewStore(rd / "review")
            prepare(store, df, rows, legacy_sheet=rd / "review" / "review_sheet.xlsx")
            app = ReviewApp(store, df, rows)
            self._reviews[run] = (key, app)
            return app


def make_handler(panel: Panel, port_ref: dict):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, code, body: bytes, ctype="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text", "application/json")) else ""))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

        def _page(self, path: Path):
            html = path.read_text(encoding="utf-8").replace("__PANEL_TOKEN__", panel.token)
            self._send(200, html.encode("utf-8"), "text/html",
                       {"Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self'; "
                        "frame-ancestors 'self'"})

        def _authed(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Token", ""), panel.token)

        def do_GET(self):
            if not self._host_ok():
                return self._json({"error": "forbidden"}, 403)
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/index.html"):
                    return self._page(PANEL if panel.mode == "panel" else REVIEW_PAGE)
                if u.path.startswith("/files/") and panel.mode == "panel":
                    p = panel.result_file(u.path[len("/files/"):])
                    ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                    return self._send(200, p.read_bytes(), ctype)
                if not u.path.startswith("/api/"):
                    return self._json({"error": "not found"}, 404)
                if not self._authed():
                    return self._json({"error": "missing token - reload the page"}, 403)
                if u.path == "/api/job":
                    return self._json(panel.job.state(int(q.get("since", 0))))
                if panel.mode == "panel":
                    if u.path == "/api/state":
                        return self._json(panel.state())
                    if u.path == "/api/run-status":
                        return self._json(panel.run_status(q.get("run", "main"), q.get("dataset")))
                    return self._json({"error": "not found"}, 404)
                if u.path == "/api/runs":
                    return self._json({"runs": panel.review_runs()})
                if u.path == "/api/review/index":
                    return self._json(panel.review(q.get("run", "main"), q.get("dataset")).index())
                if u.path == "/api/review/company":
                    return self._json(panel.review(q.get("run", "main"), q.get("dataset")).company(q["id"]))
                self._json({"error": "not found"}, 404)
            except FileNotFoundError:
                self._json({"error": "file not found"}, 404)
            except Exception as e:   # noqa: BLE001
                self._json({"error": str(e)}, 400)

        def do_POST(self):
            if not self._host_ok():
                return self._json({"error": "forbidden"}, 403)
            if not self._authed():
                return self._json({"error": "missing token - reload the page"}, 403)
            u = urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    raise ValueError("request too large")
                b = json.loads(self.rfile.read(n) or b"{}")
                if u.path == "/api/job":
                    return self._json(panel.start_job(b))
                if u.path == "/api/job/stop":
                    panel.job.stop()
                    return self._json(panel.job.state(10**9))
                if panel.mode == "panel":
                    if u.path == "/api/keys":
                        return self._json(panel.set_keys(b))
                    if u.path == "/api/open-folder":
                        return self._json(panel.open_folder(b))
                    return self._json({"error": "not found"}, 404)
                if u.path.startswith("/api/review/"):
                    app = panel.review(b.get("run", "main"), b.get("dataset"))
                    fn = {"truth": app.save_truth, "verdict": app.save_verdict, "other": app.save_other}.get(
                        u.path.rsplit("/", 1)[-1])
                    if fn:
                        return self._json(fn(b))
                self._json({"error": "not found"}, 404)
            except Exception as e:   # noqa: BLE001
                self._json({"error": str(e)}, 400)
    return H


def serve(cfg_path: Path, port: int = 8765, open_browser: bool = True, start_path: str = "/",
          mode: str = "panel") -> None:
    panel = Panel(cfg_path, mode)
    server = None
    for p in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", p), make_handler(panel, {}))
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit(f"No free port between {port} and {port + 19}.")
    url = f"http://127.0.0.1:{server.server_address[1]}{start_path}"
    print(f"{'Control panel' if mode == 'panel' else 'Hand-check'}: {url}")
    print("Keep this window open while you use the page. Close it (or press Ctrl+C) when you're done.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        panel.job.stop()
        server.server_close()
