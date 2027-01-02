"""Cash Streams MCP connector (stdio, read-only).

Serves Nakatoshi gig producer files. No write tools and nothing that moves money.

Env (all optional):
  CASH_STREAMS_DATA_DIR      directory holding the producer files
  CASH_STREAMS_TREASURY_DIR  override for treasury/ (CSV + weekly actuals)
  CASH_STREAMS_FEEDS_DIR     override for feeds/ (gig_daily_avg.json)

Default Pi paths:
  /home/prism-agent/personal-workspace/treasury/gig_earnings_daily.csv
  /home/prism-agent/personal-workspace/feeds/gig_daily_avg.json
  /home/prism-agent/personal-workspace/treasury/weekly_gig_actuals_*.json
"""

from __future__ import annotations

import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gig_loader  # noqa: E402

mcp = MCPServer("cash-streams")


class CashStreamsError(ToolError):
    """Plain error surfaced to the MCP client."""


def _call(fn, *args, **kwargs) -> dict:
    try:
        return fn(*args, **kwargs)
    except gig_loader.GigDataError as exc:
        raise CashStreamsError(str(exc)) from None


@mcp.tool(name="get_gig_daily")
def get_gig_daily(start: str, end: str) -> dict:
    """Per-day gig payouts from start through end (YYYY-MM-DD). Max 92 days.
    Each row has uber, lyft, grubhub, instacart, and total. A source column
    missing from the producer CSV is null, never 0."""
    return _call(gig_loader.get_gig_daily, start, end)


@mcp.tool(name="get_gig_average")
def get_gig_average(window_days: int = 28) -> dict:
    """Rolling gig average and per-source averages plus as_of.
    window_days defaults to 28 and cannot exceed 92."""
    return _call(gig_loader.get_gig_average, window_days)


@mcp.tool(name="get_gig_week")
def get_gig_week(week_start: str) -> dict:
    """Weekly gig total, days covered, and as_of for the Monday week of week_start."""
    return _call(gig_loader.get_gig_week, week_start)


if __name__ == "__main__":
    mcp.run()
