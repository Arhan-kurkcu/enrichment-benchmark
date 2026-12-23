#!/usr/bin/env sh
# Company enrichment benchmark - the hand-check website (separate from the control panel).
# Keep this terminal open while you work; close it (Ctrl+C) when you're done.
exec "$(dirname "$0")/run_benchmark.sh" review "$@"
