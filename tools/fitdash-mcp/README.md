# FitDash MCP server

Slice 2 of #1281. A thin stdio MCP server over the FitDash agent API
(`/api/agent/*`, slice 1 / #1282). The section tools are one `GET`; the JSON
comes back unchanged, including `generated_at` and `as_of`.

Coaching targets (#1370) are the one settings write. The same agent token
is used. A settings override wins; otherwise the phase calendar applies.

| Tool | Endpoint |
|------|----------|
| `fitdash_targets` | `GET /api/agent/targets` |
| `fitdash_inventory` | `GET /api/agent/inventory` |
| `fitdash_logs(from_date?, to_date?)` | `GET /api/agent/logs?from=YYYY-MM-DD&to=YYYY-MM-DD` (default last 7 days, max 92) |
| `fitdash_weight(from_date?, to_date?)` | `GET /api/agent/weight?from=YYYY-MM-DD&to=YYYY-MM-DD` (default last 7 days, max 92) |
| `fitdash_plan` | `GET /api/agent/plan` |
| `fitdash_training` | `GET /api/agent/training` |
| `fitdash_recovery` | `GET /api/agent/recovery` |
| `fitdash_grocery(week?, venue?)` | `GET /api/agent/grocery?week=YYYY-MM-DD&venue=walmart` |
| `get_coaching_targets(as_of?)` | `GET /api/agent/coaching_targets` |
| `get_coach_card(as_of?)` | `GET /api/agent/coach_card` (includes `phase_report`) |
| `get_phase(as_of?)` | `GET /api/agent/phase` |
| `set_coaching_target(target, value)` | `POST /api/agent/coaching_targets` |

`set_coaching_target` accepts `steps` (1000–30000), `kcal` (1200–6000), and
`hydration_ml` (500–8000). `value: null` clears that override.

`get_phase` returns structured fields from the body-fat median rule already
used by the coach card: `phase` (`cut` or `bulk`), `median_7d`, `hits`,
`hits_needed`, `counted`, `counted_needed`, `median_14d`, `thin`, `paused`,
`flip_applied`, `flip_date`, `flip_trigger`, and `targets`
(`calories`, `protein_g`, `carbs_g`, `fat_g`, `phase`). `get_coach_card`
includes that same object as `phase_report`.

## Install

```bash
bash tools/fitdash-mcp/setup_venv.sh
# creates ~/.venvs/fitdash-mcp and installs tools/fitdash-mcp/requirements.txt
# Life Quest should use:
#   LIFEQUEST_FITDASH_MCP_PYTHON=$HOME/.venvs/fitdash-mcp/bin/python
```

## Configuration (env)

Defaults below reflect the live connector (`tools/fitdash-mcp/server.py`);
differences in the legacy `tools/fitdash-mcp/fitdash_mcp.py` wrapper are noted
in the **Notes** column.

| Var | Default (`server.py`) | Notes |
|-----|-----------------------|-------|
| `FITDASH_AGENT_TOKEN` | — | Raw bearer token. `server.py` and `fitdash_mcp.py` both accept it. Never logged. |
| `FITDASH_AGENT_TOKEN_FILE` | unset | Raw-token file. When unset, `server.py` reads `FITDASH_AGENT_ENV_FILE`. |
| `FITDASH_AGENT_ENV_FILE` | `~/.config/fitdash/agent.env` | Used by `server.py` when no token file is set. Parses `FITDASH_AGENT_TOKEN=...`. |
| `FITDASH_API_BASE` | `https://prism-gateway.tailb1085a.ts.net:10001` | |
| `FITDASH_PROXY` | `socks5://127.0.0.1:1055` | Set to `""` for direct connections on a tailnet host. `socks5h://` is normalized to `socks5://` (`httpx` resolves hostnames via the proxy, like `curl --socks5-hostname`). Legacy `fitdash_mcp.py` defaults to *(direct)* (`""`). |
| `FITDASH_TIMEOUT` | `60` | Seconds. Legacy `fitdash_mcp.py` defaults to `20`. |

Errors are clear and never echo the token: 401 → "agent token missing, wrong
or rotated"; connection failure → "FitDash API unreachable at <url> … check
FITDASH_API_BASE / FITDASH_PROXY".

## Register it

Generic MCP client config (Cursor `~/.cursor/mcp.json`, Claude Desktop, etc.):

```json
{
  "mcpServers": {
    "fitdash": {
      "command": "/home/you/.venvs/fitdash-mcp/bin/python",
      "args": ["/path/to/personal-workspace/tools/fitdash-mcp/fitdash_mcp.py"],
      "env": {
        "FITDASH_AGENT_TOKEN_FILE": "/path/to/.fitdash_agent_token",
        "FITDASH_PROXY": "socks5h://127.0.0.1:1055"
      }
    }
  }
}
```

Claude Code CLI equivalent:

```bash
claude mcp add fitdash \
  -e FITDASH_AGENT_TOKEN_FILE=/path/to/.fitdash_agent_token \
  -e FITDASH_PROXY=socks5h://127.0.0.1:1055 \
  -- /home/you/.venvs/fitdash-mcp/bin/python /path/to/personal-workspace/tools/fitdash-mcp/fitdash_mcp.py
```

Drop `FITDASH_PROXY` on machines that are on the tailnet directly.

## Tests

```bash
python3 -m pytest -q tools/fitdash-mcp/tests
```

HTTP is mocked with `httpx.MockTransport`; tests cover pass-through JSON,
401 handling, unreachable host, token redaction, logs range validation,
coaching-target bounds, and tool registration.


## Ingredient inventory tools (live connector server.py)

The registered user-fitdash connector on the box runs /workspace/fitdash-mcp/server.py
(via the fitdash_mcp.py uv shim). tools/fitdash-mcp/server.py is that file, tracked
here, plus inventory_tools.py.

| Tool | Endpoint | Token |
|------|----------|-------|
| list_ingredients(stock?, query?, ingredient_id?) | GET /api/agent/inventory | read agent token |
| create_ingredient(name, stock?, qty?, unit?, category?, serving_g?, serving_label?) | POST /api/agent/inventory/items | inventory agent token |
| edit_ingredient(ingredient_id, name?, stock?, qty?, unit?, clear_qty?, clear_unit?) | PATCH /api/agent/inventory/items/<id> | inventory agent token |
| delete_ingredient(ingredient_id) | DELETE /api/agent/inventory/items/<id> | inventory agent token |

stock is the app flag in / low / out. qty is a number >= 0. unit is an optional
short string (max 24 chars) stored on the ingredient inside the
nutrition_inventory JSON payload; no schema change. Create refuses an existing
id or name (409). Delete refuses an ingredient that saved recipes still use (409).
Writes use FITDASH_INVENTORY_AGENT_TOKEN_FILE (default
/workspace/.fitdash_inventory_agent_token).

## Read tools (live connector `server.py`)

In addition to the shared section/coaching tools and the inventory tools above,
`tools/fitdash-mcp/server.py` exposes 5 read-only summary/history tools backed
by the read agent token:

| Tool | Parameters & defaults | Purpose |
|------|-----------------------|---------|
| `get_today()` | *(none)* | Today's FitDash brief trimmed from `GET /api/agent/today`: date, bodyweight/body fat, steps, calories/protein vs targets, workout plan and logged exercises, hydration, wake window (sleep battery), weekly summary, main-lift trends, phase, guardrails, and coach recommendation. |
| `get_macros_30d(end_date=None)` | `end_date`: optional `YYYY-MM-DD` (default `None`, today ET) | Daily calories, protein, carbs, and fat totals for the 30 days ending `end_date` summed from logged meals (`GET /api/agent/logs`), plus 30-day averages over logged days and current targets (`GET /api/agent/targets`). Days with no food logs are omitted. |
| `get_recent_food_logs(days=3, limit=60)` | `days`: int `1`–`30` (default `3`); `limit`: int `1`–`200` (default `60`) | Meal-level food logs for the last `days` days (`GET /api/agent/logs`), newest first, capped at `limit` entries (date, time, name, meal type, calories, protein/carbs/fat, serving label). |
| `get_recent_workouts(days=14, limit=10)` | `days`: int `1`–`92` (default `14`); `limit`: int `1`–`50` (default `10`) | Logged workout sessions for the last `days` days (`GET /api/agent/logs`), newest first, capped at `limit` sessions (date, session type, volume, and per-exercise sets). |
| `get_steps_history(weeks=8, end_date=None)` | `weeks`: int `1`–`13` (default `8`); `end_date`: optional `YYYY-MM-DD` (default `None`, today ET) | Daily steps (`null` = not logged), 7-day rolling average, Mon–Sun weekly averages matching the coach card, step target, and coverage (`GET /api/agent/steps_history`). |
| `fitdash_logs(from_date?, to_date?)` | `from_date` / `to_date`: optional `YYYY-MM-DD` (default last 7 days, max 92) | Food logs and workout sessions. Read-only `GET /api/agent/logs`. |
| `get_sleep_history(from_date?, to_date?)` | same date window | Nightly sleep hours. Read-only `GET /api/agent/sleep_history`. |
| `get_workout_plans(from_date?, to_date?)` | same date window | Stored workout plans only; does not generate. Read-only `GET /api/agent/workout_plans`. |
| `get_labs()` | *(none)* | Current lab panels. Read-only `GET /api/agent/labs`. |
