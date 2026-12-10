#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/env.sh
if ! command -v uv >/dev/null; then python3.12 scripts/bootstrap_uv.py; fi
uv sync --locked --no-dev --no-install-project --no-build --python python3.12
uv run --no-sync python scripts/judge_replay.py "$@"
