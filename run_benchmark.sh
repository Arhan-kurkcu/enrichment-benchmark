#!/usr/bin/env sh
# ================================================================
#  Company enrichment benchmark - macOS / Linux launcher
#  ./run_benchmark.sh            control panel in your browser (keys, runs, hand-check, results)
#  ./run_benchmark.sh check      any benchmark.py command works
#  First run creates .env for your API keys.
# ================================================================
set -e
cd "$(dirname "$0")"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.9 or newer was not found. Install it from https://www.python.org/downloads/ and run this again."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Setting up a private Python environment for the benchmark (first time only)..."
  "$PY" -m venv .venv
fi

# install packages only when requirements.txt changed since the last install
if ! cmp -s requirements.txt .venv/requirements.installed; then
  echo "Installing required packages..."
  .venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/requirements.installed
fi

if [ ! -f ".env" ]; then
  cp .env.example .env
fi

if [ $# -eq 0 ]; then
  echo "Opening the control panel in your browser. Keep this terminal open while you use it."
  exec .venv/bin/python benchmark.py app
else
  exec .venv/bin/python benchmark.py "$@"
fi
