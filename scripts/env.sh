#!/usr/bin/env bash
# Source this file at the repository root to keep build state project-local.
export TMPDIR="$PWD/.work/tmp"
export UV_CACHE_DIR="$PWD/.work/uv-cache"
export UV_PYTHON_INSTALL_DIR="$PWD/.work/pythons"
export UV_PYTHON_DOWNLOADS=never
export UV_LINK_MODE=copy
export XDG_CACHE_HOME="$PWD/.work/cache"
export XDG_STATE_HOME="$PWD/.work/state"
export XDG_DATA_HOME="$PWD/.work/data"
export UV_NO_CONFIG=1
export PYTHONDONTWRITEBYTECODE=1
export PATH="$PWD/.work/bin:$PWD/.venv/bin:$PATH"
mkdir -p "$TMPDIR" "$XDG_CACHE_HOME" "$XDG_STATE_HOME" "$XDG_DATA_HOME"
