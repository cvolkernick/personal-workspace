# FitDash

Resistance training &amp; nutrition dashboard (working title: FitDash).

Mobile-friendly dashboard that:

- **Pulls lift history** from the GitHub repo `cvolkernick/personal-workspace` (`fitness/workouts/{push,pull,legs}.md`)
- **Logs new workouts** by appending to those markdown files (GitHub Contents API when `GITHUB_TOKEN` is set; local workspace otherwise)
- **Charts** daily tonnage and per-exercise strength (best working load + Epley e1RM)
- **Fetches weight & sleep** from Google Fit REST (`dataset:aggregate` / sessions) when OAuth env vars are set
- **Suggests recovery status** from sleep, recent training volume, and weight trend
- **Nutrition targets:** **applied** values live in `fitness/nutrition/targets.json` (Kitchen form, `set targets`, meal plan, calorie pacing, 7d adherence). **Recommended** values come from `recommend_nutrition_targets` (goal vs current data) — recommend on load, write only on explicit apply. Same pattern as `suggest_focus_muscles`. Contract: [`fitness/nutrition/COACH_TARGETS.md`](../fitness/nutrition/COACH_TARGETS.md). Ask Grok explains that payload; it does not own the numbers.

## Quick start

```bash
cd resistance-dashboard
python3 server.py          # http://127.0.0.1:8787/
```

Or: `PORT=8787 python3 server.py`

Pi / LAN (bind all interfaces):

```bash
python3 server.py --host 0.0.0.0 --port 8787 --no-browser --local
```

### Deploy to Raspberry Pi

When on the home LAN (see `deploy/README.md`):

```bash
bash resistance-dashboard/deploy/install_remote.sh prism-agent@192.0.2.10
# → http://192.0.2.10:8787/
```

Off-LAN: Tailscale on Pi + client (do **not** public port-forward while single-user).

### Vercel ignore-build (Hobby FitDash project)

The Vercel project **FitDash** is Git-linked to this monorepo with
`rootDirectory=resistance-dashboard`. `commandForIgnoringBuildStep` is unset
in the dashboard; this repo owns the skip via `vercel.json`:

```
python3 scripts/vercel_ignore.py || exit 1
```

Vercel: exit **0** → deployment **Canceled** (skip). Exit **1** → build.
Git/shallow-clone errors also exit 1 (build), never 128.

**Paths that count as FitDash** (see `vercel-ignore-paths.txt`):

- `resistance-dashboard/` only

`fitness/` is **not** a Vercel trigger (Pi `path_unit_map.json` still maps it
for the systemd unit). Orchestra, FCC, Auto Fleet, treasury, and other apps
must skip.

Prove skip **without** talking to Vercel:

```bash
cd resistance-dashboard
python3 -m unittest tests.test_vercel_ignore -v
python3 scripts/vercel_ignore.py --changed orchestra/server.py; echo $?   # 0
python3 scripts/vercel_ignore.py --changed resistance-dashboard/server.py; echo $?  # 1
```

Prove on Vercel: push a SHA whose diff vs `VERCEL_GIT_PREVIOUS_SHA` (else
`HEAD^`) has no `resistance-dashboard/` path. FitDash should be **Canceled**,
not `PYTHON_ENTRYPOINT_NOT_FOUND`. A commit that *does* touch
`resistance-dashboard/` still builds.

### Vercel preview (not prod)

Project: `fitdash` (https://vercel.com/cvolkernick/fitdash). Root Directory =
`resistance-dashboard`. `vercel.json` + `.vercelignore` make Vercel serve
`static/` and `GET /api/healthz` (`role=vercel-preview`). They do **not** run
`server.py` (no WSGI `app`). Pi stays on `deploy/install_remote.sh` and the
systemd unit. OAuth/SQLite/dashboard APIs stay unproven on Vercel until secrets
and a preview URL exist.

## Configuration (env)

| Variable | Purpose |
|----------|---------|
| `GITHUB_TOKEN` | PAT with `contents:write` for remote log append |
| `GITHUB_OWNER` | default `cvolkernick` |
| `GITHUB_REPO` | default `personal-workspace` |
| `GITHUB_BRANCH` | default `master` |
| `GITHUB_PREFER_LOCAL` | `1` to read/write local workspace only |
| `LOCAL_WORKSPACE_DIR` | path to repo root (auto-detected as parent of this app) |
| `GOOGLE_CLIENT_ID` | OAuth client id |
| `GOOGLE_CLIENT_SECRET` | OAuth client secret |
| `GOOGLE_REFRESH_TOKEN` | refresh token with Fit body + sleep read scopes |
| `GOOGLE_ACCESS_TOKEN` | optional short-lived token (skips refresh) |
| `PORT` | server port (default `8787`) |
| `LIFEQUEST_CASH_MCP_PYTHON` | Python used to start `tools/cash-streams-mcp/server.py`. Default: `python3` on PATH / the Life Quest process interpreter. Pi: `$HOME/.venvs/cash-streams-mcp/bin/python`. |
| `LIFEQUEST_CASH_MCP_CMD` | Optional full command override for the Cash Streams MCP stdio server. |
| `CASH_STREAMS_DATA_DIR` | Optional directory of Nakatoshi gig producer files for cash-streams-mcp. Default Pi paths: `/home/prism-agent/personal-workspace/treasury/` and `.../feeds/`. |

### Google Fit OAuth scopes

```
https://www.googleapis.com/auth/fitness.body.read
https://www.googleapis.com/auth/fitness.sleep.read
```

Without Google credentials the UI still loads lift charts and recovery from training volume, and surfaces a clear health auth error (does not invent metrics).

### Google login scopes (FitDash sign-in)

Same OAuth client as Health + Tasks. Meal `eat_at` reminders need:

```
https://www.googleapis.com/auth/calendar.events
```

Re-consent after this lands (sign in again). Health-only Connect does **not** request Calendar — `health.googleapis.com` rejects access tokens that also carry Calendar (`DISALLOWED_OAUTH_SCOPES`). Login refresh tokens may include Calendar; `GoogleHealthClient` already subset-refreshes to Health-only scopes.

Honest gaps (no fake events):

- Session missing `calendar.events` → skip Calendar; FitDash-owned daily quests stay on FitDash (grocery never writes Google Tasks).
- Calendar API disabled on the Cloud project → same skip + error string.
- Pi file-token Today (no login session) → no Calendar writes. Vercel / signed-in session only.
- No `eat_at` on the meal slot → no event.

## API

- `GET /api/healthz` — liveness. Includes `ai_planner` (`status`, `source`, `last_error_code`, `since`) from the last observed result. It does not call xAI.
- `GET /api/lifequest` — Life Quest view (XP, level, quests, bosses, badges). Recomputes from read-only sources. `POST` is 405. CLI: `python3 -m rt_dashboard.lifequest recompute`
- `GET /api/dashboard` — sessions, analytics, health, recovery (Trends calories intake vs burned is a **90d** rolling paired window, same as sleep / macros / weight / hydration / volume / AZM)
- `GET /api/dashboard?refresh=1` — force 90-day Google Health pull (Refresh data)
- `GET /api/warm` — incremental 14-day Health + Hidrate cache warm (loopback / service token; no page load)
- `GET /api/trends/export?days=90` — read-only daily rows for the Trends calories-vs-weight window. Default 90, max 366. Each row is `date`, `intake_kcal`, `burned_kcal`, `weight_lb`, `logged`. Intake is `health.nutrition.calories` and burned is `health.calories_burned.calories`, the same daily series the Trends "Calories intake vs burned" chart plots (not the 7-day mean). A day with no food log has `intake_kcal: null` and `logged: false`, never `0`. A real logged 0 stays 0. `weight_lb` is null when that civil day has no weigh-in. Auth is the existing house gate: loopback, a signed-in session, or `Authorization: Bearer $FITDASH_SERVICE_TOKEN` / `X-FitDash-Service-Token`. The token lives in the environment and does not expire with the box's browser session. Do not put it in the repo, the query string, or a PR. A missing or rejected token is HTTP 401 with `error: auth_required`, a `message`, and `alert: fitdash_agent_read_auth` — not an empty 401. `GET /api/healthz` reports `agent_read: ready` when the token is set and `agent_read: unconfigured` plus `alert: fitdash_agent_read_unconfigured` when it is not. The healthz body never includes the token. Example (secret stays in the shell): `curl -sS -H "Authorization: Bearer $FITDASH_SERVICE_TOKEN" "http://127.0.0.1:8787/api/trends/export?days=90"`.
- `GET /api/agent/today` — read-only Today + this-week brief for agents (workout letter + last-session history, hydration wake pace, bottle, wake window, `today.active_zone_minutes`, `today.nutrition`, `week.nutrition` / `week.logged_sessions` / `week.sleep`). `today.wake_window.segments` is last recovered night + nap with absolute America/New_York start/end when GH intervals exist; omitted when sparse — never invented from daily hours. Same loopback / `FITDASH_SERVICE_TOKEN` gate as `/api/sleep_battery`. Cookie-less without token is 401 on the function; the production alias is cookie-less 200 via that gate. Does not invent ml / loads / sessions / AZM / intake / sleep. Nutrition is logged calories/protein + live books (or 2100/210P) + meal slots if present. Week is the ISO week Monday→today. `today.workout.session_type` is the same PPL letter as signed-in Today (`stamp_today_session` / next after last real log, rest flag separate). `today.workout.recent_sessions` is last 2+ real sessions or the last ~14d (honest `[]` if none); this-week `week.logged_sessions` stays empty when those logs are older. Cookie-less Today auto-generates a SuperGrok plan once per day when the letter stamps, it is not a rest day, and `plan_exercises` is empty. An xAI credits block (`xai_quota`) does not retry during the backoff; it serves the last good plan for that letter or a catalog template (`source` `fallback_last` / `fallback_template`) and keeps `generate_error`. `today.ai_planner` is that last observation. Other SuperGrok failures still surface as `today.workout.generate_error` instead of a silent empty list. A missing credential stays Connect SuperGrok and does not invent a plan. Personal `/api/dashboard` and `/api/workouts` stay session-gated.
- `POST /api/agent/generate-plan` — cookie-less SuperGrok generate (same path as UI `POST /api/ask/plan`). Loopback / `FITDASH_SERVICE_TOKEN` (not a public unauthenticated route; not a Google session). Idempotent once per user+civil day; skips rest days. Persists so `GET /api/agent/today` returns non-empty `plan_exercises` matching the letter. Does not invent lifts offline of SuperGrok. Optional morning cron backup if the letter stamps late.
- `POST /api/inventory/stock` `{ "id": "<ingredient_id>", "in_stock": true }` — Kitchen Google session, **or** Chris-bound `FITDASH_INVENTORY_AGENT_TOKEN` (Bearer / `X-FitDash-Service-Token`) whose tenant is `FITDASH_INVENTORY_AGENT_USER_ID`. House `FITDASH_SERVICE_TOKEN` / loopback do **not** write pantry. Unknown id → 404, no create. Idempotent stock-true is 2xx. After a received grocery order: `POST /api/restock/confirm` (or stock-write each bought id). **No Google Tasks complete step.**
- `GET /api/restock` — venue-tagged restock list (Walmart / Costco / other). FitDash SoT. Does not create Google Tasks.
- `POST /api/restock/cart` `{ "items": [...] }` — add Walmart-tagged items to the signed-in Walmart cart and Costco-tagged items to the Costco list/cart. No checkout. Auth/session failure parks a Keep holding checklist (`[venue] Restock: Name`) plus a retry hold.
- `POST /api/restock/retry` — replay the Keep/hold queue into carts.
- `POST /api/restock/confirm` `{ "items": [...] }` — pantry in-stock/qty after Chris confirms the order. Same inventory agent gate as stock-write.
- `POST /api/workouts` — log a session  
  ```json
  {
    "session_type": "push",
    "date": "2026-07-10",
    "notes": "optional",
    "exercises": [
      {"name": "DB Flat Press", "weight_lbs": 50, "sets": 3, "reps": 10}
    ]
  }
  ```

## Tests

```bash
python3 -m unittest tests.test_analytics -v
python3 -m unittest tests.test_vercel_ignore -v
python3 -m unittest tests.test_vercel_preview -v
python3 -m unittest tests.test_inventory_agent_write -v
python3 scripts/verify_github.py
python3 scripts/verify_google.py
python3 scripts/verify_launch.py
```

## Layout

```
resistance-dashboard/
  server.py                 # real entry (Pi / Mac)
  api/healthz.py            # Vercel preview liveness only
  vercel.json               # ignoreCommand + static output; not a WSGI app
  vercel-ignore-paths.txt   # prefixes that count as FitDash for Vercel
  .vercelignore             # keeps server.py out of the Vercel build
  rt_dashboard/             # parse, analytics, recovery, coach, GitHub, Google Fit
                            # coach recommends nutrition targets; does not auto-write targets.json
                            # see ../fitness/nutrition/COACH_TARGETS.md
  static/                   # mobile-first UI + Chart.js
  tests/                    # pure logic + wire-format fixtures
  scripts/                  # verification helpers + vercel_ignore.py
  REVIEW.md                 # post-build improvement suggestions
```

## Workout log format

Compatible with existing PPL markdown:

```markdown
## May 26, 2026 - Session Complete
- DB Flat Press: 50 lbs x 1 x 12, 45 lbs x 1 x 12
- Tricep Pushdowns: 47.5 lbs x 3 x 12 (PR!)
```

## Blood panel biomarkers (Labs tab)

Row-per-marker store (`biomarker_panels`, `biomarker_results`; additive
`CREATE … IF NOT EXISTS` only) behind its own **Labs** tab, plus a Today card
that appears only for a result from the last 7 days or a flagged marker.
Pins, thresholds, caveats and the footnote live in
`rt_dashboard/biomarkers_config.py`. Flags say "review", never diagnose;
context caveats (creatine, fasting, alcohol, training, biotin, non-morning,
illness) are annotations, not flags.

- Add a panel in the UI: Labs tab → *Add a panel* → Rythm PDF or Manual/CSV
  (`marker,value,unit,ref_low,ref_high`) or JSON → **Preview (dry run)** →
  **Save panel**. Duplicates (marker + draw date + panel) are skipped.
- API: `POST /api/biomarkers/import` (`commit:false` = preview),
  `/api/biomarkers/context`, `/api/biomarkers/delete`; `GET /api/biomarkers`.
- CLI (dry-run by default; local SQLite unless `--allow-turso`):
  `python3 scripts/biomarkers_import.py import <file.pdf|.csv|.json> [--commit]`,
  `… migrate`, `… snapshot`. Keep real panel files outside the repo.
