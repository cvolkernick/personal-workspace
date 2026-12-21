# Agent Mail watcher + tailnet-only UI proxy (home Mac)

Self-contained, stdlib-only Python for Chris's always-on home Mac
(`Chris’s MacBook Pro`). Nothing here runs on the Pi. Everything lives in
`ops/agent-mail/`; removing this directory (or `git revert` of the merge
commit) removes the feature.

| File | Purpose |
|---|---|
| `agent_mail_watcher.py` | Zero-token watcher daemon: polls local MCP `:8765/mcp/` every 15 s, wakes `antigravity-home` (runs `agy`) and `grok-chief` (signed webhook POST). |
| `agent_mail_ui_proxy.py` | Header-injecting reverse proxy on `127.0.0.1:8766` for the Agent Mail web UI; `/mcp` hard-blocked. |
| `agent_mail_pwa.py` | Installable-PWA assets and HTML injection for `/mail`. |
| `agent_mail_autorefresh.py` | Silent 60s auto-refresh script injected into `/mail` HTML pages. |
| `agent_mail_common.py` | Shared secret-file, redacting-log and atomic-write helpers. |
| `com.cvolkernick.agent-mail-watcher.plist`, `com.cvolkernick.agent-mail-ui-proxy.plist` | LaunchAgent templates (`RunAtLoad`, `KeepAlive`, logs in `~/.agent-mail/logs/`). |
| `install-macos.sh` | Idempotent `install` / `uninstall` / `status` (supports `--dry-run`). |
| `tests/` | Unit/integration tests with loopback mock servers (auto-discovered by `scripts/run_ci_tests.py`). |

## Watcher behavior

* Reads the bearer from `~/.agent-mail/bearer` (trimmed; warns if group/world
  accessible; never logged — all log lines pass a redacting formatter).
* MCP Streamable HTTP client: `initialize` + `notifications/initialized`,
  keeps `Mcp-Session-Id`, re-initializes on session `404`, parses both JSON and
  SSE (`text/event-stream`) responses.
* Uses `fetch_inbox_events` (durable delivery cursor, body-free) per agent.
  On the first run with no saved cursor it calls `position_now` so only mail
  that arrives afterwards fires (`--start-at beginning` replays history).
  `CURSOR_EXPIRED` resumes from `oldest_available_cursor - 1`;
  `CURSOR_AHEAD` resets to the tail.
* State `~/.agent-mail/watcher-state.json` (0600, temp file + `os.replace`):
  per-agent `cursor`, `processed` message ids, and `pending` retries. The
  cursor only advances when every new message was handled; processed ids are
  checked again under the lock, so restarts or rewound cursors never
  double-fire. A singleton `flock` on `~/.agent-mail/locks/watcher.lock`
  stops two daemons running at once.
* `antigravity-home`: per-message `flock`
  (`locks/antigravity-home-<id>.lock`), reads the body with `fetch_inbox`
  (`include_bodies: true`, `mark_read: false`, so the peek is non-consuming),
  runs `agy -p <prompt> --output-format json` in the project dir, and appends a
  JSON line to `~/.agent-mail/logs/antigravity-acks.jsonl` (status
  `acked_logged`, agy exit code and output tail). Failures are logged and
  retried next cycle (max `AGENT_MAIL_MAX_ATTEMPTS`, default 5, then given up
  and logged). With `AGENT_MAIL_AGY_REPLY=1` the watcher also sends a
  `reply_message` ack itself (off by default: agy is told in the prompt to
  reply/ack through its own Agent Mail tools).
* `grok-chief`: one POST per cycle with new ids:
  `{"project": ..., "agent": "grok-chief", "message_ids": [...], "count": N}`.
  `Authorization: Bearer <grok-webhook-key>` if `~/.agent-mail/grok-webhook-key`
  is non-empty; `X-Agent-Mail-Signature: t=<unix>,v1=<hex HMAC-SHA256 of
  "<t>.<body>">` if `~/.agent-mail/grok-webhook-secret` is non-empty; both if
  both exist. No POST when there is nothing new. Non-2xx is retried next
  cycle. Each attempt is logged to `~/.agent-mail/logs/grok-wakes.jsonl`.
* `--once` runs a single cycle (exit 1 on poll errors); `--dry-run` performs
  no agy run, no POST and no state write; `--status` prints saved cursors.

| Env | Default |
|---|---|
| `AGENT_MAIL_HOME` | `~/.agent-mail` |
| `AGENT_MAIL_MCP_URL` | `http://127.0.0.1:8765/mcp/` |
| `AGENT_MAIL_PROJECT_KEY` | `/Users/cvolkernick/personal-workspace` |
| `AGENT_MAIL_WATCH_AGENTS` | `antigravity-home,grok-chief` |
| `AGENT_MAIL_POLL_SECONDS` | `15` |
| `AGENT_MAIL_START_AT` | `now` |
| `AGENT_MAIL_AGY_BIN` | `~/.local/bin/agy` |
| `AGENT_MAIL_AGY_CWD` | project key |
| `AGENT_MAIL_AGY_ARGS` | `--output-format json` |
| `AGENT_MAIL_AGY_TIMEOUT` | `900` (seconds) |
| `AGENT_MAIL_AGY_REPLY` | off |
| `AGENT_MAIL_GROK_WEBHOOK_URL` | `https://api2.cursor.sh/automations/webhook/b6e944b5-63db-5a49-9d65-8221a4fc45c4` |
| `AGENT_MAIL_MAX_ATTEMPTS` | `5` |

## UI proxy behavior

* Binds `127.0.0.1:8766` only (refuses non-loopback hosts).
* `/` → `302 /mail`. Forwards `/mail`, `/web-dashboard` and their sub-paths,
  `/static/*`, `/assets/*`, `/api/*`, `/favicon.ico` to
  `http://127.0.0.1:8765` (GET/HEAD/POST/PUT/PATCH/DELETE/OPTIONS; fixed and
  chunked bodies; streams responses; preserves status and content type).
* Strips any client `Authorization`, injects
  `Authorization: Bearer <bearer>` (re-read when the file changes), and drops
  any upstream response header that echoes the token.
* Installable PWA: the proxy serves `/mail/manifest.webmanifest`, `/mail/sw.js`
  (network-only service worker, `Service-Worker-Allowed: /mail`) and
  `/mail/icons/{icon-192,icon-512,apple-touch-icon}.png` directly (stdlib-generated
  PNGs, see `agent_mail_pwa.py`), and injects the manifest link, Apple/mobile
  web-app meta tags and the SW registration into `text/html` responses for
  `/mail` and `/mail/...` (idempotent; gzip upstream HTML is decoded and
  returned with an accurate `Content-Length`). Other responses pass through
  unchanged.
* Silent live auto-refresh: the same `/mail` HTML injection adds a
  dependency-free script (`agent_mail_autorefresh.py`) that fetches the
  current URL every 60s (`cache: 'no-store'`) and, when the markup changed,
  swaps `<main>` (or `<body>` inner content) in place while preserving
  scroll. Returning to the tab (`visibilitychange` / `focus`) refreshes if
  at least ~8s have passed. Ticks are skipped while the tab is hidden, a
  field is focused, a dialog is open, or text is selected. Network errors
  are swallowed so the UI never flashes an error banner.
* `/mcp`, `/mcp/`, `/mcp/...`, any case, percent-encoded or with dot segments
  (`/mail/../mcp`, `/mail/%2e%2e/mcp`, `/%6dcp`) → `404`, upstream never
  contacted. Paths outside the allowlist → `404`.

## Home-Mac install & verification plan

Run on `Chris’s MacBook Pro` as `cvolkernick` after this PR is merged and the
Mac checkout has the commit. Nothing below has been run yet.

1. **Pre-checks (read-only).**
   ```bash
   cd ~/personal-workspace && git log -1 --oneline
   ls -l ~/.agent-mail/                      # bearer must exist, mode 600
   ls -l ~/.agent-mail/grok-webhook-key ~/.agent-mail/grok-webhook-secret   # whichever exist
   ls -l ~/.local/bin/agy; ~/.local/bin/agy --version
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/mcp/   # expect 401/405 (server up, auth on)
   tailscale serve status; tailscale funnel status   # record :443 baseline (expect /mcp only)
   lsof -nP -iTCP:8766 -sTCP:LISTEN                  # expect nothing
   python3 ops/agent-mail/agent_mail_watcher.py --once --dry-run   # prints per-agent summary, no side effects
   ```
   If `agy` lives elsewhere, set `AGENT_MAIL_AGY_BIN` in the watcher plist
   before installing. Confirm the grok-chief webhook accepts the signing
   scheme actually configured (key and/or secret file).
2. **Dry-run the installer.**
   `bash ops/agent-mail/install-macos.sh install --dry-run`
3. **Install.** `bash ops/agent-mail/install-macos.sh install`
   (writes both plists to `~/Library/LaunchAgents/`, bootstraps them into
   `gui/$(id -u)`, runs `tailscale serve --bg --https=8443 http://127.0.0.1:8766`,
   saves the prior serve JSON under `~/.agent-mail/backups/`, and fails if the
   `:443` config changed or exposes `:8766`/`/mail`).
4. **Verify LaunchAgents.**
   ```bash
   launchctl print gui/$(id -u)/com.cvolkernick.agent-mail-watcher | grep -E 'state|pid'
   launchctl print gui/$(id -u)/com.cvolkernick.agent-mail-ui-proxy | grep -E 'state|pid'
   lsof -nP -iTCP:8766 -sTCP:LISTEN          # python on 127.0.0.1:8766 only
   tail -n 20 ~/.agent-mail/logs/agent-mail-watcher.err.log
   ```
5. **Verify proxy locally (no token in the request).**
   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8766/            # 302 -> /mail
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8766/mail         # 200
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8766/mail/static/tailwind-3.4.17.min.js  # 200
   for p in /mcp /mcp/ /mcp/foo /MCP /mail/../mcp '/mail/%2e%2e/mcp'; do
     curl -s -o /dev/null --path-as-is -w "$p %{http_code}\n" "http://127.0.0.1:8766$p"; done   # all 404
   curl -s -D - -o /dev/null http://127.0.0.1:8766/mail | grep -ci "$(cat ~/.agent-mail/bearer)"   # 0
   ```
6. **Verify tailnet + Funnel.**
   ```bash
   curl -s -o /dev/null -w '%{http_code}\n' https://chriss-macbook-pro.tailb1085a.ts.net:8443/mail   # 200 from a tailnet device
   curl -s -o /dev/null -w '%{http_code}\n' https://chriss-macbook-pro.tailb1085a.ts.net:8443/mcp/   # 404
   tailscale serve status; tailscale funnel status   # :443 unchanged vs step 1, still /mcp only
   curl -s -o /dev/null -w '%{http_code}\n' https://chriss-macbook-pro.tailb1085a.ts.net/mcp/        # same as before install
   curl -s -o /dev/null -w '%{http_code}\n' https://chriss-macbook-pro.tailb1085a.ts.net/mail        # must NOT be 200
   ```
7. **Verify watcher live.**
   ```bash
   python3 ops/agent-mail/agent_mail_watcher.py --status    # cursors positioned at tail after first daemon cycle
   ```
   Send one test Agent Mail message to `antigravity-home`: within ~15 s
   `~/.agent-mail/logs/antigravity-acks.jsonl` gets one line for it and `agy`
   runs once. Send one to `grok-chief`:
   `~/.agent-mail/logs/grok-wakes.jsonl` gets one `ok: true` line and Grok's
   routine wakes once. Then
   `launchctl kickstart -k gui/$(id -u)/com.cvolkernick.agent-mail-watcher`
   and confirm neither log gains a duplicate line for those ids.
8. **Rollback.**
   * Runtime only: `bash ops/agent-mail/install-macos.sh uninstall`
     (unloads/removes both LaunchAgents, `tailscale serve --https=8443 off`;
     `:443` untouched; `~/.agent-mail` state/logs kept).
   * Code: `git revert -m 1 <merge-sha-of-this-PR>` on `master`.
