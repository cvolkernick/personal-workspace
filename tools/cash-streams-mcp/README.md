# Cash Streams MCP server

Read-only stdio MCP over Nakatoshi gig producer files. Life Quest uses it to
unlock The $150 Road. There are no write tools and nothing that moves money.

FCC Cash Streams currently reads Lyft/Grubhub from live YNAB payees. This repo
has no FCC loader for the gig producer files, so this server reads those files
directly.

| Tool | Returns |
|------|---------|
| `get_gig_daily(start, end)` | Per-day rows with `uber`, `lyft`, `grubhub`, `instacart`, `total`. Missing source columns are `null`, never `0`. Range max 92 days. |
| `get_gig_average(window_days=28)` | Producer `gig_daily_avg.json` wins: `avg_28d`, `lyft_28d_avg`, `grubhub_28d_avg`, `instacart_28d_avg`, `avg_7d`, `avg_90d`, `window_start`, `window_end`, `target`, full `as_of`. `uber` is null unless `uber_28d_avg` exists. CSV fallback only when the JSON is missing (`source=computed_from_csv`). |
| `get_gig_week(week_start)` | Weekly file wins. Filenames may use a short end date (`_to_12-27`) or a full end date (`_to_2026-12-27`). Total is `week.combined`. CSV fallback only when no weekly file exists (`source=daily_csv`). |

## Data paths

Nakatoshi writes:

- `treasury/gig_earnings_daily.csv`
- `feeds/gig_daily_avg.json` (also accepted under `treasury/`)
- `treasury/weekly_gig_actuals_<start>_to_<end>.json`

On the Pi the clone is `/home/prism-agent/personal-workspace`, so the default
files are:

- `/home/prism-agent/personal-workspace/treasury/gig_earnings_daily.csv`
- `/home/prism-agent/personal-workspace/feeds/gig_daily_avg.json`
- `/home/prism-agent/personal-workspace/treasury/weekly_gig_actuals_*.json`

| Var | Purpose |
|-----|---------|
| `CASH_STREAMS_DATA_DIR` | Single directory that holds all producer files |
| `CASH_STREAMS_TREASURY_DIR` | Override for CSV + weekly actuals |
| `CASH_STREAMS_FEEDS_DIR` | Override for `gig_daily_avg.json` |

## Install (Pi)

```bash
bash tools/cash-streams-mcp/setup_venv.sh
# creates ~/.venvs/cash-streams-mcp and installs tools/cash-streams-mcp/requirements.txt
# Life Quest should use:
#   LIFEQUEST_CASH_MCP_PYTHON=$HOME/.venvs/cash-streams-mcp/bin/python
#   LIFEQUEST_CASH_MCP_CMD=   # optional full command override
```

## Tests

```bash
python3 -m pytest -q tools/cash-streams-mcp/tests
```
