#!/usr/bin/env bash
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$root"
umask 077
export UV_CACHE_DIR="$root/.work/uv-cache"
export UV_PROJECT_ENVIRONMENT="$root/.venv"
export UV_PYTHON_INSTALL_DIR="$root/.work/python"
export TMPDIR="$root/.work/tmp"
mkdir -p "$TMPDIR"
export PYTHONDONTWRITEBYTECODE=1
export BITTENSOR_RUNTIME_CACHE_DIR="$root/.work/testnet/sdk-cache/runtime"
export BTCLI_TOKEN_SYMBOLS_CACHE="$root/.work/testnet/sdk-cache/symbols.json"
export BTCLI_SUBNET_NAMES_CACHE="$root/.work/testnet/sdk-cache/names.json"
export no_proxy="${no_proxy:-${NO_PROXY:-}},localhost,127.0.0.1,::1,[::1]"
export NO_PROXY="$no_proxy"
if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import sys, importlib.metadata as m; sys.exit(not (sys.version_info[:2] == (3, 12) and m.version("bittensor") == "11.3.8"))' >/dev/null 2>&1; then
    if command -v uv >/dev/null 2>&1; then
        uv sync --frozen --python python3.12
    elif [[ -x .work/bin/uv ]]; then
        .work/bin/uv sync --frozen --python python3.12
    else
        echo 'Install uv for Linux and Python 3.12, then run this command again.' >&2
        exit 2
    fi
fi
# The deploy CLI defaults to --case-id auto. The validator selects after seed acknowledgements.
exec .venv/bin/python -m sidecoo_subnet.chain "${@:-plan}"
