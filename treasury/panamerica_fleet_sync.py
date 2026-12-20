#!/usr/bin/env python3
"""Panamerica Auto business financials -> FCC "Auto Fleet" tab snapshot.

Pi producer (panamerica-fleet-refresh.timer, every 30 min). Pulls the
read-only team route /api/portal/team/business-financials for three
views (current month in America/New_York, period=ytd, period=all)
and writes treasury/snapshots/panamerica_fleet_latest.json atomically.

Scope (Chris + Grok, FCC Auto Fleet tab v1):
  * Business-level numbers only. Per-owner balances are never requested and
    any owner-shaped key the route might add is dropped here.
  * Free-text expense/revenue line items are dropped. Only period, today,
    summary, managementFees, managerPay, retainedExtras and
    renterReimbursements survive, and inside each of those only known
    fields (labels, month keys, integer cents).

Auth: PANAMERICA_FLEET_READ_TOKEN or PANAMERICA_FLEET_TOKEN_FILE
(read-scope team token). The token is never logged, printed or written.

A failed pull leaves the existing snapshot untouched and exits 1.

Usage:
  python3 -m treasury.panamerica_fleet_sync
  python3 -m treasury.panamerica_fleet_sync --print   # sanitized JSON to stdout
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - py<3.9
    ZoneInfo = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "treasury" / "snapshots" / "panamerica_fleet_latest.json"

DEFAULT_API_BASE = "https://www.panamericafleet.com"
API_PATH = "/api/portal/team/business-financials"
AGENT_NAME = "fcc-auto-fleet-sync"
USER_AGENT = "fcc-auto-fleet-sync/1"
TIMEOUT_S = 20.0
STALE_AFTER_MINUTES = 90
VIEW_KEYS = ("month", "ytd", "all")

ALLOWED_TOP_KEYS = (
    "period",
    "today",
    "summary",
    "managementFees",
    "managerPay",
    "retainedExtras",
    "renterReimbursements",
)
PERIOD_STR_KEYS = ("kind", "label", "month", "start", "end")
SUMMARY_KEYS = (
    "managementFeeCents",
    "manualRevenueCents",
    "retainedExtrasCents",
    "renterReimbursementsCents",
    "grossRevenueCents",
    "managerPayCents",
    "operatingExpensesCents",
    "totalExpensesCents",
    "netProfitCents",
)
# Per-section month row fields (besides "month"). Anything else is dropped.
SECTION_MONTH_KEYS: Dict[str, tuple] = {
    "managementFees": ("feeCents",),
    "managerPay": ("payCents",),
    "retainedExtras": ("extrasCents",),
    "renterReimbursements": ("turoCents", "wheelbaseCents", "reimbursementCents"),
}

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_LABEL = 80
_MAX_MONTH_ROWS = 600


class FleetSyncError(RuntimeError):
    """Pull/parse failure. Messages never carry the token."""


# ---------------------------------------------------------------------------
# Token + config
# ---------------------------------------------------------------------------


def load_token(env: Optional[Dict[str, str]] = None) -> str:
    """Read-scope token from env or token file (whitespace stripped)."""
    env = os.environ if env is None else env
    tok = (env.get("PANAMERICA_FLEET_READ_TOKEN") or "").strip()
    if tok:
        return tok
    path = (env.get("PANAMERICA_FLEET_TOKEN_FILE") or "").strip()
    if path:
        try:
            tok = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise FleetSyncError(f"token file unreadable ({exc.__class__.__name__})") from None
        if tok:
            return tok
        raise FleetSyncError("token file is empty")
    raise FleetSyncError(
        "no token: set PANAMERICA_FLEET_READ_TOKEN or PANAMERICA_FLEET_TOKEN_FILE"
    )


def api_base(env: Optional[Dict[str, str]] = None) -> str:
    env = os.environ if env is None else env
    base = (env.get("PANAMERICA_API_BASE") or DEFAULT_API_BASE).strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise FleetSyncError("PANAMERICA_API_BASE must be an http(s) origin")
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise FleetSyncError("PANAMERICA_API_BASE must be https (http only for loopback)")
    return f"{parsed.scheme}://{parsed.netloc}"


def current_month_ny(now: Optional[datetime] = None) -> str:
    """YYYY-MM for now in America/New_York."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if ZoneInfo is not None:
        try:
            return now.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m")
        except Exception:  # noqa: BLE001 - missing tzdata
            pass
    return now.strftime("%Y-%m")


def view_queries(month: str) -> Dict[str, Dict[str, str]]:
    return {"month": {"month": month}, "ytd": {"period": "ytd"}, "all": {"period": "all"}}


# ---------------------------------------------------------------------------
# Sanitize (defense in depth - whitelist only)
# ---------------------------------------------------------------------------


def _cents(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return None


def _short_str(v: Any) -> Optional[str]:
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v[:_MAX_LABEL] if v else None


def _sanitize_period(p: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not isinstance(p, dict):
        return out
    for k in PERIOD_STR_KEYS:
        if k not in p:
            continue
        v = p.get(k)
        if v is None:
            out[k] = None
        elif k == "month":
            out[k] = v if isinstance(v, str) and _MONTH_RE.match(v) else None
        elif k in ("start", "end"):
            out[k] = v if isinstance(v, str) and _DATE_RE.match(v) else None
        else:
            out[k] = _short_str(v)
    return out


def _sanitize_summary(s: Any) -> Dict[str, int]:
    out: Dict[str, int] = {}
    if not isinstance(s, dict):
        return out
    for k in SUMMARY_KEYS:
        c = _cents(s.get(k))
        if c is not None:
            out[k] = c
    return out


def _sanitize_section(name: str, sec: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {"months": []}
    if not isinstance(sec, dict):
        return out
    label = _short_str(sec.get("label"))
    if label:
        out["label"] = label
    fields = SECTION_MONTH_KEYS.get(name, ())
    rows = sec.get("months")
    if isinstance(rows, list):
        for row in rows[:_MAX_MONTH_ROWS]:
            if not isinstance(row, dict):
                continue
            m = row.get("month")
            if not (isinstance(m, str) and _MONTH_RE.match(m)):
                continue
            clean: Dict[str, Any] = {"month": m}
            for f in fields:
                c = _cents(row.get(f))
                if c is not None:
                    clean[f] = c
            out["months"].append(clean)
    return out


def sanitize_view(payload: Any) -> Dict[str, Any]:
    """Keep only whitelisted business-level keys; drop owners/line items."""
    if not isinstance(payload, dict):
        raise FleetSyncError("response is not a JSON object")
    if not isinstance(payload.get("summary"), dict):
        raise FleetSyncError("response missing summary")
    out: Dict[str, Any] = {}
    for k in ALLOWED_TOP_KEYS:
        if k == "period":
            out[k] = _sanitize_period(payload.get(k))
        elif k == "today":
            t = payload.get(k)
            out[k] = t if isinstance(t, str) and _DATE_RE.match(t) else None
        elif k == "summary":
            out[k] = _sanitize_summary(payload.get(k))
        else:
            out[k] = _sanitize_section(k, payload.get(k))
    return out


def sanitize_views(views: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not isinstance(views, dict):
        return out
    for key in VIEW_KEYS:
        v = views.get(key)
        if isinstance(v, dict):
            try:
                out[key] = sanitize_view(v)
            except FleetSyncError:
                continue
    return out


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

Opener = Callable[..., Any]


def fetch_view(
    base: str,
    token: str,
    query: Dict[str, str],
    *,
    opener: Optional[Opener] = None,
    timeout: float = TIMEOUT_S,
) -> Dict[str, Any]:
    qs = urllib.parse.urlencode(query)
    url = f"{base}{API_PATH}?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Agent-Name": AGENT_NAME,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read()
    except urllib.error.HTTPError as exc:
        raise FleetSyncError(f"HTTP {exc.code} for {qs}") from None
    except urllib.error.URLError as exc:
        raise FleetSyncError(f"network error for {qs} ({exc.reason.__class__.__name__})") from None
    except OSError as exc:
        raise FleetSyncError(f"network error for {qs} ({exc.__class__.__name__})") from None
    if status != 200:
        raise FleetSyncError(f"HTTP {status} for {qs}")
    try:
        data = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError):
        raise FleetSyncError(f"non-JSON body for {qs}") from None
    return sanitize_view(data)


def build_snapshot(
    *,
    env: Optional[Dict[str, str]] = None,
    now: Optional[datetime] = None,
    opener: Optional[Opener] = None,
) -> Dict[str, Any]:
    token = load_token(env)
    base = api_base(env)
    now = now or datetime.now(timezone.utc)
    month = current_month_ny(now)
    views: Dict[str, Any] = {}
    for key, query in view_queries(month).items():
        views[key] = fetch_view(base, token, query, opener=opener)
    return {
        "as_of": now.astimezone(timezone.utc).isoformat(),
        "current_month": month,
        "source_url": f"{base}{API_PATH}",
        "views": views,
    }


def write_snapshot_atomic(snapshot: Dict[str, Any], path: Path = OUT_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


# ---------------------------------------------------------------------------
# Reader (FCC /api/auto-fleet)
# ---------------------------------------------------------------------------


def _parse_iso(s: Any) -> Optional[datetime]:
    if not isinstance(s, str) or not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def load_auto_fleet_payload(
    path: Path = OUT_PATH,
    *,
    now: Optional[datetime] = None,
    stale_after_minutes: int = STALE_AFTER_MINUTES,
) -> Dict[str, Any]:
    """Shape for GET /api/auto-fleet. Never includes tokens or filesystem paths."""
    path = Path(path)
    if not path.is_file():
        return {"ok": True, "available": False, "reason": "snapshot_missing"}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"ok": True, "available": False, "reason": "snapshot_unreadable"}
    if not isinstance(raw, dict):
        return {"ok": True, "available": False, "reason": "snapshot_unreadable"}
    views = sanitize_views(raw.get("views"))
    if not views:
        return {"ok": True, "available": False, "reason": "snapshot_empty"}
    now = now or datetime.now(timezone.utc)
    as_of_dt = _parse_iso(raw.get("as_of"))
    age_minutes: Optional[float] = None
    if as_of_dt is not None:
        age_minutes = round(max(0.0, (now - as_of_dt).total_seconds() / 60.0), 1)
    stale = age_minutes is None or age_minutes > stale_after_minutes
    cm = raw.get("current_month")
    return {
        "ok": True,
        "available": True,
        "as_of": as_of_dt.isoformat() if as_of_dt else None,
        "age_minutes": age_minutes,
        "stale": stale,
        "stale_after_minutes": stale_after_minutes,
        "current_month": cm if isinstance(cm, str) and _MONTH_RE.match(cm) else None,
        "views": views,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="Panamerica fleet -> FCC snapshot")
    ap.add_argument("--print", action="store_true", help="print sanitized JSON; do not write")
    ap.add_argument("--out", default=str(OUT_PATH), help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        snap = build_snapshot()
    except FleetSyncError as exc:
        print(f"panamerica_fleet_sync: FAILED - {exc}; snapshot left unchanged", file=sys.stderr)
        return 1
    if args.print:
        print(json.dumps(snap, indent=2, sort_keys=True))
        return 0
    write_snapshot_atomic(snap, Path(args.out))
    print(
        f"panamerica_fleet_sync: ok as_of={snap['as_of']} month={snap['current_month']} "
        f"views={','.join(snap['views'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
