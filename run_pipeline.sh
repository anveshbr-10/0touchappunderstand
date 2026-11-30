#!/usr/bin/env bash
# Thin wrapper kept for Linux/macOS habits. All logic (and all safety checks) live in
# run_pipeline.py -- see `python run_pipeline.py --help`. The old version deleted
# knowledge_pack/raw on every run; runs are now kept in knowledge_pack/runs/<timestamp>/.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 run_pipeline.py "$@"
