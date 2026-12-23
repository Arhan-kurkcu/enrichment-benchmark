"""Load config.yaml + .env and build provider instances."""
from __future__ import annotations

import csv
import io
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from .providers import REGISTRY

ROOT = Path(__file__).resolve().parents[1]


ENV_STATUS: dict = {"file": None, "note": ""}


def _load_env() -> None:
    """Load .env robustly: Windows Notepad may save it as '.env.txt' or as UTF-16."""
    candidates = [ROOT / ".env", ROOT / ".env.txt"]
    path = next((p for p in candidates if p.exists()), None)
    if path is None:
        if any(os.environ.get(c.env_key, "").strip() for c in REGISTRY.values()):
            ENV_STATUS["file"] = "environment variables"   # e.g. docker --env-file, CI secrets
        else:
            ENV_STATUS["note"] = (f"No .env file found in {ROOT}. Create it from .env.example "
                                  "(copy .env.example .env) and put your keys in it.")
        return
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    load_dotenv(stream=io.StringIO(text), override=True)
    ENV_STATUS["file"] = path
    if path.name != ".env":
        ENV_STATUS["note"] = f"Note: keys were read from {path.name} - consider renaming it to .env"


def load_config(path: str | Path = ROOT / "config.yaml") -> dict:
    _load_env()
    if ENV_STATUS["note"]:
        print(ENV_STATUS["note"])
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("dataset", "data/domains.csv")
    cfg.setdefault("input_column", "input_value")
    cfg.setdefault("runs_dir", "runs")
    cfg.setdefault("providers", {})
    return cfg


def load_dataset(cfg: dict) -> list[dict]:
    path = ROOT / cfg["dataset"]
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["hand_check"] = str(r.get("hand_check", "0")).strip() in ("1", "true", "True", "yes")
    return rows


def _is_enabled(setting, has_key: bool) -> bool:
    """enabled: auto (default) -> run when an API key is present; true/false force it."""
    if setting is None or str(setting).strip().lower() == "auto":
        return has_key
    return str(setting).strip().lower() in ("true", "yes", "1", "on")


def provider_status(cfg: dict) -> list[dict]:
    """One row per configured provider: is a key present, will it run."""
    out = []
    for name, settings in cfg["providers"].items():
        settings = settings or {}
        cls = REGISTRY.get(name)
        key = os.environ.get(cls.env_key, "").strip() if cls else ""
        out.append({"name": name, "env_key": cls.env_key if cls else "?", "has_key": bool(key),
                    "setting": settings.get("enabled", "auto"),
                    "will_run": bool(cls) and _is_enabled(settings.get("enabled", "auto"), bool(key))})
    return out


def enabled_providers(cfg: dict, only: list[str] | None = None, need_keys: bool = True) -> list:
    """Instantiate the providers to run.

    Default: every provider whose API key is set in .env (or the environment).
    `only` (from --providers) picks providers explicitly.
    """
    out = []
    for name, settings in cfg["providers"].items():
        settings = settings or {}
        if name not in REGISTRY:
            raise SystemExit(f"Unknown provider '{name}' in config. Known: {', '.join(REGISTRY)}")
        cls = REGISTRY[name]
        key = os.environ.get(cls.env_key, "").strip()
        if only:
            if name not in only:
                continue
        elif not _is_enabled(settings.get("enabled", "auto"), bool(key)):
            continue
        if need_keys and not key:
            where = ENV_STATUS["file"] or "(no .env file found)"
            raise SystemExit(f"Missing API key for {name}: the line {cls.env_key}=... is empty or missing "
                             f"in {where}. Did you save the file after editing it?")
        out.append(cls(key, settings))
    if only:
        missing = set(only) - {p.name for p in out}
        if missing:
            raise SystemExit(f"Provider(s) not in config.yaml: {', '.join(sorted(missing))}")
    if need_keys and not out:
        keys = ", ".join(REGISTRY[n].env_key for n in cfg["providers"] if n in REGISTRY)
        raise SystemExit("No provider has an API key yet. Open the .env file and paste at least one key "
                         f"({keys}), then run again.")
    return out


def run_dir(cfg: dict, run: str) -> Path:
    d = ROOT / cfg["runs_dir"] / run
    d.mkdir(parents=True, exist_ok=True)
    return d
