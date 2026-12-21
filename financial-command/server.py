#!/usr/bin/env python3
"""Local server for Financial Command Center.

Serves static UI + APIs:
  GET  /api/treasury   — latest evaluation JSON
  GET  /api/config     — treasury/config.json
  GET  /api/watchlist  — watchlist + deep-dive summaries
  GET  /api/watchlist/deep-dive?symbol=BE — full deep-dive markdown
  GET  /api/capital-flows — income → channel flow model (+ optional live enrich)
  GET  /api/cash-streams — rolling YNAB + Braiins mining Sankey (live, no model file)
  GET  /api/cash-streams-rolling — 90d chart of 30d mean inflow and outflow; Lyft, Grubhub, Turo, Bitcoin, and other stacked under the inflow-plus-BTC envelope
  GET  /api/runway — cash-flow forecast timeline (live, never stored)
  GET  /api/auto-fleet — Panamerica Auto business financials (Pi snapshot, read-only)
  GET  /api/interest-spectrum — APR/APY visual spectrum (no invented rates)
  GET  /api/bias-spectrum — new-money consider-share (core + ready watchlist; not book weight)
  GET  /api/fund-waterfall — dynamic 3-level Agentic Fund allocation waterfall (fund_manager.json + watchlist.json)
  GET  /api/position?symbol=STRC — ticker dossier (stance, dive, policy, related)
  GET  /api/braiins       — Braiins Pool mining snapshot summary
  GET  /api/btc-network   — Bitcoin network hashrate, difficulty, hashprice/HP7 (mempool.space)
                            + live rent-vs-own signal (Braiins Hashpower best ask; signal only)
  GET  /api/coach         — financial coach allocation plan (pay on time)
  GET  /api/planned-actual — display-only sheet planned vs YNAB/USDC actual flags
  GET  /api/coinbase_sends — display-only Coinbase v2 USDC send-book snapshot
  GET  /api/ask/status    — Ask Grok financial advisor auth + model
  POST /api/ask           — {question} ask Grok about FCC/treasury domain
  POST /api/config     — merge-save manual fields / policy
  POST /api/refresh    — re-run treasury evaluation (live Coinbase)
  GET  /brief, /brief/YYYY-MM-DD/am|pm, /brief/archive — Daily Brief newspaper (#1091, brief.py)
  ANY  /fleet/*        — reverse-proxy → Auto Fleet (127.0.0.1:8796)
  ANY  /horizon/*      — reverse-proxy → Horizon Macro (127.0.0.1:8795). With
                         HORIZON_PUBLIC_ORIGIN set, GET/HEAD redirect to Horizon's
                         own origin (path + query kept); /horizon/api/* and
                         non-GET still proxy
                         Direct LAN :8795 needs HORIZON_BIND_HOST=0.0.0.0.

Usage:
  python3 financial-command/server.py
  python3 financial-command/server.py --port 8000
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import prism_public  # noqa: E402


def _ensure_tool_path() -> None:
    """launchd/ensure often starts us with PATH=/usr/bin:/bin — restore homebrew CLIs.

    Without this, `coinbase` / scp extras are invisible and Refresh silently keeps
    stale CB ages while reporting coinbase_treasury=ok (file fallback).
    """
    extras = [
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        str(Path.home() / ".local" / "bin"),
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    cur = (os.environ.get("PATH") or "").split(":")
    merged: list[str] = []
    seen: set[str] = set()
    for p in extras + cur:
        p = (p or "").strip()
        if not p or p in seen:
            continue
        if p in extras or Path(p).is_dir():
            seen.add(p)
            merged.append(p)
    os.environ["PATH"] = ":".join(merged)


_ensure_tool_path()


def _load_brief_module():
    """Daily Brief newspaper (#1091): load brief.py beside this file, lazily.

    Isolated so a broken brief module can never take the rest of FCC down.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "fcc_brief", Path(__file__).resolve().parent / "brief.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


_BRIEF_MOD = None


def brief_route(path: str):
    """(status, content_type, body) for /brief* and /api/brief/*, else None."""
    global _BRIEF_MOD
    if not (path == "/brief" or path.startswith("/brief/") or path.startswith("/api/brief/")):
        return None
    try:
        if _BRIEF_MOD is None:
            _BRIEF_MOD = _load_brief_module()
        return _BRIEF_MOD.route(path)
    except Exception as exc:  # noqa: BLE001 - never 500 the whole FCC on a bad edition
        sys.stderr.write(f"[fcc] brief route error: {exc!r}\n")
        body = (
            "<!doctype html><meta charset=utf-8><title>The Daily Brief</title>"
            "<p>The Daily Brief could not be rendered. Check the FCC log.</p>"
        )
        return 500, "text/html; charset=utf-8", body


from treasury.adapters import load_config, save_config  # noqa: E402
from treasury.financial_advisor import (  # noqa: E402
    AdvisorError,
    ask_financial_advisor,
    auth_status as advisor_auth_status,
)
from treasury.financial_coach import (  # noqa: E402
    build_coach_plan,
    load_snapshots as load_coach_snapshots,
)
from treasury.run_treasury import main as run_treasury_main  # noqa: E402
from treasury.watchlist_dashboard import (  # noqa: E402
    build_watchlist_dashboard,
    get_deep_dive_markdown,
)
from treasury.interest_spectrum import build_interest_spectrum  # noqa: E402
from treasury.bias_spectrum import build_bias_spectrum  # noqa: E402
from treasury.fund_waterfall import build_fund_waterfall  # noqa: E402
from treasury.position_dossier import get_position_dossier  # noqa: E402
from treasury.cash_streams import load_cash_streams, load_rolling_cash_series  # noqa: E402
from treasury.runway import load_runway  # noqa: E402
from treasury.panamerica_fleet_sync import load_auto_fleet_payload  # noqa: E402
from treasury.planned_actual import load_planned_actual  # noqa: E402
from treasury.coinbase_usdc_sends import (  # noqa: E402
    load_send_book,
    merge_standing_into_book,
)

BRAIINS_SNAPSHOT = ROOT / "treasury" / "snapshots" / "braiins_latest.json"
BTC_NETWORK_SNAPSHOT = ROOT / "treasury" / "snapshots" / "btc_network_latest.json"
# FCC Auto Fleet tab (v1). Written by treasury/panamerica_fleet_sync.py on the
# Pi timer. Served only through /api/auto-fleet (sanitized); the raw file stays
# 404 under the static lockdown like every other treasury/snapshots/* file.
AUTO_FLEET_SNAPSHOT = ROOT / "treasury" / "snapshots" / "panamerica_fleet_latest.json"
_YNAB_REFRESH_COOLDOWN_S = 300.0  # don't hammer YNAB more than once / 5 min
_last_ynab_refresh_ts = 0.0
_EXPENSES_REFRESH_COOLDOWN_S = 300.0
_last_expenses_refresh_ts = 0.0
# Set in main() from --offline / --consumer. Used for initial boot + consumer detect.
_SERVER_STARTED_OFFLINE = False
_SERVER_CONSUMER = False


def _coinbase_cli_available() -> bool:
    """Fail closed: missing helper / import → no CLI."""
    try:
        from treasury.adapters import _resolve_coinbase_bin

        return bool(_resolve_coinbase_bin())
    except Exception:
        return False


def _has_ynab_token() -> bool:
    try:
        from treasury.ynab_sync import load_ynab_token

        tok, _ = load_ynab_token()
        return bool(tok)
    except Exception:
        return False


def _is_snapshot_consumer() -> bool:
    """True when this host should not run live YNAB/CB (full re-read only).

    --offline alone is only a *boot* hint (Mac ensure uses it for fast start).
    Full consumer = explicit --consumer / FCC_OFFLINE_CONSUMER, or no YNAB
    token *and* no Coinbase CLI. Probe/import failures fail closed (no creds).

    A host with YNAB but no Coinbase CLI is *not* a full consumer (Pi): Refresh
    still live-fetches YNAB/Sheet; Coinbase stays on the Mac snapshot.
    """
    from treasury.adapters import should_force_offline_consumer

    env_on = os.environ.get("FCC_OFFLINE_CONSUMER", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    return should_force_offline_consumer(
        explicit=_SERVER_CONSUMER,
        env_consumer=env_on,
        has_ynab_token=_has_ynab_token(),
        has_coinbase_cli=_coinbase_cli_available(),
    )


def _snapshot_age_hours(path: Path) -> float | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        iso = data.get("as_of")
        if not iso:
            return None
        from datetime import datetime, timezone

        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - t).total_seconds() / 3600.0
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def _ynab_cash_stale(max_hours: float = 6.0) -> bool:
    """True if any YNAB cash feed is missing or older than max_hours."""
    for name in ("x_money_latest.json", "one_card_latest.json", "rh_checking_latest.json"):
        age = _snapshot_age_hours(ROOT / "treasury" / "snapshots" / name)
        if age is None or age > max_hours:
            return True
    return False


def _maybe_refresh_ynab_for_coach(*, force: bool = False) -> bool:
    """Run ynab_sync when cash feeds are stale (or force). Returns True if sync ran."""
    global _last_ynab_refresh_ts
    import time

    now = time.time()
    if not force and now - _last_ynab_refresh_ts < _YNAB_REFRESH_COOLDOWN_S:
        return False
    if not force and not _ynab_cash_stale(6.0):
        return False
    try:
        from treasury.ynab_sync import main as ynab_main

        ynab_main([])
        _last_ynab_refresh_ts = time.time()
        sys.stderr.write("[fcc] coach: ynab_sync refreshed cash feeds\n")
        return True
    except SystemExit:
        _last_ynab_refresh_ts = time.time()
        return True
    except Exception as e:
        sys.stderr.write(f"[fcc] coach ynab_sync warning: {e}\n")
        return False


def _expenses_snapshot_stale() -> bool:
    """True when expenses_latest.json is missing or older than the sheet threshold.

    The expense sheet is a public CSV. Prism can refresh it in --offline
    consumer mode; this does not require a YNAB token.
    """
    from treasury.expenses_sync import expenses_freshness

    path = ROOT / "treasury" / "snapshots" / "expenses_latest.json"
    data = None
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
    fresh = expenses_freshness(data if isinstance(data, dict) else None)
    return bool(fresh.get("stale"))


def _maybe_refresh_expenses_for_coach(*, force: bool = False) -> bool:
    """Pull the expense sheet when the snapshot is stale. Returns True if sync ran.

    FCC on Prism is started with --offline, so boot never reaches expenses_sync.
    /api/coach is the read path. A stale file is refreshed here, and
    expenses-refresh.timer covers the clock between visits (#1053).
    """
    global _last_expenses_refresh_ts

    now = time.time()
    if not force and now - _last_expenses_refresh_ts < _EXPENSES_REFRESH_COOLDOWN_S:
        return False
    if not force and not _expenses_snapshot_stale():
        return False
    try:
        from treasury.expenses_sync import main as exp_main

        rc = exp_main([])
        _last_expenses_refresh_ts = time.time()
        if rc not in (0, None):
            sys.stderr.write(f"[fcc] coach expenses_sync failed rc={rc}\n")
            return False
        sys.stderr.write("[fcc] coach: expenses_sync refreshed expense sheet\n")
        return True
    except SystemExit:
        _last_expenses_refresh_ts = time.time()
        return True
    except Exception as e:
        sys.stderr.write(f"[fcc] coach expenses_sync warning: {e}\n")
        return False


def _braiins_live() -> dict:
    """Public Braiins summary for FCC main dash + capital-flows (no secrets)."""
    if not BRAIINS_SNAPSHOT.is_file():
        return {
            "ok": False,
            "status": "missing",
            "error": (
                "no braiins_latest.json — Pi producer braiins-refresh.timer "
                "(token at ~/.config/braiins/token on prism-agent)"
            ),
        }
    try:
        bd = json.loads(BRAIINS_SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return {"ok": False, "status": "error", "error": str(e)}
    if not isinstance(bd, dict):
        return {"ok": False, "status": "error", "error": "invalid braiins snapshot"}
    if not bd.get("ok"):
        err = bd.get("error") or "sync failed"
        if err == "token_missing":
            err = (
                "token missing on Pi — ~/.config/braiins/token (prism-agent, mode 600) "
                "or BRAIINS_POOL_TOKEN; never treasury/config.json"
            )
        return {
            "ok": False,
            "status": "token_missing" if bd.get("error") == "token_missing" else "error",
            "error": err,
            "as_of": bd.get("as_of"),
        }
    workers = bd.get("workers") or []
    # Compact worker list for UI
    worker_rows = []
    for w in workers[:20]:
        if not isinstance(w, dict):
            continue
        worker_rows.append(
            {
                "name": w.get("name"),
                "state": w.get("state"),
                "hash_rate_24h": w.get("hash_rate_24h"),
                "hash_rate_5m": w.get("hash_rate_5m"),
                "hash_rate_unit": w.get("hash_rate_unit") or bd.get("hash_rate_unit"),
            }
        )
    outlook = bd.get("payout_outlook") if isinstance(bd.get("payout_outlook"), dict) else {}
    return {
        "ok": True,
        "status": "live",
        "username": bd.get("username"),
        "hash_rate_5m": bd.get("hash_rate_5m"),
        "hash_rate_60m": bd.get("hash_rate_60m"),
        "hash_rate_24h": bd.get("hash_rate_24h"),
        "hash_rate_unit": bd.get("hash_rate_unit") or "Gh/s",
        "ok_workers": bd.get("ok_workers"),
        "low_workers": bd.get("low_workers"),
        "off_workers": bd.get("off_workers"),
        "dis_workers": bd.get("dis_workers"),
        "today_reward_btc": bd.get("today_reward_btc"),
        "estimated_reward_btc": bd.get("estimated_reward_btc"),
        "current_balance_btc": bd.get("current_balance_btc"),
        "all_time_reward_btc": bd.get("all_time_reward_btc"),
        "last_payout_btc": bd.get("last_payout_btc"),
        "last_payout_at": bd.get("last_payout_at"),
        "worker_count": bd.get("worker_count"),
        "workers": worker_rows,
        "daily_reward_avg_btc": bd.get("daily_reward_avg_btc") or outlook.get("daily_reward_avg_btc"),
        "payout_outlook": outlook or None,
        "next_payout_est_at": bd.get("next_payout_est_at") or outlook.get("next_payout_est_at"),
        "next_payout_threshold_btc": bd.get("next_payout_threshold_btc")
        or outlook.get("threshold_btc"),
        "next_payout_progress_pct": bd.get("next_payout_progress_pct")
        or outlook.get("progress_pct"),
        "days_to_next_payout_est": bd.get("days_to_next_payout_est")
        or outlook.get("days_to_threshold_est"),
        "as_of": bd.get("as_of"),
        "source": "braiins_pool_api",
    }


def _btc_network_live() -> dict:
    """Public Bitcoin network hashrate, difficulty, and hashprice for the FCC Bitcoin tab."""
    try:
        from treasury.btc_network_sync import btc_network_payload

        data = btc_network_payload(refresh_if_stale=True, path=BTC_NETWORK_SNAPSHOT)
    except Exception as e:
        return {
            "ok": False,
            "status": "error",
            "error": f"btc network attach failed: {e}",
        }
    if isinstance(data, dict):
        # Rent-vs-own is a live, signal-only line. It must never break this route.
        data = dict(data)
        try:
            from treasury.rent_vs_own import rent_vs_own_live

            data["rent_vs_own"] = rent_vs_own_live()
        except Exception as e:  # noqa: BLE001
            data["rent_vs_own"] = {
                "ok": False,
                "status": "unavailable",
                "label": "signal only",
                "signal_only": True,
                "verdict": None,
                "error": f"rent-vs-own attach failed: {e}",
            }
        return data
    return {"ok": False, "status": "error", "error": "invalid btc network payload"}


def _capital_flows_ynab_fetch(since: str) -> dict:
    """Live YNAB pull for Capital Flows card totals (patched in tests)."""
    from treasury.cash_streams import fetch_ynab_window

    return fetch_ynab_window(since)


def _capital_flows_income_by_card(income_sources: list) -> dict | None:
    """30d inflow per income card; None when no card maps a YNAB category or YNAB fails."""
    from treasury.capital_flows_income import (
        DEFAULT_WINDOW_DAYS,
        category_map,
        income_by_card,
    )

    from datetime import date, timedelta

    if not category_map(income_sources):
        return None
    today = date.today()
    since = (today - timedelta(days=DEFAULT_WINDOW_DAYS - 1)).isoformat()
    try:
        pulled = _capital_flows_ynab_fetch(since)
    except Exception as e:  # noqa: BLE001 — never break the map on YNAB errors
        sys.stderr.write(f"[fcc] capital-flows ynab warning: {e}\n")
        return None
    if not isinstance(pulled, dict) or not pulled.get("ok"):
        return None
    return income_by_card(
        pulled.get("transactions") or [],
        income_sources=income_sources,
        category_groups=pulled.get("category_groups") or [],
        on_budget_ids=pulled.get("on_budget_ids"),
        tracking_outflow_ids=pulled.get("tracking_outflow_ids"),
        today=today,
    )


def _capital_flows_payload() -> dict:
    """Load investment/capital_flows.json and lightly enrich from YNAB snapshots."""
    path = ROOT / "investment" / "capital_flows.json"
    if not path.is_file():
        return {"ok": False, "error": "investment/capital_flows.json missing"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {"ok": False, "error": str(e)}
    if not isinstance(data, dict):
        return {"ok": False, "error": "capital_flows.json must be an object"}
    data = dict(data)
    data["ok"] = True
    live: dict = {}
    # X Money snapshot may include Lyft inflows
    xm = ROOT / "treasury" / "snapshots" / "x_money_latest.json"
    if xm.is_file():
        try:
            xmd = json.loads(xm.read_text(encoding="utf-8"))
            lyft = 0.0
            for t in xmd.get("transactions") or []:
                payee = str(t.get("payee") or "").lower()
                amt = t.get("amount_display")
                if amt is None:
                    amt = t.get("amount")
                try:
                    amt_f = float(amt or 0)
                except (TypeError, ValueError):
                    amt_f = 0.0
                if "lyft" in payee and amt_f > 0:
                    lyft += amt_f
            live["lyft_inflow_from_x_money_txs"] = round(lyft, 2)
            live["x_money_inflow_30d"] = xmd.get("inflow_30d")
            live["x_money_as_of"] = xmd.get("as_of")
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    exp = ROOT / "treasury" / "snapshots" / "expenses_latest.json"
    if exp.is_file():
        try:
            ed = json.loads(exp.read_text(encoding="utf-8"))
            sm = ed.get("summary") or {}
            live["coinbase_funded_monthly_est"] = sm.get("coinbase_funded_monthly")
            live["rh_checking_funded_monthly_est"] = sm.get(
                "rh_checking_funded_monthly"
            ) or sm.get("rh_funded_monthly")
            live["fleet_monthly_est"] = sm.get("fleet_monthly")
            live["collateral_monthly_est"] = sm.get(
                "collateral_investments_monthly"
            ) or sm.get("collateral_monthly")
            live["personal_monthly_est"] = sm.get("personal_monthly")
            live["upcoming_expense_monthly_est"] = sm.get(
                "upcoming_expense_monthly"
            ) or sm.get("combined_monthly")
            # Burn pay-from: summary.by_source (Essential + funded unique Fleet)
            tabs = ed.get("tabs") or {}
            ess_tab = tabs.get("Essential") or tabs.get("Personal") or {}
            by_src = sm.get("by_source_monthly") or (
                ess_tab.get("by_source_monthly") or {}
            )
            if sm.get("x_money_funded_monthly") is not None:
                live["x_money_funded_monthly_est"] = sm.get("x_money_funded_monthly")
            elif by_src.get("X Money") is not None:
                live["x_money_funded_monthly_est"] = by_src.get("X Money")
            if by_src.get("Coinbase") is not None:
                live["coinbase_funded_monthly_est"] = by_src.get(
                    "Coinbase", live.get("coinbase_funded_monthly_est")
                )
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    # #1133: per-card YNAB inflows (cards with ynab_category, e.g. Panamerica Auto)
    by_card = _capital_flows_income_by_card(data.get("income_sources") or [])
    if by_card is not None:
        live["income_by_card_30d"] = by_card.get("totals")
        live["income_by_card_window"] = by_card.get("window")
    # Braiins Pool mining snapshot (treasury/braiins_sync.py)
    br = _braiins_live()
    live["braiins"] = br
    integ = data.get("integrations")
    if isinstance(integ, dict) and isinstance(integ.get("braiins_pool"), dict):
        bp = dict(integ["braiins_pool"])
        bp["status"] = br.get("status") or ("live" if br.get("ok") else "error")
        if br.get("as_of"):
            bp["last_sync"] = br.get("as_of")
        data["integrations"] = {**integ, "braiins_pool": bp}
    data["live"] = live
    # Prefer simpler key for SVG caption (express-pay Lyft on X Money)
    if live.get("lyft_inflow_from_x_money_txs") is not None:
        data["live"]["lyft_inflow_30d"] = live["lyft_inflow_from_x_money_txs"]
    return data


def _root_fcc_file_remap(path: str) -> str | None:
    """Map /foo.ext → /financial-command/foo.ext when that sibling exists.

    Live FCC is served with directory=ROOT. GET/HEAD / remaps to
    /financial-command/index.html, so relative More-page links
    (interest-spectrum.html, nav-fleet.js, …) hit origin-root 404s
    unless we remap. Workspace files/dirs at ROOT keep priority.
    Only a basename under financial-command/ is eligible (no path traversal).
    Pretty /interest-spectrum maps to interest-spectrum.html when that file exists.
    Pretty /bias-spectrum maps to bias-spectrum.html when that file exists.
    """
    name = path.lstrip("/")
    if not name or "/" in name or name.startswith(".") or ".." in name:
        return None
    if (ROOT / name).exists():
        return None
    fcc_dir = ROOT / "financial-command"
    direct = fcc_dir / name
    if direct.is_file():
        return f"/financial-command/{name}"
    if "." not in name:
        html = fcc_dir / f"{name}.html"
        if html.is_file():
            return f"/financial-command/{name}.html"
    return None


# Same-origin PWA lenses. The proxy always dials loopback, including when
# HORIZON_BIND_HOST=0.0.0.0 (that bind still accepts 127.0.0.1).
# Fleet backend: auto-fleet/server.py on this work/treasury pin
# (auto-fleet.service → 127.0.0.1:8796). Missing tree → /fleet/ 502.
LENS_UPSTREAMS = {
    "/fleet": ("127.0.0.1", 8796),
    "/horizon": ("127.0.0.1", 8795),
}
_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
}
_PROXY_TIMEOUT = 20.0
_ROOT_ABS_REF = re.compile(
    rb'(?P<pre>((?:src|href|action)\s*=\s*["\']|fetch\(\s*["\']|url\(\s*["\']?))'
    rb'/(?!/)'
    rb'(?P<rest>[^"\')\s]*)'
)


# Horizon on its own origin (Tailscale Serve on its own HTTPS port). FCC's
# manifest and root worker use scope "/", so while Horizon lives under
# /horizon/ on this origin a browser treats it as part of FCC and only offers
# "Open in FCC". With HORIZON_PUBLIC_ORIGIN set, FCC redirects there instead.
# /horizon/api/* keeps proxying (health checks, orchestra), as do non-GET calls.
_HORIZON_PREFIX = "/horizon"

# Served at /horizon/sw.js once Horizon has moved: replaces the #1119 worker
# registered at scope /horizon/ on this origin, clears its caches, and
# unregisters itself so the old in-FCC install shell does not linger.
HORIZON_RETIRE_SW = b"""/* Horizon moved to its own origin. Retire the old /horizon/ worker. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (keys) {
        return Promise.all(keys.filter(function (k) {
          return k.indexOf("horizon-shell-") === 0;
        }).map(function (k) { return caches.delete(k); }));
      })
      .then(function () { return self.registration.unregister(); })
  );
});
"""


def horizon_public_origin() -> str:
    return prism_public.horizon_public_origin()


def normalize_horizon_rest(rest: str) -> str:
    """Normalize the path after /horizon before redirecting.

    Collapses repeated slashes, drops "." segments and resolves ".." without
    ever climbing above Horizon's root (also when percent-encoded as %2e).
    Other segments keep their original encoding. A trailing slash is kept.
    """
    out: list[str] = []
    for seg in (rest or "/").split("/"):
        dec = unquote(seg).lower()
        if dec in ("", "."):
            continue
        if dec == "..":
            if out:
                out.pop()
            continue
        out.append(seg)
    norm = "/" + "/".join(out)
    if out and (rest or "").endswith("/"):
        norm += "/"
    return norm


def horizon_redirect_target(raw_path: str, method: str, origin: str | None = None) -> str | None:
    """Location on Horizon's own origin for an FCC /horizon/* request, else None.

    /horizon                         -> {origin}/
    /horizon/daily-brief/2026-10-11/pm?x=1 -> {origin}/daily-brief/2026-10-11/pm?x=1
    //horizon//daily-brief/./x/../archive -> {origin}/daily-brief/archive (normalized)
    None when HORIZON_PUBLIC_ORIGIN is unset, for non-GET/HEAD, for
    /horizon/api/*, and for /horizon/sw.js (served as a retiring worker).
    """
    origin = horizon_public_origin() if origin is None else origin
    if not origin or method not in ("GET", "HEAD"):
        return None
    parsed = urlparse(raw_path)
    path = parsed.path
    if not (path == _HORIZON_PREFIX or path.startswith(_HORIZON_PREFIX + "/")):
        return None
    rest = normalize_horizon_rest(path[len(_HORIZON_PREFIX):] or "/")
    if rest == "/api" or rest.startswith("/api/") or rest == "/sw.js":
        return None
    target = origin + rest
    if parsed.query:
        target += "?" + parsed.query
    # Strip anything that could split the header.
    return "".join(ch for ch in target if ch >= " " and ch != "\x7f")


def lens_proxy_spec(path: str) -> tuple[str, str, tuple[str, int]] | None:
    """Map /fleet/foo → ('/fleet', '/foo', upstream). None if not a lens path."""
    for prefix, addr in LENS_UPSTREAMS.items():
        if path == prefix or path.startswith(prefix + "/"):
            rest = path[len(prefix) :] or "/"
            if not rest.startswith("/"):
                rest = "/" + rest
            return prefix, rest, addr
    return None


def rewrite_root_absolute(body: bytes, prefix: str, content_type: str) -> bytes:
    """Prefix root-absolute asset/API URLs so they stay under /fleet or /horizon.

    Auto Fleet and Horizon were written for their own origin root (fetch("/api/…")).
    Under a path prefix those requests would escape to FCC. Same bug class as #677,
    in reverse.
    """
    ctype = (content_type or "").lower()
    is_html = "html" in ctype
    is_js = "javascript" in ctype or "ecmascript" in ctype
    is_css = "css" in ctype
    if not (is_html or is_js or is_css) or not body:
        return body
    pref = prefix.encode("ascii")
    if not pref.startswith(b"/"):
        pref = b"/" + pref
    pref = pref.rstrip(b"/")
    token = pref[1:]  # b"fleet"

    def _sub(m: re.Match[bytes]) -> bytes:
        rest = m.group("rest") or b""
        if rest == token or rest.startswith(token + b"/"):
            return m.group(0)
        return m.group("pre") + pref + b"/" + rest

    out = _ROOT_ABS_REF.sub(_sub, body)
    if is_html and b"<base " not in out.lower():
        base = b'<base href="' + pref + b'/">'
        out, n = re.subn(rb"(<head[^>]*>)", rb"\1" + base, out, count=1, flags=re.I)
        if n == 0:
            out = base + out
    return out


def rewrite_location(location: str, prefix: str, host: str, port: int) -> str:
    if not location:
        return location
    loc = location.strip()
    origin = f"http://{host}:{port}"
    if loc.startswith(origin):
        loc = loc[len(origin) :] or "/"
    if loc.startswith("/"):
        if loc == prefix or loc.startswith(prefix + "/"):
            return loc
        return prefix + loc
    return loc


# Static lockdown (Chris 2026-12-12). The handler's document root is still the
# repo ROOT (remaps and /financial-command/* URLs depend on it), but only
# allowlisted FCC UI assets are ever served: top-level files in
# financial-command/ plus financial-command/vendor/, with a UI extension.
# Everything else (treasury/config.json, treasury/snapshots/*, .git/*, *.py,
# *.json runtime files, tests/, deploy/, docs/, README.md, dotfiles, other
# products' trees, traversal and symlinks out of financial-command/) is 404.
FCC_DIR = ROOT / "financial-command"
FCC_STATIC_EXTENSIONS = frozenset(
    {".html", ".js", ".css", ".png", ".ico", ".svg", ".webmanifest", ".woff", ".woff2"}
)
FCC_STATIC_SUBDIRS = frozenset({"vendor"})
# Top-level FCC pages that must stay reachable (asserted by tests). The rule
# above already admits them; this set documents the tab pages explicitly.
FCC_PAGES = frozenset(
    {
        "index.html",
        "capital-flows.html",
        "cash-streams.html",
        "runway.html",
        "watchlist.html",
        "interest-spectrum.html",
        "bias-spectrum.html",
        "position.html",
        "auto-fleet.html",
    }
)
_FCC_STATIC_PREFIX = "/financial-command/"
_STATIC_DENIED = FCC_DIR / ".fcc-static-denied" / "404"


def fcc_static_file(url_path: str) -> Path | None:
    """Return the allowlisted FCC static file for a (remapped) URL path, else None.

    url_path is the request path after FCC's own remaps (query and fragment
    are ignored). It is percent-decoded once, the same way the stdlib handler
    decodes it, and must name a regular file that resolves inside
    financial-command/ (top level or an allowlisted subdir).
    """
    raw = urlparse(url_path or "").path
    path = unquote(raw)
    if not path.startswith(_FCC_STATIC_PREFIX):
        return None
    if "\x00" in path or "\\" in path:
        return None
    rel = path[len(_FCC_STATIC_PREFIX):]
    if not rel:
        return None
    parts = rel.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.startswith(".") or part == "__pycache__":
            return None
    if len(parts) > 2:
        return None
    if len(parts) == 2 and parts[0] not in FCC_STATIC_SUBDIRS:
        return None
    if Path(parts[-1]).suffix.lower() not in FCC_STATIC_EXTENSIONS:
        return None
    try:
        base = FCC_DIR.resolve(strict=True)
        real = FCC_DIR.joinpath(*parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    allowed_parents = {base} | {base / sub for sub in FCC_STATIC_SUBDIRS}
    if real.parent not in allowed_parents:
        return None
    if real.suffix.lower() not in FCC_STATIC_EXTENSIONS or not real.is_file():
        return None
    return real


def _root_fcc_js_remap(path: str) -> str | None:
    """JS-only slice of origin aliases (kept for existing tests)."""
    name = path.lstrip("/")
    if not name.endswith(".js"):
        return None
    return _root_fcc_file_remap(path)


DEFAULT_BIND_HOST = "127.0.0.1"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
_PWA_ORIGIN_TOKEN = b"__FCC_PUBLIC_ORIGIN__"


def prism_public_origin() -> str:
    """Validated PRISM_PUBLIC_BASE, or "" when unset or invalid.

    On prism, set PRISM_PUBLIC_BASE in a financial-command.service drop-in
    (see financial-command/README.md). An empty result must not redirect.
    """
    return prism_public.prism_public_origin()


def canonical_https_host() -> str:
    return prism_public.canonical_https_host()


def pwa_js_body() -> bytes:
    """Serve pwa.js with the origin token replaced from PRISM_PUBLIC_BASE.

    Unset or invalid leaves the constant empty so the page does not redirect.
    """
    raw = (ROOT / "financial-command" / "pwa.js").read_bytes()
    origin = prism_public_origin().encode("ascii")
    return raw.replace(_PWA_ORIGIN_TOKEN, origin)


def resolve_bind_host(
    explicit: str | None = None,
    environ: dict[str, str] | None = None,
) -> str:
    """Bind address. Explicit --host wins, else FCC_BIND_HOST, else 127.0.0.1.

    FCC_BIND_HOST=0.0.0.0 restores the previous all-interfaces listen.
    """
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    env = os.environ if environ is None else environ
    raw = (env.get("FCC_BIND_HOST") or "").strip()
    return raw or DEFAULT_BIND_HOST
_PWA_MANIFEST_PATHS = (
    "/manifest.webmanifest",
    "/financial-command/manifest.webmanifest",
)


def parse_host_header(host: str) -> tuple[str, int | None]:
    raw = (host or "").strip().lower()
    if not raw:
        return "", None
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return raw, None
        name = raw[: end + 1]
        rest = raw[end + 1 :]
        if rest.startswith(":") and rest[1:].isdigit():
            return name, int(rest[1:])
        return name, None
    if raw.count(":") == 1:
        name, port_s = raw.split(":", 1)
        if port_s.isdigit():
            return name, int(port_s)
    return raw, None


def is_pwa_install_origin(*, host: str = "", forwarded_proto: str = "") -> bool:
    """True when this request is the canonical HTTPS PWA origin or loopback.

    Tailscale Serve terminates TLS and forwards HTTP to 127.0.0.1:8000.
    The browser origin is PRISM_PUBLIC_BASE when that value is a valid https
    origin. Host is the cert CN (no :8000) and/or X-Forwarded-Proto: https.
    Plain-HTTP on a non-canonical host stays browse-only so Chromium does not
    install an insecure app (#749). Direct LAN :8000 is closed unless
    FCC_BIND_HOST=0.0.0.0. Loopback stays installable: it is a secure context
    and the unit tests bind 127.0.0.1. An unset or invalid base yields no
    canonical host, so a placeholder hostname is never treated as installable.
    """
    proto = (forwarded_proto or "").split(",")[0].strip().lower()
    if proto == "https":
        return True
    name, port = parse_host_header(host)
    if name in _LOOPBACK_HOSTS:
        return True
    canon = canonical_https_host()
    if canon and name == canon and port in (None, 443):
        return True
    return False


def build_pwa_manifest(*, install_origin: bool) -> dict:
    path = ROOT / "financial-command" / "manifest.webmanifest"
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        data = {}
    if install_origin:
        return data
    data = dict(data)
    data["display"] = "browser"
    data["id"] = "/lan-browse"
    return data


class FCCHandler(SimpleHTTPRequestHandler):
    # PWA manifest MIME (stdlib map often serves .webmanifest as octet-stream)
    extensions_map = {
        **getattr(SimpleHTTPRequestHandler, "extensions_map", {}),
        ".webmanifest": "application/manifest+json",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".png": "image/png",
        ".html": "text/html; charset=utf-8",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[fcc] " + (fmt % args) + "\n")

    def translate_path(self, path: str) -> str:
        # Static lockdown: only allowlisted FCC assets map to a real file.
        # Anything else maps to a path that never exists, so the stdlib
        # send_head answers 404 (GET and HEAD alike).
        hit = fcc_static_file(path)
        return str(hit) if hit is not None else str(_STATIC_DENIED)

    def list_directory(self, path):  # noqa: ANN001 - stdlib signature
        # Never emit directory listings.
        self.send_error(404, "File not found")
        return None

    def end_headers(self) -> None:
        # Phone browsers 304-cache index.html hard; always revalidate static UI.
        self.send_header("Cache-Control", "no-store, max-age=0")
        path = urlparse(getattr(self, "path", "") or "").path
        if path.endswith("/sw.js") or path == "/sw.js":
            self.send_header("Service-Worker-Allowed", "/")
        super().end_headers()

    def _json(self, code: int, payload: dict) -> None:
        if not isinstance(payload, dict):
            payload = {"ok": False, "error": "invalid payload type"}
        try:
            body = json.dumps(payload, default=str).encode("utf-8")
        except (TypeError, ValueError) as e:
            body = json.dumps(
                {"ok": False, "error": f"json encode failed: {e}"}
            ).encode("utf-8")
            code = 500
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}

    def _maybe_redirect_horizon(self) -> bool:
        origin = horizon_public_origin()
        if not origin:
            return False
        path = urlparse(self.path).path
        is_hz = path == _HORIZON_PREFIX or path.startswith(_HORIZON_PREFIX + "/")
        rest = normalize_horizon_rest(path[len(_HORIZON_PREFIX):]) if is_hz else ""
        if rest == "/sw.js" and self.command in ("GET", "HEAD"):
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(HORIZON_RETIRE_SW)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(HORIZON_RETIRE_SW)
            return True
        target = horizon_redirect_target(self.path, self.command, origin)
        if target is None:
            return False
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return True

    def _maybe_proxy_lens(self) -> bool:
        if self._maybe_redirect_horizon():
            return True
        path = urlparse(self.path).path
        if path in LENS_UPSTREAMS:
            self.send_response(302)
            self.send_header("Location", path + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        spec = lens_proxy_spec(path)
        if spec is None:
            return False
        self._proxy_lens(*spec)
        return True

    def _proxy_lens(self, prefix: str, upstream_path: str, addr: tuple[str, int]) -> None:
        host, port = addr
        parsed = urlparse(self.path)
        qs = ("?" + parsed.query) if parsed.query else ""
        target = f"http://{host}:{port}{upstream_path}{qs}"
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None
        headers = {}
        for key, val in self.headers.items():
            if key.lower() in _HOP_BY_HOP or key.lower() == "host":
                continue
            headers[key] = val
        headers["Host"] = f"{host}:{port}"
        headers["X-Forwarded-Prefix"] = prefix
        headers["X-Forwarded-Host"] = self.headers.get("Host") or ""
        req = urllib.request.Request(
            target,
            data=body,
            method=self.command,
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=_PROXY_TIMEOUT) as resp:
                raw = resp.read() if self.command != "HEAD" else b""
                ctype = resp.headers.get("Content-Type") or ""
                if self.command != "HEAD":
                    raw = rewrite_root_absolute(raw, prefix, ctype)
                self.send_response(resp.status)
                for key, val in resp.headers.items():
                    if key.lower() in _HOP_BY_HOP:
                        continue
                    if key.lower() == "location":
                        val = rewrite_location(val, prefix, host, port)
                    self.send_header(key, val)
                if self.command != "HEAD":
                    self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)
        except urllib.error.HTTPError as exc:
            raw = exc.read() if self.command != "HEAD" else b""
            ctype = (exc.headers.get("Content-Type") if exc.headers else "") or ""
            if self.command != "HEAD":
                raw = rewrite_root_absolute(raw, prefix, ctype)
            self.send_response(exc.code)
            if exc.headers:
                for key, val in exc.headers.items():
                    if key.lower() in _HOP_BY_HOP:
                        continue
                    self.send_header(key, val)
            if self.command != "HEAD":
                self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)
        except urllib.error.URLError as exc:
            msg = f"{prefix} upstream unreachable at {host}:{port} ({exc.reason})"
            if "/api/" in upstream_path:
                self._json(502, {"ok": False, "error": msg, "upstream": f"{host}:{port}"})
                return
            html = (
                "<!doctype html><meta charset=utf-8><title>Lens offline</title>"
                f"<p>{msg}. Direct LAN debug: http://{host}:{port}/</p>"
            ).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(html)

    def _maybe_serve_brief(self) -> bool:
        res = brief_route(urlparse(self.path).path)
        if res is None:
            return False
        code, ctype, body = res
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)
        return True

    def do_GET(self) -> None:  # noqa: N802
        if self._maybe_proxy_lens():
            return
        if self._maybe_serve_brief():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/api/treasury":
            p = ROOT / "financial-command" / "treasury_latest.json"
            if not p.is_file():
                # Fallback to treasury/snapshots copy
                p = ROOT / "treasury" / "snapshots" / "treasury_latest.json"
            if not p.is_file():
                self._json(
                    404,
                    {
                        "ok": False,
                        "error": "no treasury_latest.json — POST /api/refresh",
                    },
                )
                return
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as e:
                self._json(500, {"ok": False, "error": str(e)})
                return
            if not isinstance(data, dict):
                self._json(500, {"ok": False, "error": "treasury_latest.json is not an object"})
                return
            data = dict(data)
            data.setdefault("ok", True)
            try:
                data["braiins"] = _braiins_live()
            except Exception as be:
                data["braiins"] = {
                    "ok": False,
                    "status": "error",
                    "error": f"braiins attach failed: {be}",
                }
            self._json(200, data)
            return
        if path == "/api/braiins":
            try:
                self._json(200, _braiins_live())
            except Exception as e:
                self._json(500, {"ok": False, "status": "error", "error": str(e)})
            return
        if path == "/api/btc-network":
            try:
                self._json(200, _btc_network_live())
            except Exception as e:
                self._json(500, {"ok": False, "status": "error", "error": str(e)})
            return
        if path in ("/api/health", "/api/fcc-identity"):
            # Orchestrator / launchers use this to refuse wrong monorepo FCC instances
            self._json(
                200,
                {
                    "ok": True,
                    "service": "financial-command",
                    "canonical": True,
                    "workspace_root": str(ROOT),
                    "config_path": str(ROOT / "treasury" / "config.json"),
                    "branch_expected": "master",
                    "features": [
                        "braiins",
                        "btc_network",
                        "x_money",
                        "coach",
                        "watchlist",
                        "capital_flows",
                        "cash_streams",
                        "runway",
                        "interest_spectrum",
                        "bias_spectrum",
                        "fund_waterfall",
                        "position_dossier",
                        "planned_actual",
                        "coinbase_sends",
                        "feed_health",
                        "never_clobber",
                        "runway_cockpit",
                    ],
                },
            )
            return
        if path == "/api/config":
            self._json(200, {"ok": True, "config": load_config()})
            return
        if path == "/api/feed-health":
            try:
                from treasury.fcc_guardrails import (
                    compute_ring_fenced_liquidity,
                    load_blocked_write_log,
                )

                p = ROOT / "financial-command" / "treasury_latest.json"
                if not p.is_file():
                    p = ROOT / "treasury" / "snapshots" / "treasury_latest.json"
                doc = {}
                if p.is_file():
                    try:
                        loaded = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            doc = loaded
                    except (OSError, json.JSONDecodeError):
                        doc = {}
                ev = doc.get("evaluation") if isinstance(doc.get("evaluation"), dict) else {}
                snap = doc.get("snapshot") if isinstance(doc.get("snapshot"), dict) else {}
                dq = ev.get("data_quality") if isinstance(ev.get("data_quality"), dict) else {}
                # Recompute feed health from the snapshot on every read so the
                # ages are current and writers that omit feed_health (e.g. a
                # treasury run from an older checkout) cannot blank the panel.
                # Falls back to the stored block if recomputation fails.
                if snap:
                    try:
                        from treasury.policy import assess_data_quality

                        ltv_in = (ev.get("inputs") or {}).get("ltv") if isinstance(ev.get("inputs"), dict) else None
                        fresh_dq = assess_data_quality(
                            snap,
                            ltv=float(ltv_in) if isinstance(ltv_in, (int, float)) else None,
                        )
                        if isinstance(fresh_dq, dict) and fresh_dq.get("feed_health"):
                            merged = dict(dq)
                            for k in (
                                "status",
                                "completeness_score",
                                "fresh_sources_count",
                                "stale_sources_count",
                                "total_sources_count",
                                "feed_health",
                                "stale",
                                "warnings",
                                "source_details",
                                "stale_details",
                                "x_money_freshness",
                            ):
                                if k in fresh_dq:
                                    merged[k] = fresh_dq[k]
                            merged["recomputed_at_read"] = True
                            dq = merged
                    except Exception as dq_err:  # noqa: BLE001 — never break feed-health
                        dq = dict(dq, recompute_error=str(dq_err)[:200])
                blocked = load_blocked_write_log()[-50:]
                self._json(
                    200,
                    {
                        "ok": True,
                        "status": dq.get("status", "unknown"),
                        "completeness_score": dq.get("completeness_score"),
                        "fresh_sources_count": dq.get("fresh_sources_count"),
                        "stale_sources_count": dq.get("stale_sources_count"),
                        "total_sources_count": dq.get("total_sources_count", 6),
                        "feed_health": dq.get("feed_health") or [],
                        "stale": dq.get("stale") or [],
                        "warnings": dq.get("warnings") or [],
                        "blocked_writes_count": len(blocked),
                        "blocked_writes": blocked,
                        "ring_fenced_liquidity": ev.get("ring_fenced_liquidity")
                        or compute_ring_fenced_liquidity(snap),
                        "source_details": dq.get("source_details") or [],
                        "stale_details": dq.get("stale_details") or [],
                        "x_money_freshness": dq.get("x_money_freshness"),
                        "recomputed_at_read": bool(dq.get("recomputed_at_read")),
                    },
                )
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/watchlist":
            try:
                self._json(200, build_watchlist_dashboard())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/watchlist/deep-dive":
            qs = parse_qs(parsed.query or "")
            sym = (qs.get("symbol") or [""])[0]
            try:
                payload = get_deep_dive_markdown(sym)
                code = 200 if payload.get("ok") else 404
                self._json(code, payload)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/capital-flows":
            try:
                self._json(200, _capital_flows_payload())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/cash-streams":
            try:
                qs = parse_qs(parsed.query or "")
                days_raw = (qs.get("days") or ["90"])[0]
                # Freshness is the live YNAB txn pull inside load_cash_streams.
                # Do not pass balance-snapshot mtimes (#668 false-positive banner).
                payload = load_cash_streams(days=days_raw)
                self._json(200, payload)
            except Exception as e:
                self._json(
                    500,
                    {
                        "ok": False,
                        "error": str(e),
                        "nodes": [],
                        "links": [],
                        "totals": {"inflow": 0.0, "outflow": 0.0, "retained": 0.0},
                    },
                )
            return
        if path == "/api/cash-streams-rolling":
            try:
                payload = load_rolling_cash_series()
                self._json(200, payload)
            except Exception as e:
                self._json(
                    500,
                    {
                        "ok": False,
                        "error": str(e),
                        "points": [],
                    },
                )
            return
        if path == "/api/auto-fleet":
            try:
                payload = load_auto_fleet_payload(AUTO_FLEET_SNAPSHOT)
            except Exception as e:  # noqa: BLE001 - never leak paths/tokens
                sys.stderr.write(f"[fcc] auto-fleet error: {e.__class__.__name__}\n")
                payload = {"ok": False, "available": False, "reason": "snapshot_error"}
                self._json(500, payload)
                return
            self._json(200, payload)
            return
        if path == "/api/runway":
            try:
                qs = parse_qs(parsed.query or "")
                days_raw = (qs.get("days") or ["90"])[0]
                if "threshold" in qs:
                    threshold_raw = (qs.get("threshold") or [None])[0]
                    if threshold_raw is not None and str(threshold_raw).strip() == "":
                        threshold_raw = None
                else:
                    threshold_raw = None
                cockpit_raw = (qs.get("cockpit_days") or ["14"])[0]
                try:
                    cockpit_days = 7 if int(cockpit_raw) <= 7 else 14
                except (TypeError, ValueError):
                    cockpit_days = 14
                payload = load_runway(
                    days=days_raw,
                    threshold=threshold_raw,
                    stale=_ynab_cash_stale(6.0),
                    cockpit_days=cockpit_days,
                )
                self._json(200, payload)
            except Exception as e:
                self._json(
                    500,
                    {
                        "ok": False,
                        "error": str(e),
                        "daily": [],
                        "bill_events": [],
                        "assumptions": {},
                        "starting_buffer": 0.0,
                    },
                )
            return
        if path == "/api/interest-spectrum":
            try:
                self._json(200, build_interest_spectrum())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/position":
            qs = parse_qs(parsed.query or "")
            sym = (qs.get("symbol") or [""])[0]
            try:
                payload = get_position_dossier(sym)
                code = 200 if payload.get("ok") else 400
                self._json(code, payload)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/bias-spectrum":
            try:
                self._json(200, build_bias_spectrum())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/fund-waterfall":
            try:
                self._json(200, build_fund_waterfall())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/planned-actual":
            try:
                self._json(200, load_planned_actual())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e), "display_only": True})
            return
        if path == "/api/coinbase_sends":
            try:
                # Snapshot / fixture book only. Never reads the CDP key.
                book = merge_standing_into_book(
                    {
                        "source": "coinbase_v2_usdc",
                        "transactions": load_send_book(),
                    }
                )
                book["ok"] = True
                book["display_only"] = True
                self._json(200, book)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e), "display_only": True})
            return
        if path == "/api/coach":
            try:
                qs = parse_qs(parsed.query or "")
                force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                # Auto-refresh YNAB cash feeds when stale (soft UI poll never hits YNAB)
                refreshed = _maybe_refresh_ynab_for_coach(force=force)
                # Public expense sheet. Runs in --offline consumer mode (#1053).
                expenses_refreshed = _maybe_refresh_expenses_for_coach(force=force)
                tre_fcc = ROOT / "financial-command" / "treasury_latest.json"
                if refreshed:
                    try:
                        run_treasury_main(["--offline"])
                    except Exception as te:
                        sys.stderr.write(f"[fcc] coach treasury recompute: {te}\n")
                snaps = load_coach_snapshots(ROOT / "treasury" / "snapshots")
                if not snaps.get("expenses"):
                    self._json(
                        200,
                        {
                            "ok": False,
                            "error": "expenses_latest.json missing — run expenses_sync or FCC Refresh",
                            "obligations": [],
                            "summary": {},
                            "data_requests": [
                                {
                                    "field": "expenses_snapshot",
                                    "why": "No expense sheet snapshot.",
                                    "how": "python3 treasury/expenses_sync.py",
                                }
                            ],
                        },
                    )
                    return
                if tre_fcc.is_file():
                    try:
                        snaps["treasury"] = json.loads(
                            tre_fcc.read_text(encoding="utf-8")
                        )
                    except (OSError, json.JSONDecodeError):
                        pass
                plan = build_coach_plan(snaps)
                if not isinstance(plan, dict):
                    plan = {"ok": False, "error": "coach builder returned non-object"}
                plan.setdefault("ok", True)
                if refreshed:
                    plan["ynab_refreshed"] = True
                if expenses_refreshed:
                    plan["expenses_refreshed"] = True
                # never invent cash: residuals must be non-negative
                for v in (plan.get("residuals") or {}).values():
                    if isinstance(v, (int, float)) and v < -0.01:
                        plan["ok"] = False
                        plan["error"] = "invalid negative residual cash"
                        break
                self._json(200 if plan.get("ok") is not False else 500, plan)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e), "obligations": []})
            return
        if path in ("/api/ask/status", "/api/advisor/status"):
            try:
                self._json(200, advisor_auth_status())
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if self._maybe_serve_pwa_manifest():
            return
        if self._maybe_serve_pwa_js():
            return
        self._remap_static_path()
        return super().do_GET()

    def do_HEAD(self) -> None:  # noqa: N802
        # Android / Chromium A2HS probes manifest, SW, and icons with HEAD.
        # GET remaps origin aliases onto financial-command/; HEAD used to skip
        # that and 404 (or serve the workspace stub at /). FitDash HEAD matches GET
        # because its document root actually has those files.
        if self._maybe_proxy_lens():
            return
        if self._maybe_serve_brief():
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            if self._maybe_serve_pwa_manifest():
                return
            if self._maybe_serve_pwa_js():
                return
            self._remap_static_path()
        return super().do_HEAD()

    def _maybe_serve_pwa_manifest(self) -> bool:
        path = urlparse(self.path).path
        if path not in _PWA_MANIFEST_PATHS:
            return False
        install = is_pwa_install_origin(
            host=self.headers.get("Host") or "",
            forwarded_proto=self.headers.get("X-Forwarded-Proto") or "",
        )
        try:
            payload = build_pwa_manifest(install_origin=install)
            body = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            self.send_error(500, str(exc))
            return True
        self.send_response(200)
        self.send_header("Content-Type", "application/manifest+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return True

    def _maybe_serve_pwa_js(self) -> bool:
        path = urlparse(self.path).path
        if path not in ("/pwa.js", "/financial-command/pwa.js"):
            return False
        body = pwa_js_body()
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return True

    def _remap_static_path(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/financial-command", "/financial-command/"):
            self.path = "/financial-command/index.html"
        elif path in ("/financial-command/watchlist", "/financial-command/watchlist/"):
            self.path = "/financial-command/watchlist.html"
        elif path in (
            "/financial-command/capital-flows",
            "/financial-command/capital-flows/",
        ):
            self.path = "/financial-command/capital-flows.html"
        elif path in (
            "/financial-command/cash-streams",
            "/financial-command/cash-streams/",
        ):
            self.path = "/financial-command/cash-streams.html"
        elif path in (
            "/financial-command/runway",
            "/financial-command/runway/",
        ):
            self.path = "/financial-command/runway.html"
        elif path in (
            "/financial-command/interest-spectrum",
            "/financial-command/interest-spectrum/",
        ):
            self.path = "/financial-command/interest-spectrum.html"
        elif path in (
            "/financial-command/bias-spectrum",
            "/financial-command/bias-spectrum/",
        ):
            self.path = "/financial-command/bias-spectrum.html"
        elif path in (
            "/financial-command/position",
            "/financial-command/position/",
        ):
            self.path = "/financial-command/position.html"
        elif path in ("/favicon.ico", "/financial-command/favicon.ico"):
            # iOS Safari fetches /favicon.ico at the origin root, not the page dir.
            self.path = "/financial-command/favicon.ico"
        elif path in ("/favicon.svg", "/financial-command/favicon.svg"):
            self.path = "/financial-command/favicon.svg"
        elif path in ("/favicon-32.png", "/financial-command/favicon-32.png"):
            self.path = "/financial-command/favicon-32.png"
        elif path in (
            "/apple-touch-icon.png",
            "/apple-touch-icon-precomposed.png",
            "/apple-touch-icon-120x120.png",
            "/apple-touch-icon-120x120-precomposed.png",
            "/apple-touch-icon-180x180.png",
            "/apple-touch-icon-180x180-precomposed.png",
        ):
            self.path = "/financial-command/apple-touch-icon.png"
        elif path in (
            "/manifest.webmanifest",
            "/financial-command/manifest.webmanifest",
        ):
            # Chromium probes /manifest.webmanifest at the origin root.
            self.path = "/financial-command/manifest.webmanifest"
        elif path in ("/sw.js", "/financial-command/sw.js"):
            self.path = "/financial-command/sw.js"
        elif path in ("/icon-192.png", "/financial-command/icon-192.png"):
            self.path = "/financial-command/icon-192.png"
        elif path in ("/icon-512.png", "/financial-command/icon-512.png"):
            self.path = "/financial-command/icon-512.png"
        else:
            pos = re.fullmatch(
                r"/(?:financial-command/)?position/([A-Za-z][A-Za-z0-9.\-]{0,11})/?",
                path,
            )
            if pos:
                self.path = "/financial-command/position.html"
                return
            remapped = _root_fcc_file_remap(path)
            if remapped:
                self.path = remapped

    def _load_treasury_payload(self) -> dict:
        p = ROOT / "financial-command" / "treasury_latest.json"
        if not p.is_file():
            p = ROOT / "treasury" / "snapshots" / "treasury_latest.json"
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        data = dict(data)
        try:
            data["braiins"] = _braiins_live()
        except Exception as be:
            data["braiins"] = {
                "ok": False,
                "status": "error",
                "error": f"braiins attach failed: {be}",
            }
        return data

    def do_POST(self) -> None:  # noqa: N802
        if self._maybe_proxy_lens():
            return
        path = urlparse(self.path).path
        if path in ("/api/ask", "/api/advisor"):
            body = self._read_json()
            question = (body.get("question") or body.get("q") or "").strip()
            try:
                treasury = self._load_treasury_payload()
                if not treasury:
                    self._json(
                        404,
                        {
                            "ok": False,
                            "error": "no treasury snapshot — run Refresh first",
                        },
                    )
                    return
                coach = None
                try:
                    snaps = load_coach_snapshots(ROOT / "treasury" / "snapshots")
                    coach = build_coach_plan(treasury, snapshots=snaps)
                except Exception:
                    coach = None
                result = ask_financial_advisor(question, treasury, coach=coach)
                self._json(200, result)
            except AdvisorError as e:
                code = e.status if e.status and 400 <= e.status < 600 else 500
                if e.status == 0:
                    code = 502
                self._json(
                    code,
                    {
                        "ok": False,
                        "error": str(e),
                        "body": (e.body or "")[:400],
                    },
                )
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
            return
        if path == "/api/config":
            body = self._read_json()
            try:
                # Mirror security deposit into policy when saved from UI
                man = body.get("coinbase_manual") or {}
                if man.get("one_card_security_deposit_usdc") is not None:
                    body.setdefault("policy", {})
                    body["policy"]["one_card_security_deposit_usdc"] = man[
                        "one_card_security_deposit_usdc"
                    ]
                save_config(body)
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
                return
            # Re-evaluate offline (use latest snapshots + new manual)
            try:
                run_treasury_main(["--offline"])
            except SystemExit as e:
                if e.code not in (0, None):
                    self._json(500, {"ok": False, "error": f"treasury exit {e.code}"})
                    return
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e)})
                return
            self._json(200, {"ok": True, "config": load_config()})
            return

        if path == "/api/refresh":
            body = self._read_json()
            # Pi phone FCC: no YNAB/CB creds — live Refresh would wipe Mac-pushed files.
            # UI still posts offline:false; consumer mode forces snapshot re-read only.
            # force_live=true opts into producer path when credentials exist.
            offline = bool(body.get("offline"))
            if _is_snapshot_consumer() and not body.get("force_live"):
                offline = True
            # Interactive UI Refresh defaults to Pi-only RH (fast). Local Grok+MCP
            # can take 2–4 min and made the button look dead while YNAB/CB already
            # finished. Opt in: body.rh_mcp=true or env FCC_REFRESH_RH_MCP=1.
            rh_mcp = bool(body.get("rh_mcp")) or os.environ.get(
                "FCC_REFRESH_RH_MCP", ""
            ).strip() in ("1", "true", "yes")
            # Prefer live YNAB + Braiins unless offline.
            # Coinbase CLI is Mac-only; skip live CB on Pi instead of failing
            # the whole producer path.
            args = ["--offline"] if offline else []
            skip_cb = (not offline) and (not _coinbase_cli_available())
            if skip_cb:
                args.append("--skip-coinbase")
            report: dict = {
                "mode": "offline_consumer" if offline else "live_producer",
                "ynab": "skipped" if offline else "pending",
                "expenses": "skipped" if offline else "pending",
                "coinbase_treasury": "skipped" if skip_cb else "pending",
                "braiins": "skipped" if offline else "pending",
                "btc_network": "pending",
                "robinhood": "skipped" if offline else "pending",
            }
            code: int | None = 0
            try:
                if not offline:
                    try:
                        from treasury.ynab_sync import main as ynab_main

                        ynab_main([])
                        report["ynab"] = "ok"
                    except SystemExit as se:
                        report["ynab"] = "ok" if se.code in (0, None) else f"exit {se.code}"
                    except Exception as ye:
                        report["ynab"] = f"error: {ye}"
                        sys.stderr.write(f"[fcc] ynab_sync warning: {ye}\n")
                    try:
                        from treasury.expenses_sync import main as exp_main

                        exp_main([])
                        report["expenses"] = "ok"
                    except SystemExit as se:
                        report["expenses"] = (
                            "ok" if se.code in (0, None) else f"exit {se.code}"
                        )
                    except Exception as ee:
                        report["expenses"] = f"error: {ee}"
                        sys.stderr.write(f"[fcc] expenses_sync warning: {ee}\n")
                    try:
                        from treasury.braiins_sync import main as braiins_main

                        # braiins_sync sleeps ~5s between API calls
                        bc = braiins_main([])
                        report["braiins"] = "ok" if bc in (0, None) else f"exit {bc}"
                    except SystemExit as se:
                        report["braiins"] = (
                            "ok" if se.code in (0, None) else f"exit {se.code}"
                        )
                    except Exception as be:
                        report["braiins"] = f"error: {be}"
                        sys.stderr.write(f"[fcc] braiins_sync warning: {be}\n")
                # Public mempool.space — Pi can fetch this even in consumer mode.
                try:
                    from treasury.btc_network_sync import main as btc_net_main

                    nc = btc_net_main([])
                    report["btc_network"] = "ok" if nc in (0, None) else f"exit {nc}"
                except SystemExit as se:
                    report["btc_network"] = (
                        "ok" if se.code in (0, None) else f"exit {se.code}"
                    )
                except Exception as ne:
                    report["btc_network"] = f"error: {ne}"
                    sys.stderr.write(f"[fcc] btc_network_sync warning: {ne}\n")
                # Coinbase + assemble treasury BEFORE RH — RH MCP can take 1–2+ min
                # and used to block CB/Sheet ages from updating if Refresh was aborted.
                code = run_treasury_main(args)
                if not skip_cb:
                    report["coinbase_treasury"] = (
                        "ok" if code in (0, None) else f"exit {code}"
                    )
                elif code in (0, None):
                    report["coinbase_treasury"] = "skipped"
                # Surface Coinbase ages.
                try:
                    p_cb = ROOT / "treasury" / "snapshots" / "coinbase_latest.json"
                    cb_snap = (
                        json.loads(p_cb.read_text(encoding="utf-8"))
                        if p_cb.is_file()
                        else {}
                    )
                    p_t = ROOT / "financial-command" / "treasury_latest.json"
                    t_data = (
                        json.loads(p_t.read_text(encoding="utf-8"))
                        if p_t.is_file()
                        else {}
                    )
                    if isinstance(t_data, dict):
                        snap = t_data.get("snapshot") or {}
                        cb_block = snap.get("coinbase") or {}
                    else:
                        cb_block = {}
                    if cb_block.get("live_error"):
                        report["coinbase_live_error"] = cb_block["live_error"]
                    if cb_block.get("as_of"):
                        report["coinbase_as_of"] = cb_block["as_of"]
                    if cb_block.get("source"):
                        report["coinbase_source"] = cb_block["source"]
                    elif cb_snap.get("as_of"):
                        report["coinbase_as_of"] = cb_snap.get("as_of")
                        report["coinbase_source"] = cb_snap.get("source")
                except Exception:
                    pass
                if not offline:
                    # RH: producer (Pi) writes locally; Mac Refresh pulls Pi.
                    # Local Grok+MCP is opt-in (rh_mcp / FCC_REFRESH_RH_MCP).
                    # systemd rh-refresh.timer owns the 3h producer path.
                    try:
                        from treasury.rh_snapshot_sync import sync_rh_snapshot

                        rh = sync_rh_snapshot(
                            prefer_pi=True,
                            allow_local_mcp=rh_mcp,
                            reevaluate=False,
                            notify=False,
                        )
                        if rh.get("ok"):
                            report["robinhood"] = f"ok:{rh.get('source')}"
                            report["robinhood_as_of"] = rh.get("as_of")
                            # Re-merge RH into dashboard JSON without live CB again
                            try:
                                run_treasury_main(["--offline"])
                            except SystemExit:
                                pass
                        else:
                            report["robinhood"] = (
                                f"error:{rh.get('error') or 'failed'}"
                            )
                            report["robinhood_detail"] = {
                                "pi": (rh.get("pi") or {}).get("error"),
                                "local_mcp": (rh.get("local_mcp") or {}).get("error"),
                                "rh_mcp_enabled": rh_mcp,
                                "role": rh.get("role"),
                                "producer_host": rh.get("producer_host"),
                                "error_class": rh.get("error_class"),
                            }
                            sys.stderr.write(
                                f"[fcc] rh_snapshot_sync failed: {report['robinhood']}\n"
                            )
                    except Exception as rexc:
                        report["robinhood"] = f"error: {rexc}"
                        sys.stderr.write(f"[fcc] rh_snapshot_sync warning: {rexc}\n")
                    # Push non-RH venue snapshots to Pi (RH is Pi SoT — not in push set)
                    try:
                        from treasury.rh_snapshot_sync import push_snapshots_to_pi

                        report["push_pi"] = push_snapshots_to_pi()
                    except Exception as pe:
                        report["push_pi"] = {"ok": False, "error": str(pe)}
                        sys.stderr.write(f"[fcc] push_pi warning: {pe}\n")
                else:
                    report["note"] = (
                        "offline_consumer: re-read snapshots only "
                        "(RH produced on prism/Pi; other Mac-only feeds may be pushed)"
                    )
            except SystemExit as e:
                code = e.code if e.code is not None else 0
                if not skip_cb:
                    report["coinbase_treasury"] = (
                        "ok" if code in (0, None) else f"exit {code}"
                    )
            except Exception as e:
                self._json(500, {"ok": False, "error": str(e), "refreshed": report})
                return
            if code not in (0, None):
                self._json(
                    500,
                    {
                        "ok": False,
                        "error": f"treasury exit {code}",
                        "refreshed": report,
                    },
                )
                return
            p = ROOT / "financial-command" / "treasury_latest.json"
            data = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            if isinstance(data, dict):
                try:
                    data["braiins"] = _braiins_live()
                except Exception as be:
                    data["braiins"] = {
                        "ok": False,
                        "status": "error",
                        "error": f"braiins attach failed: {be}",
                    }
            self._json(200, {"ok": True, "treasury": data, "refreshed": report})
            return

        self._json(404, {"ok": False, "error": "unknown endpoint"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Financial Command Center server")
    parser.add_argument(
        "--host",
        default=None,
        help=(
            "Bind address. Default 127.0.0.1, or FCC_BIND_HOST when set. "
            "FCC_BIND_HOST=0.0.0.0 listens on all interfaces (previous behavior). "
            "An explicit --host wins over the env var."
        ),
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--local",
        action="store_true",
        help="Accepted for systemd parity with other dashboards; bind is --host",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Initial boot refresh offline only (does not force all POSTs offline)",
    )
    parser.add_argument(
        "--consumer",
        action="store_true",
        help="Snapshot consumer (Pi/phone): Refresh re-reads files only, never live YNAB/CB",
    )
    args = parser.parse_args(argv)
    prism_public.guard_prism_public_base()

    global _SERVER_STARTED_OFFLINE, _SERVER_CONSUMER
    _SERVER_STARTED_OFFLINE = bool(args.offline)
    _SERVER_CONSUMER = bool(args.consumer)

    print(f"[fcc] workspace_root={ROOT}", file=sys.stderr)
    print(f"[fcc] config={ROOT / 'treasury' / 'config.json'}", file=sys.stderr)
    consumer = _is_snapshot_consumer()
    print(
        f"[fcc] mode={'offline_consumer' if consumer else 'live_producer'}"
        f" (boot_offline={_SERVER_STARTED_OFFLINE}, flag_consumer={_SERVER_CONSUMER})",
        file=sys.stderr,
    )

    # Initial YNAB + treasury refresh
    try:
        if not args.offline:
            try:
                from treasury.ynab_sync import main as ynab_main

                ynab_main([])
            except SystemExit:
                pass
            except Exception as ye:
                print(f"ynab_sync warning: {ye}", file=sys.stderr)
            try:
                from treasury.expenses_sync import main as exp_main

                exp_main([])
            except SystemExit:
                pass
            except Exception as ee:
                print(f"expenses_sync warning: {ee}", file=sys.stderr)
        run_treasury_main(["--offline"] if args.offline else [])
    except SystemExit:
        pass
    except Exception as e:
        print(f"initial treasury refresh warning: {e}", file=sys.stderr)

    bind_host = resolve_bind_host(args.host)
    url = f"http://127.0.0.1:{args.port}/financial-command/index.html"
    wl = f"http://127.0.0.1:{args.port}/financial-command/watchlist.html"
    print(f"Financial Command Center → {url}")
    print(f"Watchlist research        → {wl}")
    print(
        f"Capital Flows             → http://127.0.0.1:{args.port}/financial-command/capital-flows.html"
    )
    print(
        f"Cash Streams              → http://127.0.0.1:{args.port}/financial-command/cash-streams.html"
    )
    print(
        f"Runway                    → http://127.0.0.1:{args.port}/financial-command/runway.html"
    )
    print(
        f"Bias Spectrum             → http://127.0.0.1:{args.port}/financial-command/bias-spectrum.html"
    )
    print(
        f"Position dossier          → http://127.0.0.1:{args.port}/financial-command/position.html"
    )
    print(f"[fcc] bind {bind_host}:{args.port}", file=sys.stderr)
    httpd = ThreadingHTTPServer((bind_host, args.port), FCCHandler)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

