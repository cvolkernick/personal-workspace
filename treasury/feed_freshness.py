"""One shared, honest freshness truth for FCC feeds (runway cockpit + feed health).

Why this exists: the runway cockpit reads X Money *pockets* through
``adapt_x_money_pockets`` (Plaid ``plaid_x_money`` first, YNAB ``x_money``
fallback), while ``/api/feed-health`` historically graded the YNAB ``x_money``
row by age only. On the Pi that produced ``x_money: fresh (0.5h)`` on
feed-health while the cockpit said ``stale: x_money`` because the Plaid pocket
block was a failed/offline read. Both surfaces now call
:func:`x_money_pocket_freshness`.

Everything here is additive and read-only: no snapshot is written.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

DEFAULT_STALE_HOURS = 6.0


def parse_as_of(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def age_hours(value: Any, now: Optional[datetime] = None) -> Optional[float]:
    dt = parse_as_of(value)
    if dt is None:
        return None
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    return round((clock - dt).total_seconds() / 3600.0, 2)


def fmt_age(hours: Optional[float]) -> str:
    if hours is None:
        return "unknown age"
    if hours < 1:
        return f"{int(round(hours * 60))}m"
    if hours < 48:
        return f"{hours:.1f}h"
    return f"{hours / 24.0:.1f}d"


def _et_label(value: Any) -> str:
    dt = parse_as_of(value)
    if dt is None:
        return "unknown time"
    try:
        from zoneinfo import ZoneInfo

        local = dt.astimezone(ZoneInfo("America/New_York"))
    except Exception:  # pragma: no cover - tzdata missing
        local = dt
    return local.strftime("%-I:%M %p ET on %b %-d")


def _detail(
    *,
    id: str,
    label: str,
    source: Any,
    as_of: Any,
    age_h: Optional[float],
    stale: bool,
    threshold_hours: float,
    reason: str,
    action: str,
    status: Optional[str] = None,
) -> Dict[str, Any]:
    if stale and as_of:
        synced = f"last synced {fmt_age(age_h)} ago at {_et_label(as_of)}"
    elif stale:
        synced = "never synced (no timestamp)"
    elif as_of:
        synced = f"synced {fmt_age(age_h)} ago at {_et_label(as_of)}"
    else:
        synced = "no timestamp"
    summary = f"{label}: {synced}"
    if stale:
        summary += f" — {reason}. {action}."
    return {
        "id": id,
        "label": label,
        "source": source,
        "as_of": as_of,
        "age_hours": age_h,
        "stale": bool(stale),
        "status": status or ("stale" if stale else "fresh"),
        "threshold_hours": threshold_hours,
        "reason": reason if stale else "",
        "action": action if stale else "",
        "last_synced_label": synced,
        "summary": summary,
    }


def x_money_pocket_freshness(
    snapshot: Optional[Dict[str, Any]],
    *,
    now: Optional[datetime] = None,
    stale_after_hours: float = DEFAULT_STALE_HOURS,
) -> Dict[str, Any]:
    """Freshness of the X Money balance the runway cockpit actually displays."""
    from treasury.fcc_guardrails import adapt_x_money_pockets

    snap = snapshot if isinstance(snapshot, dict) else {}
    xm = adapt_x_money_pockets(snap)
    source = xm.get("source")
    as_of = xm.get("as_of")
    age_h = age_hours(as_of, now)
    plaid = snap.get("plaid_x_money") if isinstance(snap.get("plaid_x_money"), dict) else None
    via_plaid = bool(plaid and isinstance(plaid.get("accounts"), list))
    stale = False
    reason = ""
    status = "fresh"
    if source in (None, "empty"):
        stale, status = True, "missing"
        reason = "missing snapshot — no Plaid or YNAB X Money reading"
    elif xm.get("stale"):
        stale, status = True, "stale"
        why = str(xm.get("stale_reason") or "").strip()
        if via_plaid and "offline" in why.lower():
            reason = "Plaid X Money pockets were not fetched on the last offline treasury run"
        elif via_plaid and why:
            reason = "Plaid X Money read failed: " + why
        else:
            reason = why or "X Money marked stale"
    if not stale and age_h is None:
        stale, status = True, "stale"
        reason = "X Money timestamp missing"
    elif not stale and age_h is not None and age_h > stale_after_hours:
        stale, status = True, "stale"
        reason = f"older than {stale_after_hours:g}h threshold ({fmt_age(age_h)} old)"
    if via_plaid or source in (None, "empty"):
        action = "Waiting on Plaid sync (treasury producer run with a live Plaid read)"
    else:
        action = "Waiting on YNAB sync (run treasury/ynab_sync or treasury sync)"
    out = _detail(
        id="x_money",
        label="X Money" + (" (Plaid pockets)" if via_plaid else " (YNAB)" if source == "ynab" else ""),
        source=source,
        as_of=as_of,
        age_h=age_h,
        stale=stale,
        threshold_hours=stale_after_hours,
        reason=reason,
        action=action,
        status=status,
    )
    out["via"] = "plaid" if via_plaid else ("ynab" if source == "ynab" else str(source or "empty"))
    return out


def feed_row_detail(
    row: Dict[str, Any],
    *,
    stale_after_hours: float = DEFAULT_STALE_HOURS,
) -> Dict[str, Any]:
    """Explain one ``feed_health`` row (age / reason / action)."""
    fid = str(row.get("id") or "")
    label = str(row.get("label") or fid)
    status = str(row.get("status") or "")
    stale = bool(row.get("stale")) or status in ("missing", "error", "stale")
    age_h = row.get("age_hours")
    reason = ""
    if status == "missing":
        reason = "missing snapshot"
    elif status == "error":
        reason = "feed error: " + str(row.get("error") or "unknown")
    elif stale and row.get("error"):
        reason = str(row.get("error"))
    elif stale and age_h is not None:
        reason = f"older than {stale_after_hours:g}h threshold ({fmt_age(age_h)} old)"
    elif stale and row.get("as_of") in (None, ""):
        reason = "timestamp missing"
    elif stale:
        reason = "marked stale"
    src = str(row.get("source") or "")
    if fid == "plaid_x_money":
        action = "Waiting on Plaid sync (treasury producer run with a live Plaid read)"
    elif fid in ("one_card", "rh_checking", "x_money") or src == "ynab":
        action = "Waiting on YNAB sync (treasury sync re-pulls YNAB cash feeds)"
    elif fid == "expenses":
        action = "Waiting on expense sheet sync (expenses-refresh)"
    elif fid == "robinhood":
        action = "Waiting on Robinhood producer (rh-refresh)"
    elif fid == "coinbase":
        action = "Waiting on Coinbase sync (Mac producer)"
    else:
        action = "Run treasury sync"
    return _detail(
        id=fid,
        label=label,
        source=row.get("source"),
        as_of=row.get("as_of"),
        age_h=age_h,
        stale=stale,
        threshold_hours=stale_after_hours,
        reason=reason,
        action=action,
        status=status or None,
    )


def cockpit_source_detail(
    *,
    id: str,
    label: str,
    stale: bool,
    as_of: Any,
    threshold_hours: float,
    missing_reason: str = "",
    action: str,
    now: Optional[datetime] = None,
    source: Any = None,
) -> Dict[str, Any]:
    age_h = age_hours(as_of, now)
    reason = ""
    if stale:
        if missing_reason:
            reason = missing_reason
        elif age_h is not None and age_h > threshold_hours:
            reason = f"older than {threshold_hours:g}h threshold ({fmt_age(age_h)} old)"
        elif as_of in (None, ""):
            reason = "missing snapshot"
        else:
            reason = "marked stale"
    return _detail(
        id=id,
        label=label,
        source=source,
        as_of=as_of,
        age_h=age_h,
        stale=stale,
        threshold_hours=threshold_hours,
        reason=reason,
        action=action,
    )


def stale_only(details: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [d for d in details if d.get("stale")]
