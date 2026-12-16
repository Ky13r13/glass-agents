#!/bin/bash
# Finder launches Terminal outside the checkout. Resolve the app from this file.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
python=python3
if [[ -x .venv/bin/python ]]; then
    python="$PWD/.venv/bin/python"
fi
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "Glass needs Python 3.11 or newer. See docs/MACOS_SETUP.md for setup." >&2
    exit 1
fi
exec "$python" -m agentctl dashboard "$@"
