#!/usr/bin/env python3
"""Rent-vs-own hashrate comparison for the FCC Bitcoin tab (signal only).

Compares the cost of renting hashrate on Braiins Hashpower with the cost of
owning it. It is information only: there are no buy hooks and nothing here
places a bid or an order.

Formulas (USD per PH/s per day)
-------------------------------
    rent = best_ask_BTC_per_EH_day × BTC_USD ÷ 1000
    own  = ($/TH × 1000 ÷ payback_horizon_days) + (J/TH × 24 × power_rate_usd_kWh)
    verdict = RENT if rent < own else OWN

    1 EH = 1000 PH, so BTC/EH/day ÷ 1000 is BTC/PH/day.
    1000 TH = 1 PH, so $/TH × 1000 is $/PH, spread over the payback horizon.
    J/TH is W per TH/s, so J/TH × 24 h ÷ 1000 × rate is $/TH/day, and × 1000
    TH per PH leaves J/TH × 24 × rate in $/PH/day.

Inputs (all in treasury/miner_buy_signal.json, with sources and dates)
----------------------------------------------------------------------
    power_rate_usd_kWh            8.5¢/kWh all-in, effective 2026-07-01 (CoreX invoices via Naka)
    payback_horizon_days          540 (existing FCC miner signal horizon)
    rent_vs_own.reference_machine Bitdeer A3 Pro, $10,900, 660 TH, 8,250 W (CoreX 6/12 list)
    fleet                         2 × Antminer S21, 195 TH and 3,420 W each (CoreX invoices via Naka)

Worked example (Bitdeer A3 Pro at 8.5¢/kWh, 540 days)
-----------------------------------------------------
    $/TH = 10900 / 660 = 16.5152      → × 1000 ÷ 540 = $30.58 /PH/day
    J/TH = 8250 / 660  = 12.5         → × 24 × 0.085 = $25.50 /PH/day
    own  = $56.08 /PH/day

Data sources (public, no auth)
------------------------------
    Braiins Hashpower best ask  GET https://hashpower.braiins.com/v2/spot/stats
                                (best_ask_price_sat, sat per EH per day);
                                falls back to the lowest ask in /v2/spot/orderbook.
    BTC-USD                     mempool.space /api/v1/prices, the same source the
                                FCC hashprice already uses (btc_network_sync.PRICES_URL).

Failure handling: a failed fetch, a missing field, or a value that is not a
finite positive number gives "unavailable". Nothing is ever NaN or inf, and
the payload always serializes with allow_nan=False.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.miner_buy_signal import PAYBACK_HORIZON_DAYS, load_signal_config  # noqa: E402

BRAIINS_STATS_URL = "https://hashpower.braiins.com/v2/spot/stats"
BRAIINS_ORDERBOOK_URL = "https://hashpower.braiins.com/v2/spot/orderbook"
SATS_PER_BTC = 1e8
PH_PER_EH = 1000.0
TH_PER_PH = 1000.0
HOURS_PER_DAY = 24.0

VERDICT_RENT = "RENT"
VERDICT_OWN = "OWN"
SIGNAL_LABEL = "signal only"
UNAVAILABLE = "unavailable"

CACHE_TTL_S = 60.0
FETCH_TIMEOUT_S = 6.0


def _num(v: Any) -> Optional[float]:
    """Finite float or None. Rejects NaN, inf, bools, blanks and junk."""
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _pos(v: Any) -> Optional[float]:
    n = _num(v)
    return n if n is not None and n > 0 else None


def rent_usd_per_ph_day(best_ask_btc_per_eh_day: Any, btc_usd: Any) -> Optional[float]:
    """rent ($/PH/day) = best ask (BTC/EH/day) × BTC-USD ÷ 1000."""
    ask = _pos(best_ask_btc_per_eh_day)
    px = _pos(btc_usd)
    if ask is None or px is None:
        return None
    out = ask * px / PH_PER_EH
    return out if math.isfinite(out) else None


def own_usd_per_ph_day(
    price_usd: Any,
    th: Any,
    watts: Any,
    power_rate_usd_kwh: Any,
    horizon_days: Any = PAYBACK_HORIZON_DAYS,
) -> Optional[Dict[str, float]]:
    """own ($/PH/day) = ($/TH × 1000 ÷ horizon) + (J/TH × 24 × rate). None on any bad input."""
    price = _pos(price_usd)
    t = _pos(th)
    w = _pos(watts)
    rate = _num(power_rate_usd_kwh)
    days = _pos(horizon_days)
    if price is None or t is None or w is None or rate is None or rate < 0 or days is None:
        return None
    usd_per_th = price / t
    j_per_th = w / t
    capex = usd_per_th * TH_PER_PH / days
    power = j_per_th * HOURS_PER_DAY * rate
    total = capex + power
    if not all(math.isfinite(x) for x in (capex, power, total)):
        return None
    return {
        "usd_per_th": usd_per_th,
        "j_per_th": j_per_th,
        "capex_usd_per_ph_day": capex,
        "power_usd_per_ph_day": power,
        "total_usd_per_ph_day": total,
    }


def verdict(rent: Any, own: Any) -> Optional[str]:
    """RENT if rent < own, else OWN. None when either side is unavailable."""
    r = _num(rent)
    o = _num(own)
    if r is None or o is None:
        return None
    return VERDICT_RENT if r < o else VERDICT_OWN


def fleet_power_usd_per_ph_day(fleet: Any, power_rate_usd_kwh: Any) -> Optional[Dict[str, float]]:
    """Context only: what the current fleet costs to run per PH/day at the power rate."""
    if not isinstance(fleet, dict):
        return None
    count = _pos(fleet.get("count"))
    th_each = _pos(fleet.get("TH_each"))
    w_each = _pos(fleet.get("W_each"))
    rate = _num(power_rate_usd_kwh)
    if count is None or th_each is None or w_each is None or rate is None or rate < 0:
        return None
    j_per_th = w_each / th_each
    return {
        "count": count,
        "total_th": count * th_each,
        "total_w": count * w_each,
        "j_per_th": j_per_th,
        "power_usd_per_ph_day": j_per_th * HOURS_PER_DAY * rate,
    }


def best_ask_btc_per_eh_day(stats: Any, orderbook: Any = None) -> Optional[float]:
    """Best ask in BTC/EH/day from /v2/spot/stats, else the lowest ask in the order book.

    Braiins prices are integer sats per EH per day (strings in the JSON).
    """
    sats = _pos(stats.get("best_ask_price_sat")) if isinstance(stats, dict) else None
    if sats is None and isinstance(orderbook, dict) and isinstance(orderbook.get("asks"), list):
        prices = [
            p
            for p in (_pos(a.get("price_sat")) for a in orderbook["asks"] if isinstance(a, dict))
            if p is not None
        ]
        sats = min(prices) if prices else None
    return sats / SATS_PER_BTC if sats is not None else None


def _default_get_json(url: str, timeout: float) -> Tuple[Any, Optional[str]]:
    # Reuse the FCC BTC network fetcher (same User-Agent, same error strings).
    from treasury.btc_network_sync import _get_json

    return _get_json(url, timeout=timeout)


def fetch_inputs(
    *,
    get_json: Optional[Callable[[str, float], Tuple[Any, Optional[str]]]] = None,
    timeout: float = FETCH_TIMEOUT_S,
) -> Dict[str, Any]:
    """Fetch the two live inputs. Never raises. Returns values (or None) and error strings."""
    from treasury.btc_network_sync import PRICES_URL

    getter = get_json or _default_get_json
    errors = []
    ask = None
    btc_usd = None
    try:
        stats, err = getter(BRAIINS_STATS_URL, timeout)
        if err:
            errors.append(f"braiins stats: {err}")
        ask = best_ask_btc_per_eh_day(stats)
        if ask is None:
            book, err2 = getter(BRAIINS_ORDERBOOK_URL, timeout)
            if err2:
                errors.append(f"braiins orderbook: {err2}")
            ask = best_ask_btc_per_eh_day(None, book)
        if ask is None and not errors:
            errors.append("braiins best ask missing")
    except Exception as e:  # noqa: BLE001 — signal must never break the tab
        errors.append(f"braiins: {e}")
    try:
        prices, err = getter(PRICES_URL, timeout)
        if err:
            errors.append(f"btc price: {err}")
        btc_usd = _pos(prices.get("USD")) if isinstance(prices, dict) else None
        if btc_usd is None and not err:
            errors.append("btc price missing")
    except Exception as e:  # noqa: BLE001
        errors.append(f"btc price: {e}")
    return {"best_ask_btc_per_eh_day": ask, "btc_usd": btc_usd, "errors": errors}


def build_rent_vs_own(
    *,
    best_ask_btc_per_eh_day: Any,
    btc_usd: Any,
    config: Optional[Dict[str, Any]] = None,
    errors: Optional[list] = None,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble the tab payload. Own is always computable offline; rent needs both live inputs."""
    cfg = config if config is not None else load_signal_config()
    rate = cfg.get("power_rate_usd_kWh")
    ref = ((cfg.get("rent_vs_own") or {}).get("reference_machine")) or {}
    own = own_usd_per_ph_day(
        ref.get("price_usd"),
        ref.get("TH"),
        ref.get("W"),
        rate,
        cfg.get("payback_horizon_days") or PAYBACK_HORIZON_DAYS,
    )
    rent = rent_usd_per_ph_day(best_ask_btc_per_eh_day, btc_usd)
    own_total = own["total_usd_per_ph_day"] if own else None
    v = verdict(rent, own_total)
    ok = v is not None
    problems = [str(e) for e in (errors or [])]
    if rent is None and not problems:
        problems.append("rent inputs unavailable")
    if own is None:
        problems.append("own inputs missing from config")
    return {
        "ok": ok,
        "status": "ok" if ok else UNAVAILABLE,
        "label": SIGNAL_LABEL,
        "signal_only": True,
        "verdict": v,
        "rent_usd_per_ph_day": rent,
        "own_usd_per_ph_day": own_total,
        "own_capex_usd_per_ph_day": own["capex_usd_per_ph_day"] if own else None,
        "own_power_usd_per_ph_day": own["power_usd_per_ph_day"] if own else None,
        "best_ask_btc_per_eh_day": _pos(best_ask_btc_per_eh_day),
        "btc_usd": _pos(btc_usd),
        "power_rate_usd_kWh": _num(rate),
        "payback_horizon_days": _num(cfg.get("payback_horizon_days") or PAYBACK_HORIZON_DAYS),
        "reference_machine": {
            "name": ref.get("name"),
            "price_usd": _num(ref.get("price_usd")),
            "TH": _num(ref.get("TH")),
            "W": _num(ref.get("W")),
            "usd_per_th": own["usd_per_th"] if own else None,
            "j_per_th": own["j_per_th"] if own else None,
        },
        "fleet": fleet_power_usd_per_ph_day(cfg.get("fleet"), rate),
        "sources": {
            "rent": "Braiins Hashpower best ask (hashpower.braiins.com/v2/spot/stats) × BTC-USD (mempool.space)",
            "own": "CoreX 6/12 list price for the reference machine, CoreX invoice power rate",
        },
        "error": None if ok else "; ".join(problems),
        "as_of": as_of or datetime.now(timezone.utc).isoformat(),
    }


_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"at": 0.0, "payload": None}


def rent_vs_own_live(
    *,
    config: Optional[Dict[str, Any]] = None,
    get_json: Optional[Callable[[str, float], Tuple[Any, Optional[str]]]] = None,
    use_cache: bool = True,
    now: Optional[Callable[[], float]] = None,
    ttl_s: float = CACHE_TTL_S,
) -> Dict[str, Any]:
    """Live payload for /api/btc-network. Cached ttl_s seconds (Braiins market data limit is 30/min)."""
    clock = now or time.monotonic
    if use_cache:
        with _cache_lock:
            if _cache["payload"] is not None and clock() - _cache["at"] < ttl_s:
                return _cache["payload"]
    try:
        got = fetch_inputs(get_json=get_json)
        payload = build_rent_vs_own(
            best_ask_btc_per_eh_day=got["best_ask_btc_per_eh_day"],
            btc_usd=got["btc_usd"],
            config=config,
            errors=got["errors"],
        )
    except Exception as e:  # noqa: BLE001 — never break the tab
        payload = {
            "ok": False,
            "status": UNAVAILABLE,
            "label": SIGNAL_LABEL,
            "signal_only": True,
            "verdict": None,
            "rent_usd_per_ph_day": None,
            "own_usd_per_ph_day": None,
            "error": f"rent-vs-own failed: {e}",
        }
    if use_cache:
        with _cache_lock:
            _cache["at"] = clock()
            _cache["payload"] = payload
    return payload


def clear_cache() -> None:
    with _cache_lock:
        _cache["at"] = 0.0
        _cache["payload"] = None


def main() -> int:
    import json

    payload = rent_vs_own_live(use_cache=False)
    print(json.dumps(payload, indent=2, allow_nan=False))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
