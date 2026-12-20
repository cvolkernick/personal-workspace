# Pi setup — unattended fund manager + RH refresh

> **#518 (see `RH_PRODUCER.md` eng-gate sequence):**
> **1)** Pi grok + `robinhood-trading` + Chris OAuth **on Pi** (Mac tokens do not travel)
> **2)** Smoke: Pi refresh writes `robinhood_latest.json` + FCC `as_of` moves
> **3)** **Then** unload Mac `com.personalworkspace.rh-refresh` (no dual-writer)
> **4)** Alerts = Pi host + error class (GitHub #701)
> Mac re-auth is short-term only until step 2 is green.
> Wrong: disarm Mac before Pi OAuth is healthy, or invent `as_of`.

Run automation on the **Pi** so alerts and RH freshness do not depend on the Mac being awake/reauthed in launchd.

**#729:** fund-manager producer is Pi-only. See `FUND_MANAGER_PRODUCER.md`. Mac
`com.personalworkspace.fund-manager-*` LaunchAgents are retired stubs.

## Prerequisites
- `personal-workspace` cloned/synced on the Pi (prefer `work/treasury` until merged)
- `python3` available
- `grok` CLI installed with `~/.grok/config.toml` including:
  ```toml
  [mcp_servers.robinhood-trading]
  url = "https://agent.robinhood.com/mcp/trading"
  enabled = true
  ```
- Robinhood MCP authenticated for **headless** use **on the Pi** (Chris OAuth created there)
- Host timezone `America/New_York` (or adjust OnCalendar)
- **Do not** copy Mac Grok/RH tokens onto Pi (`sync_pi_grok_auth` is not the producer path)

## Mac → Pi cutover checklist

### 1) Sync code on Pi
```bash
# on Pi
cd /home/prism-agent/personal-workspace
git fetch origin
git checkout work/treasury       # or master when merged
git pull --ff-only
```

### 2) Unit paths
Units default to `/home/prism-agent/personal-workspace` (`User=prism-agent`).
Do **not** install the old `/home/pi/` fund-manager copies — they 404 on this host.

Ensure systemd can find `grok` (already in the #518 unit):
```ini
Environment=PATH=/home/prism-agent/.grok/bin:/usr/local/bin:/usr/bin:/bin
Environment=HOME=/home/prism-agent
Environment=FCC_HOST_TAG=prism
Environment=TREASURY_RH_ROLE=producer
```

### 3) Install RH timer on Pi (keep Mac launchd up until smoke)
```bash
sudo cp treasury/deploy/fund-manager.service treasury/deploy/fund-manager.timer /etc/systemd/system/
sudo cp treasury/deploy/rh-refresh.service treasury/deploy/rh-refresh.timer /etc/systemd/system/
sudo cp treasury/deploy/ynab-refresh.service treasury/deploy/ynab-refresh.timer /etc/systemd/system/
sudo cp treasury/deploy/expenses-refresh.service treasury/deploy/expenses-refresh.timer /etc/systemd/system/
sudo cp treasury/deploy/fund-manager-bp-poll.service treasury/deploy/fund-manager-bp-poll.timer /etc/systemd/system/
sudo cp treasury/deploy/braiins-refresh.service treasury/deploy/braiins-refresh.timer /etc/systemd/system/
sudo cp treasury/deploy/coinbase-price-refresh.service treasury/deploy/coinbase-price-refresh.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now rh-refresh.timer
sudo systemctl enable --now ynab-refresh.timer
sudo systemctl enable --now expenses-refresh.timer
sudo systemctl enable --now braiins-refresh.timer
sudo systemctl enable --now coinbase-price-refresh.timer
sudo systemctl enable --now fund-manager.timer
sudo systemctl enable --now fund-manager-bp-poll.timer
systemctl list-timers | grep -E 'fund|rh-refresh|ynab-refresh|expenses-refresh|braiins|coinbase-price'
```

The FCC Solana feed was removed 2026-12-12. On a Pi that still has the old
user units, retire them once (ops step, not part of a code deploy):

```bash
systemctl --user disable --now solana-refresh.timer solana-refresh.service
rm -f ~/.config/systemd/user/solana-refresh.{service,timer}
rm -rf ~/.config/systemd/user/solana-refresh.service.d
systemctl --user daemon-reload
```

`braiins-refresh.service` / `coinbase-price-refresh.service` carry
`TimeoutStartSec=5min`. Re-copy them to /etc/systemd/system and
`sudo systemctl daemon-reload` after pulling for the cap to take effect.

### 4) Smoke on Pi (required before Mac disarm)
```bash
which grok
./treasury/rh_refresh.sh
# robinhood_latest.json as_of must move; FCC RH age ≪ 6h
# auth-fail must leave as_of unchanged (no invent)
```

### 5) Then disable Mac RH launchd (no dual-writer)
**Only after step 4 is green.** On Mac:
```bash
launchctl bootout gui/$(id -u)/com.personalworkspace.rh-refresh 2>/dev/null \
  || launchctl unload ~/Library/LaunchAgents/com.personalworkspace.rh-refresh.plist 2>/dev/null || true
rm -f ~/Library/LaunchAgents/com.personalworkspace.rh-refresh.plist
```

**#555:** leave `rh-refresh` unloaded. GitHub #701 is gated in code:
`skipped` / `no_refresh_path` / timeout-with-fresh-as_of do not comment.

**#729:** Mac `fund-manager-daily` / `fund-manager-bp-poll` are retired.
Pi is the sole fund-manager producer (`FUND_MANAGER_PRODUCER.md`). Do not
reload those LaunchAgents — a stale Mac checkout still POSTs ntfy.sh.

### 6) Alerts = GitHub #701 only (#704)
Alerts include **producer host** and **error class** (`FCC · RH auth_fail · prism`).
Unit sets `FCC_HOST_TAG=prism`. Override with `config.json` → `notifications.host_tag`.

Every Pi signal (stale RH, need_llm, error, tip-health SUSTAINED,
`FCC_ALERT_KILL_SWITCH=1`) comments standing GitHub issue
[#701](https://github.com/cvolkernick/personal-workspace/issues/701)
(`GITHUB_TOKEN` from `~/.config/workflow-scheduler.env`). ntfy is retired.
Leftover `NTFY_TOKEN` / `notifications.ntfy_topic` is ignored with a warning
and never fails the publisher.

The phone topic `cvolk-grok-7f3k9x` is unused. Unsubscribe it in the ntfy
app if it still shows historical noise.

## Behavior
| Timer | Interval | Action |
|-------|----------|--------|
| `rh-refresh` | ~3h | MCP snapshot so FCC RH trade stays green |
| `ynab-refresh` | ~3h | YNAB One Card / RH Checking / X Money snapshots (#668) |
| `expenses-refresh` | ~3h | Personal Expense Sheet → `expenses_latest.json` (#1053). Does not push to the Mac. |
| `braiins-refresh` | ~4h | Braiins pool snapshot (`payouts` list) so Cash Streams mining stays green (#689) |
| `coinbase-price-refresh` | ~2h | Public BTC/USD spot so Cash Streams mining valuation stays green (#695) |
| `fund-manager` | weekdays ~12:30 | Rules HOLD if 60/40 ok; else Grok team review |
| `fund-manager-bp-poll` | ~15m | If agentic cash>0 or BP>0 → full team deploy (market hours) |

## Mac local FCC + Pi snapshots
Local Mac FCC does **not** share the Pi filesystem. To keep **RH trade** green on the laptop:

1. Pi (producer) writes `treasury/snapshots/robinhood_latest.json` on its 3h timer.
2. On Mac (consumer), `python3 -m treasury.rh_snapshot_sync` pulls via SCP.
   It does **not** push `robinhood_latest.json` back (no dual-write).
3. Local Mac MCP is backup-only (`TREASURY_RH_ROLE=backup`) — laptop FCC, not SoT.

```bash
# on Mac (work/treasury) — consumer pull
TREASURY_RH_ROLE=consumer TREASURY_SKIP_LOCAL_MCP=1 python3 -m treasury.rh_snapshot_sync --print
```

SSH target: defaults to `prism-agent@prism-gateway` (tailnet MagicDNS short name) → `/home/prism-agent/personal-workspace`.
`TREASURY_PI_SSH` is an optional override (e.g. `prism-agent@192.0.2.10`).

## Notifications
GitHub standing issue [#701](https://github.com/cvolkernick/personal-workspace/issues/701)
on need_llm / stale RH / error / kill-switch. Quiet on routine HOLD.
Host tag identifies which machine posted.
`PI_OPS_ALERT_ISSUE` overrides the standing issue number (default 701).
`config.json` → `notifications.ntfy_topic` and `NTFY_TOKEN` are ignored
(warn-only, #704).

## Auth (producer host = Pi)
See **`RH_PRODUCER.md` step 1**. Chris OAuth is created on Pi. Mac tokens do
not travel. Box RH MCP is spare only. Success must move `as_of`; auth-fail
must leave it. Mac re-auth is short-term only until Pi smoke is green.

## Panamerica Auto Fleet producer (FCC "Auto Fleet" tab)
Feeds `financial-command/auto-fleet.html` via `GET /api/auto-fleet`. Business-level
numbers only (no per-owner balances, no free-text line items). Do not install
until the PR is merged and Grok orders the Pi step.

1. Token file (read-scope team token, never committed, never logged):
   ```bash
   install -d -m 700 /home/prism-agent/.config
   install -m 600 /dev/null /home/prism-agent/.config/panamerica-fleet-read.env
   # edit in place; one line:
   # PANAMERICA_FLEET_READ_TOKEN=<read token>
   # optional: PANAMERICA_API_BASE=https://www.panamericafleet.com
   ```
   Alternative: `PANAMERICA_FLEET_TOKEN_FILE=/path/to/token` (file chmod 600).
2. Units (system units, `User=prism-agent`; the service reads
   `EnvironmentFile=-/home/prism-agent/.config/panamerica-fleet-read.env`):
   ```bash
   sudo cp treasury/deploy/panamerica-fleet-refresh.service treasury/deploy/panamerica-fleet-refresh.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl start panamerica-fleet-refresh.service   # one-shot smoke
   systemctl status panamerica-fleet-refresh.service --no-pager
   sudo systemctl enable --now panamerica-fleet-refresh.timer
   ```
3. Smoke: `curl -s http://127.0.0.1:8000/api/auto-fleet | python3 -m json.tool | head`
   shows `"available": true` and a fresh `as_of`; and
   `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/treasury/snapshots/panamerica_fleet_latest.json`
   returns `404` (static lockdown).

| Timer | Cadence | Writes |
|-------|---------|--------|
| `panamerica-fleet-refresh` | 30m (`OnBootSec=2min`, `Persistent=true`) | `treasury/snapshots/panamerica_fleet_latest.json` (month · ytd · all) |

FCC marks the tab stale after 90 min. A failed pull (401, network, bad JSON)
exits 1 and leaves the previous snapshot in place.
