#!/usr/bin/env bash
# Create the Cash Streams MCP venv used by Life Quest on the Pi.
# Usage: bash tools/cash-streams-mcp/setup_venv.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VENV="${CASH_STREAMS_MCP_VENV:-$HOME/.venvs/cash-streams-mcp}"

python3 -m venv "$VENV"
"$VENV/bin/pip" install -r "$ROOT/tools/cash-streams-mcp/requirements.txt"
echo "Cash Streams MCP venv ready: $VENV"
echo "Set LIFEQUEST_CASH_MCP_PYTHON=$VENV/bin/python"
