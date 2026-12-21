#!/usr/bin/env bash
# Idempotent home-Mac installer for the Agent Mail watcher + UI proxy.
#
#   bash ops/agent-mail/install-macos.sh install     # install/reload both LaunchAgents, point tailnet :8443 at :8766
#   bash ops/agent-mail/install-macos.sh status      # show LaunchAgents, listeners, tailscale serve/funnel
#   bash ops/agent-mail/install-macos.sh uninstall   # unload + remove both LaunchAgents, turn off :8443 serve
#   add --dry-run to print actions without changing anything
#
# Never touches the :443 Tailscale (Funnel) config. Refuses to install if the
# :443 config exposes the UI proxy (:8766) or the web UI (/mail).
set -euo pipefail

ACTION="${1:-install}"
DRY_RUN=0
for a in "$@"; do [[ "$a" == "--dry-run" ]] && DRY_RUN=1; done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
AM_HOME="${AGENT_MAIL_HOME:-$HOME/.agent-mail}"
LA_DIR="$HOME/Library/LaunchAgents"
UID_NUM="$(id -u)"
PYTHON="${AGENT_MAIL_PYTHON:-/usr/bin/python3}"
TAILSCALE="${TAILSCALE:-$(command -v tailscale || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)}"
UI_HTTPS_PORT=8443
PROXY_PORT=8766
LABELS=(com.cvolkernick.agent-mail-watcher com.cvolkernick.agent-mail-ui-proxy)
BACKUP_DIR="$AM_HOME/backups"

log() { printf '[agent-mail install] %s\n' "$*"; }
run() { if [[ $DRY_RUN == 1 ]]; then printf '[dry-run] %s\n' "$*"; else "$@"; fi; }
die() { printf '[agent-mail install] ERROR: %s\n' "$*" >&2; exit 1; }

serve_json() { "$TAILSCALE" serve status --json 2>/dev/null || echo '{}'; }
funnel_json() { "$TAILSCALE" funnel status --json 2>/dev/null || serve_json; }

# Prints the :443 web handlers as JSON (sorted keys) for before/after comparison.
port_443_config() {
  "$PYTHON" -c '
import json, sys
d = json.load(sys.stdin) or {}
web = {k: v for k, v in (d.get("Web") or {}).items() if k.endswith(":443")}
tcp = {k: v for k, v in (d.get("TCP") or {}).items() if k == "443"}
print(json.dumps({"Web": web, "TCP": tcp}, sort_keys=True))
'
}

# Fails if any :443 handler proxies to the UI proxy or serves /mail.
check_443_no_ui() {
  "$PYTHON" -c '
import json, sys
d = json.load(sys.stdin) or {}
bad = []
for host, cfg in (d.get("Web") or {}).items():
    if not host.endswith(":443"):
        continue
    for path, h in (cfg.get("Handlers") or {}).items():
        proxy = str((h or {}).get("Proxy", ""))
        if ":8766" in proxy or path.rstrip("/").lower().startswith("/mail") or path.rstrip("/").lower().startswith("/web-dashboard"):
            bad.append(f"{host}{path} -> {proxy}")
if bad:
    print("443 exposes UI: " + "; ".join(bad))
    sys.exit(1)
'
}

render_plist() {
  local label="$1" dest="$2"
  sed -e "s|__HOME__|$HOME|g" -e "s|__REPO__|$REPO|g" -e "s|__PYTHON__|$PYTHON|g" \
    "$HERE/$label.plist" > "$dest"
}

preflight() {
  [[ "$(uname -s)" == "Darwin" || "${AGENT_MAIL_ALLOW_NON_DARWIN:-0}" == 1 ]] || die "macOS only"
  [[ -x "$PYTHON" ]] || die "python3 not found at $PYTHON"
  [[ -f "$AM_HOME/bearer" ]] || die "$AM_HOME/bearer missing"
  local mode
  if stat -f '%Lp' "$AM_HOME/bearer" >/dev/null 2>&1 && [[ "$(uname -s)" == "Darwin" ]]; then
    mode="$(stat -f '%Lp' "$AM_HOME/bearer")"
  else
    mode="$(stat -c '%a' "$AM_HOME/bearer")"
  fi
  if [[ "$mode" != "600" ]]; then
    log "WARNING: $AM_HOME/bearer mode is $mode (expected 600); fixing"
    run chmod 600 "$AM_HOME/bearer"
  fi
  if [[ ! -s "$AM_HOME/grok-webhook-key" && ! -s "$AM_HOME/grok-webhook-secret" ]]; then
    log "WARNING: neither grok-webhook-key nor grok-webhook-secret present; grok-chief wakes will be unsigned"
  fi
  [[ -x "$TAILSCALE" ]] || die "tailscale CLI not found (set TAILSCALE=...)"
}

do_install() {
  preflight
  run mkdir -p "$AM_HOME/logs" "$AM_HOME/locks" "$BACKUP_DIR" "$LA_DIR"
  run chmod 700 "$AM_HOME"

  local before_443
  before_443="$(serve_json | port_443_config)"
  serve_json | check_443_no_ui >/dev/null || die ":443 already exposes the UI proxy or /mail; fix Funnel config first"
  if [[ $DRY_RUN == 0 ]]; then
    serve_json > "$BACKUP_DIR/tailscale-serve-before-$(date +%Y%m%d-%H%M%S).json"
  fi

  for label in "${LABELS[@]}"; do
    local dest="$LA_DIR/$label.plist" tmp
    tmp="$(mktemp)"
    render_plist "$label" "$tmp"
    if [[ -f "$dest" ]] && cmp -s "$tmp" "$dest"; then
      log "$label plist unchanged"
    else
      log "writing $dest"
      run cp "$tmp" "$dest"
      run chmod 644 "$dest"
    fi
    rm -f "$tmp"
    run launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
    run launchctl bootstrap "gui/$UID_NUM" "$dest"
    run launchctl kickstart -k "gui/$UID_NUM/$label" || true
  done

  log "pointing tailnet-only https://<mac>:$UI_HTTPS_PORT at http://127.0.0.1:$PROXY_PORT"
  run "$TAILSCALE" serve --bg --https="$UI_HTTPS_PORT" "http://127.0.0.1:$PROXY_PORT"

  if [[ $DRY_RUN == 0 ]]; then
    sleep 2
    local after_443
    after_443="$(serve_json | port_443_config)"
    [[ "$before_443" == "$after_443" ]] || die ":443 serve config changed during install (before=$before_443 after=$after_443)"
    serve_json | check_443_no_ui >/dev/null || die ":443 exposes UI after install"
    funnel_json | check_443_no_ui >/dev/null || die "funnel exposes UI after install"
    log ":443 config unchanged and does not expose :8766 or /mail"
  fi
  log "install complete; see ops/agent-mail/README.md for verification"
}

do_uninstall() {
  for label in "${LABELS[@]}"; do
    run launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
    run rm -f "$LA_DIR/$label.plist"
    log "removed $label"
  done
  if [[ -x "$TAILSCALE" ]]; then
    run "$TAILSCALE" serve --https="$UI_HTTPS_PORT" off || true
  fi
  log "uninstall complete (:443 untouched; ~/.agent-mail state/logs kept)"
}

do_status() {
  for label in "${LABELS[@]}"; do
    launchctl print "gui/$UID_NUM/$label" 2>/dev/null | grep -E '^\s*(state|pid|last exit code)' | sed "s|^|$label |" || log "$label not loaded"
  done
  lsof -nP -iTCP:$PROXY_PORT -sTCP:LISTEN || log "nothing listening on :$PROXY_PORT"
  "$TAILSCALE" serve status || true
  "$TAILSCALE" funnel status || true
}

case "$ACTION" in
  install) do_install ;;
  uninstall) do_uninstall ;;
  status) do_status ;;
  *) die "usage: $0 {install|uninstall|status} [--dry-run]" ;;
esac
