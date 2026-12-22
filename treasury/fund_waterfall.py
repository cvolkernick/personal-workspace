"""Dynamic 3-level Agentic Fund allocation waterfall model for FCC.

Reads investment/fund_manager.json and investment/watchlist.json on every
request so sleeve percentages, active tickers, allowlist/blocked flags, and
execution guardrails stay 100% in sync with live policy without hardcoding.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set

ROOT = Path(__file__).resolve().parent.parent
FM_POLICY_PATH = ROOT / "investment" / "fund_manager.json"
WATCHLIST_PATH = ROOT / "investment" / "watchlist.json"

_DEFAULT_MACRO_NAMES = {
    "stocks_growth": "Stocks & Growth",
    "sound_money": "Sound Money & Digital Credit",
}

_DEFAULT_SUB_NAMES = {
    "btc_digital_credit": "BTC & Digital Credit",
    "gldm": "Gold",
}


def _upper_list(items: Any) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in items or []:
        sym = str(raw or "").strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data if isinstance(data, dict) else {}


def _fmt_pct(val: Any) -> float:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return 0.0
    return round(n, 2)


def _sub_display_name(key: str, spec: Dict[str, Any]) -> str:
    explicit = str(spec.get("display_name") or "").strip()
    if explicit:
        return explicit
    if key in _DEFAULT_SUB_NAMES:
        return _DEFAULT_SUB_NAMES[key]
    return key.replace("_", " ").title()


def build_fund_waterfall(
    policy_path: Path = FM_POLICY_PATH,
    watchlist_path: Path = WATCHLIST_PATH,
) -> Dict[str, Any]:
    """Build the dynamic 3-level allocation waterfall payload for FCC."""
    policy = _read_json(policy_path)
    watchlist = _read_json(watchlist_path) if watchlist_path.is_file() else {}

    targets = policy.get("targets") or {}
    deploy = targets.get("deploy") or {}
    guardrails_raw = policy.get("guardrails") or {}
    broker_adapter = (policy.get("execution") or {}).get("broker_adapter") or {}
    theme_buy_hold = policy.get("theme_buy_hold") or {}

    blocked_list = _upper_list(guardrails_raw.get("blocked_symbols"))
    blocked_set = set(blocked_list)
    allowlist = _upper_list(broker_adapter.get("symbol_allowlist"))
    allow_set = set(allowlist)

    # Index active watchlist entries by sub_sleeve (skipping status == "pass").
    wl_by_sub: Dict[str, List[Dict[str, Any]]] = {}
    wl_status_by_sym: Dict[str, str] = {}
    for entry in watchlist.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        sym = str(entry.get("symbol") or "").strip().upper()
        status = str(entry.get("status") or "").strip().lower()
        if not sym or status == "pass":
            continue
        wl_status_by_sym[sym] = status or "ready"
        sub = str(entry.get("sub_sleeve") or "").strip()
        if sub:
            wl_by_sub.setdefault(sub, []).append({"symbol": sym, "status": status or "ready"})

    macro_raw = deploy.get("macro_sleeves") or {}
    sleeves_raw = deploy.get("sleeves") or {}

    level1_macro: List[Dict[str, Any]] = []
    for macro_key, macro_spec in macro_raw.items():
        if not isinstance(macro_spec, dict):
            continue
        macro_name = str(macro_spec.get("display_name") or "").strip()
        if not macro_name:
            if macro_key == "sound_money":
                macro_name = str(
                    targets.get("sound_money_display_name")
                    or _DEFAULT_MACRO_NAMES["sound_money"]
                )
            else:
                macro_name = _DEFAULT_MACRO_NAMES.get(
                    macro_key, macro_key.replace("_", " ").title()
                )

        sub_list: List[Dict[str, Any]] = []
        for sub_key in macro_spec.get("sub_sleeves") or []:
            sub_spec = sleeves_raw.get(sub_key) or {}
            if not isinstance(sub_spec, dict):
                continue
            selection = str(sub_spec.get("selection") or "dynamic_pool").strip()
            active_tickers: List[str] = []
            ticker_details: List[Dict[str, Any]] = []
            excluded_tickers: List[Dict[str, str]] = []
            count_toward = _upper_list(sub_spec.get("count_toward_sleeve"))
            guard_residual_to = _upper_list(sub_spec.get("guard_residual_to"))
            no_new_money_symbols: List[str] = []

            if selection == "fixed_underweight":
                members_raw = sub_spec.get("members") or {}
                member_syms = _upper_list(list(members_raw.keys()))
                member_set = set(member_syms)
                for raw_sym, raw_wt in members_raw.items():
                    sym = str(raw_sym or "").strip().upper()
                    if not sym:
                        continue
                    wt = _fmt_pct(raw_wt)
                    if sym in blocked_set:
                        excluded_tickers.append({"symbol": sym, "reason": "blocked"})
                        continue
                    if allow_set and sym not in allow_set:
                        excluded_tickers.append({"symbol": sym, "reason": "not_allowlisted"})
                        continue
                    active_tickers.append(sym)
                    ticker_details.append(
                        {
                            "symbol": sym,
                            "source": "member",
                            "weight_pct": wt,
                            "allowlisted": True,
                            "blocked": False,
                        }
                    )
                for sym in count_toward:
                    if sym not in member_set and sym not in no_new_money_symbols:
                        no_new_money_symbols.append(sym)
            else:
                seed_syms = _upper_list(sub_spec.get("seed_symbols"))
                seed_set = set(seed_syms)
                wl_entries = wl_by_sub.get(sub_key) or []
                wl_syms = [e["symbol"] for e in wl_entries]
                wl_set = set(wl_syms)

                ordered_pool: List[str] = []
                seen_pool: Set[str] = set()
                for sym in seed_syms + wl_syms:
                    if sym not in seen_pool:
                        seen_pool.add(sym)
                        ordered_pool.append(sym)

                for sym in ordered_pool:
                    in_seed = sym in seed_set
                    in_wl = sym in wl_set
                    source = (
                        "seed+watchlist"
                        if (in_seed and in_wl)
                        else ("seed" if in_seed else "watchlist")
                    )
                    if sym in blocked_set:
                        excluded_tickers.append({"symbol": sym, "reason": "blocked"})
                        continue
                    if allow_set and sym not in allow_set:
                        excluded_tickers.append({"symbol": sym, "reason": "not_allowlisted"})
                        continue
                    active_tickers.append(sym)
                    ticker_details.append(
                        {
                            "symbol": sym,
                            "source": source,
                            "watchlist_status": wl_status_by_sym.get(sym),
                            "allowlisted": True,
                            "blocked": False,
                        }
                    )

            explicit_no_new = _upper_list(sub_spec.get("no_new_money_symbols"))
            for sym in explicit_no_new:
                if sym not in no_new_money_symbols:
                    no_new_money_symbols.append(sym)

            sub_list.append(
                {
                    "key": sub_key,
                    "display_name": _sub_display_name(sub_key, sub_spec),
                    "whole_fund_pct": _fmt_pct(sub_spec.get("whole_fund_pct")),
                    "selection": selection,
                    "active_tickers": active_tickers,
                    "tickers": ticker_details,
                    "excluded_tickers": excluded_tickers,
                    "count_toward_sleeve": count_toward,
                    "no_new_money_symbols": no_new_money_symbols,
                    "guard_residual_to": guard_residual_to,
                    "floor_first": bool(sub_spec.get("floor_first", False)),
                    "floor_whole_fund_pct": (
                        _fmt_pct(sub_spec.get("floor_whole_fund_pct"))
                        if sub_spec.get("floor_whole_fund_pct") is not None
                        else None
                    ),
                }
            )

        level1_macro.append(
            {
                "key": macro_key,
                "display_name": macro_name,
                "whole_fund_pct": _fmt_pct(macro_spec.get("whole_fund_pct")),
                "sub_sleeves": sub_list,
            }
        )

    buy_only = bool(deploy.get("buy_only", True))
    no_sells = bool(deploy.get("no_sells", True))
    no_margin = bool(deploy.get("no_margin", True))
    per_buy_confirm = bool(deploy.get("per_buy_user_confirm", False))
    allow_first_time_wl = bool(deploy.get("allow_first_time_watchlist_auto_buy", True))
    min_leg_usd = _fmt_pct(deploy.get("min_leg_usd", 1))

    return {
        "ok": True,
        "as_of": str(deploy.get("as_of") or policy.get("as_of") or ""),
        "watchlist_as_of": str(watchlist.get("as_of") or ""),
        "mode": str(deploy.get("mode") or "dynamic_waterfall"),
        "fill": str(deploy.get("fill") or ""),
        "basis": str(deploy.get("basis") or ""),
        "rules": {
            "buy_only": buy_only,
            "no_sells": no_sells,
            "no_margin": no_margin,
            "per_buy_user_confirm": per_buy_confirm,
            "allow_first_time_watchlist_auto_buy": allow_first_time_wl,
            "min_leg_usd": min_leg_usd,
            "sub_min_legs": str(deploy.get("sub_min_legs") or ""),
        },
        "guardrails": {
            "blocked_symbols": blocked_list,
            "symbol_allowlist_count": len(allowlist),
            "symbol_allowlist": allowlist,
            "theme_buy_hold": {
                "active": bool(theme_buy_hold.get("active", False)),
                "themes": list(theme_buy_hold.get("themes") or []),
            },
        },
        "level1_macro": level1_macro,
        "level3": {
            "sources": [
                "Current holdings (deduped)",
                "Active watchlist",
                "Seed symbols",
            ],
            "filters": [
                "Blocked symbols",
                "Unallowlisted",
                "Unquoted / pre-IPO",
            ],
            "weight_fallback": [
                "Proposed intents",
                "Candidate scores",
                "Equal-weight",
            ],
            "execution": {
                "auto_buy": not per_buy_confirm,
                "per_buy_user_confirm": per_buy_confirm,
                "allow_first_time_watchlist_auto_buy": allow_first_time_wl,
                "buy_only": buy_only,
                "no_sells": no_sells,
                "min_leg_usd": min_leg_usd,
            },
        },
    }
