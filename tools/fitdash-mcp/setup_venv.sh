#!/usr/bin/env bash
# Create the FitDash MCP venv used by Life Quest on the Pi.
# Usage: bash tools/fitdash-mcp/setup_venv.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VENV="${FITDASH_MCP_VENV:-$HOME/.venvs/fitdash-mcp}"

python3 -m venv "$VENV"
"$VENV/bin/pip" install -r "$ROOT/tools/fitdash-mcp/requirements.txt"
echo "FitDash MCP venv ready: $VENV"
echo "Set LIFEQUEST_FITDASH_MCP_PYTHON=$VENV/bin/python"
