"""FCC P1/P2 guardrails: never-clobber, 4-pocket X Money & ring-fencing adapters, exclusions.

Strictly additive and non-destructive:
- Never modifies or deletes legacy snapshot fields (x_money, one_card, expenses,
  plaid_x_money, coinbase).
- Atomic temp-file + os.replace writes.
- Single git revert restores prior Pi behavior with zero data/schema breakage.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

TREASURY_DIR = Path(__file__).resolve().parent
SNAPSHOTS_DIR = TREASURY_DIR / "snapshots"
BLOCKED_WRITES_PATH = SNAPSHOTS_DIR / "blocked_writes.json"
MAX_BLOCKED_LOG_ENTRIES = 100

# Canonical 4 X Money sub-accounts (never blended into a single blob).
# Note: Assets 3326 was renamed from Collateral on 2026-12-15; legacy slot
# "collateral" is preserved as an alias for full backward compatibility.
X_MONEY_POCKETS_SPEC: Tuple[Dict[str, Any], ...] = (
    {
        "slot": "main",
        "canonical_slot": "main",
        "legacy_slot": "main",
        "label": "X Money Main",
        "display_label": "X Money Main (2201)",
        "last4": "2201",
        "ring_fenced": False,
        "role": "personal_operating",
        "funding_source": True,
        "note": "Primary personal operating pocket.",
    },
    {
        "slot": "collateral",
        "canonical_slot": "assets",
        "legacy_slot": "collateral",
        "label": "X Money Collateral",
        "display_label": "X Money Assets (3326)",
        "last4": "3326",
        "ring_fenced": False,
        "role": "stopgap_cushion",
        "funding_source": True,
        "renamed_from": "Collateral",
        "renamed_on": "2026-12-15",
        "monday_pulls_usd": 315.0,
        "corex_monthly_usd": 426.66,
        "note": (
            "Renamed from Collateral (2026-12-15). Main stopgap cushion ONLY "
            "after covering its own Monday $315 pulls + CoreX (~$426.66)."
        ),
    },
    {
        "slot": "utilities",
        "canonical_slot": "utilities",
        "legacy_slot": "utilities",
        "label": "X Money Utilities",
        "display_label": "X Money Utilities (4867)",
        "last4": "4867",
        "ring_fenced": False,
        "role": "utilities_reserve",
        "funding_source": True,
        "note": "Dedicated utilities reserve (FGUA, LCEC, etc.).",
    },
    {
        "slot": "auto_fleet",
        "canonical_slot": "auto_fleet",
        "legacy_slot": "auto_fleet",
        "label": "X Money Auto Fleet",
        "display_label": "X Money Auto Fleet (0895)",
        "last4": "0895",
        "ring_fenced": True,
        "role": "auto_fleet_ring_fenced",
        "funding_source": False,
        "note": (
            "Ring-fenced Auto Fleet operating account. Never pooled into "
            "personal cash/runway; only Sunday Panamerica portal owner payouts "
            "move Fleet -> Assets."
        ),
    },
)

POCKET_BY_SLOT: Dict[str, Dict[str, Any]] = {}
for _spec in X_MONEY_POCKETS_SPEC:
    POCKET_BY_SLOT[_spec["slot"]] = _spec
    POCKET_BY_SLOT[_spec["canonical_slot"]] = _spec

NAVY_FEDERAL_LAST4 = "8680"
ONE_CARD_COLLATERAL_USDC = 500.0
THAIS_EARMARK_USDC = 900.0
THAIS_EARMARK_DAY = 10
ASSETS_MONDAY_PULLS_USD = 315.0
ASSETS_COREX_USD = 426.66

# Numeric marks that a partial/offline writer must never clobber with None.
PROTECTED_NUMERIC_KEYS: Tuple[str, ...] = (
    "liquid_usdc",
    "liquid_btc",
    "btc_usd_price",
    "cash",
    "available",
    "current",
    "card_balance",
    "balance_owed",
    "equity_value",
    "buying_power",
)

PER_SOURCE_KEYS: Tuple[str, ...] = (
    "coinbase",
    "robinhood",
    "one_card",
    "rh_checking",
    "x_money",
    "expenses",
    "plaid_x_money",
)

# Mandatory FCC P1/P2 display & exclusion rules (Nakatoshi Dec 20 review).
EXCLUSION_RULES_DOC: Tuple[Dict[str, str], ...] = (
    {
        "id": "auto_fleet_ring_fence",
        "rule": "Auto Fleet (0895) is strictly ring-fenced — never pooled into personal cash or runway (only Sunday Panamerica portal owner payouts move Fleet -> Assets).",
    },
    {
        "id": "navy_federal_excluded",
        "rule": "Navy Federal (8680) is never included as a funding source.",
    },
    {
        "id": "assets_stopgap_after_obligations",
        "rule": "Assets (3326, renamed from Collateral 12/15) is Main's stopgap cushion only after covering its own Monday $315 pulls + CoreX (~$426.66).",
    },
    {
        "id": "coinbase_free_vs_locked",
        "rule": "Coinbase free liquid_usdc excludes $500 One Card collateral and BTC Morpho borrow collateral; free USDC is earmarked for Thais's $900 on the 10th.",
    },
    {
        "id": "wells_fargo_tesla_excluded",
        "rule": "Wells Fargo / 2020 Tesla loan is kept off FCC (Mike pays it).",
    },
    {
        "id": "affirm_january_excluded",
        "rule": "Affirm and January are never surfaced on FCC.",
    },
    {
        "id": "car_loan_label_only",
        "rule": "Car loans are labeled as 'loan payments' only (no past-due amounts, days past due, fees, cure totals, or installment schedules).",
    },
    {
        "id": "santander_no_auto_debit",
        "rule": "Santander is never modeled as an auto-debit (manual weekly Monday payment from Assets 3326).",
    },
    {
        "id": "nicole_no_double_count",
        "rule": "Nicole ($70/day USDC) is funded from the daily $100 Coinbase buy, never double-counted against Main 2201.",
    },
    {
        "id": "no_other_bucket_cash_streams",
        "rule": "Cash Streams keeps Refunds, Rewards, Cash deposits, Interest, and Unidentified credits separate (no pooled 'Other' bucket).",
    },
)

_EXCLUDED_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("wells_fargo_tesla", re.compile(r"\bwells\s*fargo\b|\b2020\s*tesla\b|\btesla\s*(auto\s*)?loan\b", re.I)),
    ("affirm", re.compile(r"\baffirm\b", re.I)),
    ("january", re.compile(r"\bjanuary\b(?=.*\b(?:pay|loan|collect|debt|install|credit|service|bill)\b)|^january(?:\s+technologies|\s+inc)?$", re.I)),
)

_SANTANDER_RE = re.compile(r"\bsantander\b", re.I)
_NICOLE_RE = re.compile(r"\bnicole\b", re.I)
_CAR_LOAN_RE = re.compile(r"\b(gm\s*financial|santander|capital\s*one\s*auto|auto\s*loan|car\s*loan)\b", re.I)
_LOAN_STRIP_RE = re.compile(
    r"\b(?:past\s*due|days\s*past\s*due|dpd|late\s*fee|fees?|cure\s*total|cure\s*amount|"
    r"installment\s*schedule|delinquen\w*|overdue|arrear\w*)\b[^,;()]*",
    re.I,
)


def _now_iso(now: Optional[datetime] = None) -> str:
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    return clock.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(raw: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp into UTC datetime, or None."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _round2(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        cents = (Decimal(str(val)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
        return float(cents / Decimal("100"))
    except Exception:
        return None


def atomic_write_json(path: Path, data: Any) -> Path:
    """Atomically write JSON via same-directory temp file + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, default=str)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def load_blocked_write_log(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Read the bounded blocked-write log (empty list if missing/unreadable)."""
    target = path or BLOCKED_WRITES_PATH
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
        return [r for r in raw["entries"] if isinstance(r, dict)]
    return []


def append_blocked_write(
    *,
    writer: str,
    target: str,
    source_key: str,
    reason: str,
    existing_as_of: Optional[str] = None,
    incoming_as_of: Optional[str] = None,
    log_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Append one blocked-write audit record (ring-buffered at MAX_BLOCKED_LOG_ENTRIES)."""
    entry = {
        "ts": _now_iso(now),
        "writer": str(writer or "unknown"),
        "target": str(target),
        "source_key": str(source_key),
        "reason": str(reason)[:240],
        "existing_as_of": existing_as_of,
        "incoming_as_of": incoming_as_of,
    }
    lp = log_path or BLOCKED_WRITES_PATH
    entries = load_blocked_write_log(lp)
    entries.append(entry)
    entries = entries[-MAX_BLOCKED_LOG_ENTRIES:]
    try:
        atomic_write_json(lp, {"schema_version": 1, "entries": entries})
    except OSError:
        pass
    return entry


def _has_real_payload(doc: Any) -> bool:
    if not isinstance(doc, dict) or not doc:
        return False
    src = doc.get("source")
    if src in (None, "empty"):
        return False
    if doc.get("ok") is False and doc.get("stale") is True:
        accts = doc.get("accounts")
        if isinstance(accts, list) and all(
            a.get("current") is None and a.get("available") is None
            for a in accts
            if isinstance(a, dict)
        ):
            return False
    return True


def _is_degraded_incoming(doc: Any) -> bool:
    if not isinstance(doc, dict) or not doc:
        return True
    src = doc.get("source")
    if src in (None, "empty"):
        return True
    if doc.get("live_error") and not doc.get("as_of"):
        return True
    if doc.get("ok") is False and doc.get("stale") is True:
        accts = doc.get("accounts")
        if isinstance(accts, list) and all(
            a.get("current") is None and a.get("available") is None
            for a in accts
            if isinstance(a, dict)
        ):
            return True
    return False


def check_monotonic_source(
    existing: Optional[Dict[str, Any]],
    incoming: Optional[Dict[str, Any]],
    *,
    source_key: str = "snapshot",
) -> Tuple[bool, Optional[str]]:
    """Return (allowed, block_reason) for replacing existing with incoming.

    Enforces per-source monotonic never-clobber:
    1. Empty/error-only incoming never overwrites a real existing snapshot.
    2. Older incoming as_of never overwrites a newer existing as_of.
    3. Incoming with None for a protected live numeric mark never overwrites
       a non-null numeric mark on an existing snapshot unless incoming is
       strictly newer AND healthy (no live_error/offline degradation).
    """
    if not _has_real_payload(existing):
        return True, None
    assert isinstance(existing, dict)

    if _is_degraded_incoming(incoming):
        return False, f"blocked degraded/empty overwrite of live {source_key}"
    assert isinstance(incoming, dict)

    ex_ts = parse_iso_utc(existing.get("as_of"))
    in_ts = parse_iso_utc(incoming.get("as_of"))
    if ex_ts is not None and in_ts is None:
        return False, f"blocked timestamp-less overwrite of {source_key} (existing as_of={existing.get('as_of')})"
    if ex_ts is not None and in_ts is not None and in_ts < ex_ts:
        return (
            False,
            f"blocked stale overwrite of {source_key}: incoming {incoming.get('as_of')} < existing {existing.get('as_of')}",
        )

    has_live_error = bool(incoming.get("live_error"))
    is_same_or_older = ex_ts is not None and in_ts is not None and in_ts <= ex_ts
    for key in PROTECTED_NUMERIC_KEYS:
        ex_val = existing.get(key)
        if ex_val is not None and key in incoming and incoming.get(key) is None:
            if has_live_error or is_same_or_older:
                return (
                    False,
                    f"blocked null-clobber on {source_key}.{key} (existing={ex_val})",
                )
    if has_live_error and not existing.get("live_error") and is_same_or_older:
        return False, f"blocked errored overwrite of healthy {source_key}"

    return True, None


def safe_write_snapshot(
    path: Path,
    incoming: Dict[str, Any],
    *,
    writer: str = "unknown",
    source_key: Optional[str] = None,
    log_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Tuple[bool, Optional[str]]:
    """Write a per-source snapshot JSON atomically with monotonic never-clobber."""
    key = source_key or path.stem
    existing: Optional[Dict[str, Any]] = None
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = None

    allowed, reason = check_monotonic_source(existing, incoming, source_key=key)
    if not allowed:
        append_blocked_write(
            writer=writer,
            target=str(path.name),
            source_key=key,
            reason=reason or "monotonic guard blocked write",
            existing_as_of=(existing or {}).get("as_of"),
            incoming_as_of=(incoming or {}).get("as_of") if isinstance(incoming, dict) else None,
            log_path=log_path or (path.parent / "blocked_writes.json" if path.parent != SNAPSHOTS_DIR else BLOCKED_WRITES_PATH),
            now=now,
        )
        return False, reason

    atomic_write_json(path, incoming)
    return True, None


def guard_snapshot_merge(
    existing_doc: Optional[Dict[str, Any]],
    incoming_snap: Dict[str, Any],
    *,
    writer: str = "run_treasury",
    target: str = "treasury_latest.json",
    log_path: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Merge incoming composite snapshot with existing on-disk snapshot per source.

    Preserves any fresher/healthier per-source block from existing_doc["snapshot"]
    instead of letting --offline or partial writers clobber it.
    Returns (merged_snapshot, blocked_entries).
    """
    merged = dict(incoming_snap)
    blocked: List[Dict[str, Any]] = []
    if not isinstance(existing_doc, dict):
        return merged, blocked
    ex_snap = existing_doc.get("snapshot") if isinstance(existing_doc.get("snapshot"), dict) else existing_doc
    if not isinstance(ex_snap, dict):
        return merged, blocked

    for key in PER_SOURCE_KEYS:
        ex_block = ex_snap.get(key)
        in_block = merged.get(key)
        allowed, reason = check_monotonic_source(ex_block, in_block, source_key=key)
        if not allowed and isinstance(ex_block, dict):
            merged[key] = dict(ex_block)
            entry = append_blocked_write(
                writer=writer,
                target=target,
                source_key=key,
                reason=reason or f"preserved fresher {key}",
                existing_as_of=ex_block.get("as_of"),
                incoming_as_of=in_block.get("as_of") if isinstance(in_block, dict) else None,
                log_path=log_path,
                now=now,
            )
            blocked.append(entry)
    return merged, blocked


def _pocket_from_plaid_account(acct: Dict[str, Any], spec: Dict[str, Any]) -> Dict[str, Any]:
    balances = acct.get("balances") if isinstance(acct.get("balances"), dict) else {}
    current = _round2(acct.get("current") if "current" in acct else balances.get("current"))
    available = _round2(acct.get("available") if "available" in acct else balances.get("available"))
    pending_raw = acct.get("pending_debits")
    if pending_raw is not None:
        pending_debits = _round2(pending_raw)
    elif current is not None and available is not None:
        diff = round(current - available, 2)
        pending_debits = diff if diff > 0 else 0.0
    else:
        pending_debits = None
    return {
        "slot": spec["slot"],
        "canonical_slot": spec["canonical_slot"],
        "label": spec["label"],
        "display_label": spec["display_label"],
        "last4": spec["last4"],
        "account_id": str(acct.get("account_id") or ""),
        "available": available,
        "pending_debits": pending_debits,
        "current": current,
        "ring_fenced": bool(spec["ring_fenced"]),
        "role": spec["role"],
        "funding_source": bool(spec["funding_source"]),
        "note": spec["note"],
    }


def adapt_x_money_pockets(snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Non-destructive adapter returning all 4 X Money sub-accounts separately.

    Reads plaid_x_money (v1 current-only or v2 available+pending+current) first,
    then falls back cleanly to legacy YNAB x_money spaces without ever blending
    available + pending or pooling Auto Fleet into personal cash.
    """
    snap = snapshot if isinstance(snapshot, dict) else {}
    plaid = snap.get("plaid_x_money") if isinstance(snap.get("plaid_x_money"), dict) else None
    ynab_xm = snap.get("x_money") if isinstance(snap.get("x_money"), dict) else {}

    by_slot: Dict[str, Dict[str, Any]] = {}
    source = "empty"
    as_of = None
    stale = True
    stale_reason = "no X Money snapshot"

    if plaid and isinstance(plaid.get("accounts"), list):
        source = str(plaid.get("source") or "plaid")
        as_of = plaid.get("as_of")
        stale = bool(plaid.get("stale") or plaid.get("ok") is False)
        stale_reason = str(plaid.get("stale_reason") or "")
        for acct in plaid["accounts"]:
            if not isinstance(acct, dict):
                continue
            slot_key = str(acct.get("canonical_slot") or acct.get("slot") or "").strip().lower()
            spec = POCKET_BY_SLOT.get(slot_key)
            if spec is None:
                continue
            by_slot[spec["canonical_slot"]] = _pocket_from_plaid_account(acct, spec)
    elif ynab_xm and ynab_xm.get("source") not in (None, "empty"):
        source = str(ynab_xm.get("source") or "ynab")
        as_of = ynab_xm.get("as_of")
        stale = bool(ynab_xm.get("live_error"))
        stale_reason = str(ynab_xm.get("live_error") or "")
        main_cash = _round2(ynab_xm.get("main_cash") if ynab_xm.get("main_cash") is not None else ynab_xm.get("cash"))
        by_slot["main"] = _pocket_from_plaid_account(
            {"available": main_cash, "current": main_cash, "pending_debits": 0.0},
            POCKET_BY_SLOT["main"],
        )
        for sp in ynab_xm.get("spaces") or []:
            if not isinstance(sp, dict):
                continue
            nm = str(sp.get("account_name") or sp.get("name") or "").lower()
            val = _round2(sp.get("cash") if sp.get("cash") is not None else sp.get("balance"))
            if "fleet" in nm or "0895" in nm:
                target_slot = "auto_fleet"
            elif "asset" in nm or "collateral" in nm or "3326" in nm:
                target_slot = "assets"
            elif "util" in nm or "4867" in nm:
                target_slot = "utilities"
            else:
                continue
            by_slot[target_slot] = _pocket_from_plaid_account(
                {"available": val, "current": val, "pending_debits": 0.0},
                POCKET_BY_SLOT[target_slot],
            )

    pockets: List[Dict[str, Any]] = []
    for spec in X_MONEY_POCKETS_SPEC:
        pocket = by_slot.get(spec["canonical_slot"])
        if pocket is None:
            pocket = _pocket_from_plaid_account({}, spec)
        pockets.append(pocket)

    return {
        "schema_version": 2,
        "source": source,
        "as_of": as_of,
        "stale": stale,
        "stale_reason": stale_reason,
        "blended": False,
        "pockets": pockets,
        "by_slot": {p["canonical_slot"]: p for p in pockets},
    }


def adapt_coinbase_balances(snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Preserve Coinbase free liquid_usdc separate from locked collateral."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    cb = snap.get("coinbase") if isinstance(snap.get("coinbase"), dict) else {}
    man = snap.get("coinbase_manual") if isinstance(snap.get("coinbase_manual"), dict) else {}
    pol = snap.get("policy_overrides") if isinstance(snap.get("policy_overrides"), dict) else {}

    free_usdc = _round2(cb.get("liquid_usdc")) or 0.0
    one_card_locked = _round2(
        man.get("one_card_security_deposit_usdc")
        if man.get("one_card_security_deposit_usdc") is not None
        else pol.get("one_card_security_deposit_usdc", ONE_CARD_COLLATERAL_USDC)
    )
    if one_card_locked is None:
        one_card_locked = ONE_CARD_COLLATERAL_USDC
    morpho_btc_collateral_usd = _round2(man.get("collateral_btc_usd"))

    return {
        "liquid_usdc": free_usdc,
        "one_card_collateral_usdc_excluded": one_card_locked,
        "morpho_btc_collateral_usd_excluded": morpho_btc_collateral_usd,
        "earmark_thais_usdc": THAIS_EARMARK_USDC,
        "earmark_thais_day": THAIS_EARMARK_DAY,
        "earmark_note": (
            f"Free USDC (${free_usdc:,.2f}) excludes ${one_card_locked:,.0f} One Card collateral "
            f"and BTC Morpho collateral; earmarked for Thais's ${THAIS_EARMARK_USDC:,.0f} on the {THAIS_EARMARK_DAY}th."
        ),
        "free_after_thais_earmark": round(max(0.0, free_usdc - THAIS_EARMARK_USDC), 2),
        "as_of": cb.get("as_of"),
        "source": cb.get("source"),
    }


def compute_ring_fenced_liquidity(snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute strict ring-fenced liquidity across X Money, Coinbase, and exclusions."""
    xm = adapt_x_money_pockets(snapshot)
    cb = adapt_coinbase_balances(snapshot)
    by_slot = xm["by_slot"]

    def _effective_avail(pocket: Dict[str, Any]) -> Optional[float]:
        if pocket.get("available") is not None:
            return float(pocket["available"])
        if pocket.get("current") is not None:
            return float(pocket["current"])
        return None

    main_p = by_slot["main"]
    assets_p = by_slot["assets"]
    util_p = by_slot["utilities"]
    fleet_p = by_slot["auto_fleet"]

    main_avail = _effective_avail(main_p)
    assets_avail = _effective_avail(assets_p)

    assets_own_obligations = round(ASSETS_MONDAY_PULLS_USD + ASSETS_COREX_USD, 2)
    assets_stopgap_cushion = (
        round(max(0.0, assets_avail - assets_own_obligations), 2)
        if assets_avail is not None
        else None
    )

    return {
        "schema_version": 2,
        "x_money": xm,
        "personal_operating_main_2201": {
            "available": main_p["available"],
            "pending_debits": main_p["pending_debits"],
            "current": main_p["current"],
            "effective_available": main_avail,
        },
        "assets_3326_stopgap": {
            "available": assets_p["available"],
            "pending_debits": assets_p["pending_debits"],
            "current": assets_p["current"],
            "monday_pulls_usd": ASSETS_MONDAY_PULLS_USD,
            "corex_usd": ASSETS_COREX_USD,
            "own_obligations_total_usd": assets_own_obligations,
            "stopgap_cushion_for_main": assets_stopgap_cushion,
        },
        "utilities_4867": {
            "available": util_p["available"],
            "pending_debits": util_p["pending_debits"],
            "current": util_p["current"],
        },
        "auto_fleet_0895_ring_fenced": {
            "available": fleet_p["available"],
            "pending_debits": fleet_p["pending_debits"],
            "current": fleet_p["current"],
            "ring_fenced": True,
            "included_in_personal_cash": False,
            "payout_rule": "Only Sunday Panamerica portal owner payouts move Fleet -> Assets.",
        },
        "navy_federal_8680": {
            "last4": NAVY_FEDERAL_LAST4,
            "funding_source": False,
            "excluded_from_runway": True,
            "note": "Navy Federal 8680 is never a funding source.",
        },
        "coinbase_usdc": cb,
        "rules": list(EXCLUSION_RULES_DOC),
    }


def adapt_snapshot_v2(snapshot: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Non-destructive additive schema adapter for legacy + v2 snapshots.

    Leaves all legacy top-level keys (x_money, one_card, expenses, plaid_x_money,
    coinbase) intact while attaching x_money_pockets and ring_fenced_liquidity.
    """
    out = dict(snapshot or {})
    out["x_money_pockets"] = adapt_x_money_pockets(out)
    out["coinbase_free_vs_locked"] = adapt_coinbase_balances(out)
    out["ring_fenced_liquidity"] = compute_ring_fenced_liquidity(out)
    return out


def is_excluded_payee(text: Any) -> Tuple[bool, Optional[str]]:
    """Return (excluded, rule_id) for mandatory FCC exclusions."""
    s = str(text or "").strip()
    if not s:
        return False, None
    for rule_id, pat in _EXCLUDED_PATTERNS:
        if pat.search(s):
            return True, rule_id
    return False, None


def is_santander(text: Any) -> bool:
    return bool(_SANTANDER_RE.search(str(text or "")))


def is_nicole(text: Any) -> bool:
    return bool(_NICOLE_RE.search(str(text or "")))


def sanitize_loan_label(label: Any) -> str:
    """Ensure car loans render as 'loan payments' only (no past-due/fee/cure details)."""
    raw = str(label or "").strip()
    if not raw:
        return ""
    if not _CAR_LOAN_RE.search(raw):
        return raw
    cleaned = _LOAN_STRIP_RE.sub("", raw)
    cleaned = re.sub(r"[\s\-—:]+$", "", cleaned).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    if not re.search(r"\bloan\s*payment\b", cleaned, re.I):
        m = _CAR_LOAN_RE.search(cleaned)
        lender = m.group(1).strip() if m else cleaned
        return f"{lender} loan payment"
    return cleaned

