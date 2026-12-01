#!/usr/bin/env bash
# Start gutenberg-tui. Requires uv (https://docs.astral.sh/uv/).
set -euo pipefail
cd "$(dirname "$0")"
# Import from the source tree rather than through the editable install: Python
# ignores its .pth file when macOS has set the "hidden" flag on .venv.
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
exec uv run python -m gutenberg_tui "$@"
