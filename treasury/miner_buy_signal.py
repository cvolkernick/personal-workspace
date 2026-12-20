#!/usr/bin/env python3
"""Hashprice (USD/PH/day) and Nakatoshi "good time to buy miners" signal.

The miner signal is informational only — no buy hooks. Grok's deal-watch
routine compares real listings against this same formula, so the inputs,
units, and worked example live here (and in miner_buy_signal.json).

Hashprice (mempool.space, no paid index)
----------------------------------------
    reward_per_block = 3.125 + average fees per block over the last 144 blocks
    daily hashprice  = 144 × reward × BTC_USD ÷ (3-day average hashrate in PH/s)
    HP7              = 7-day simple moving average of daily hashprice
    Units: USD per PH/s per day.

Confirmed machine / power inputs (miner_buy_signal.json)
--------------------------------------------------------
    machine            stock Antminer S21
    machine_TH         200 TH/s          (reference size only)
    J_per_TH           17.5 J/TH         (= 17.5 W per TH/s)
    power_rate_usd_kWh 0.0835 $/kWh      ($426.66/mo ÷ (7 kW × 730 h))
    pool_fee_pct       2.5               (Braiins Pool FPPS)
    payback_horizon    540 days
    next_halving       block 1,050,000   (ETA from mempool)

Breakeven $/TH
--------------
    rev_TH_day   = HP7 / 1000 × (1 − fee)     # USD per TH/s per day
    cost_TH_day  = J_per_TH / 1000 × 24 × rate
    margin_TH    = rev_TH_day − cost_TH_day   # today's (pre-halving) margin
    After the next halving ETA, rev_TH_day is halved.
    breakeven_usd_per_TH = sum over 540 days of (rev − cost)

    Post-halving days whose margin is negative are included as-is, which is
    conservative: they reduce the total. There is no machine-price input.

    200 TH reference = breakeven_usd_per_TH × machine_TH.

Worked example (HP7 = $80 /PH/day, fee 2.5%, 17.5 J/TH, $0.0835/kWh)
--------------------------------------------------------------------
    rev_TH_day  = 80/1000 × 0.975          = 0.078
    cost_TH_day = 17.5/1000 × 24 × 0.0835  = 0.03507
    margin_TH   = 0.04293 $/TH/day

    No halving in the 540-day window:
        breakeven = 540 × 0.04293 = $23.1822 /TH
        200 TH    = $4,636.44

    Halving after day 100:
        days 1–100:   100 × 0.04293 = 4.293
        days 101–540: rev = 0.039, margin = 0.00393
                      440 × 0.00393 = 1.7292
        breakeven = $6.0222 /TH
        200 TH    = $1,204.44

Efficiency cutoff (info only on the tab; used by deal-watch too)
----------------------------------------------------------------
    J/TH_max = HP7 × (1 − fee) ÷ (24 × rate)
    Worked: HP7=$25.67, fee 2.5%, rate $0.0835/kWh
        25.67 × 0.975 ÷ (24 × 0.0835) = 12.489… ≈ 12.5 J/TH
    The ¢ figure in the info line is formatted from power_rate_usd_kWh
    (0.0835 → 8.35¢), never hardcoded.

Tab badge (hardware-independent timing gauge)
---------------------------------------------
    The FCC Bitcoin tab badge uses only the trailing-365-day HP7
    percentile P. It never uses breakeven, payback, or a reference
    machine, and the cutoff line is informational only.

    Switch only after 3 straight days in a new band:
        GOOD TIME TO BUY  P ≤ 20
        NEUTRAL           20 < P < 70
        POOR TIME TO BUY  P ≥ 70

    API change (2026-12-06): the tab previously showed OPPORTUNISTIC /
    WAIT / RICH, and P ≤ 20 depended on margin. raw_level() still
    accepts the old ``margin_positive`` argument but ignores it.
    breakeven_per_th() and the payback helpers are unchanged for
    Grok's deal-watch routine.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(__file__).resolve().parent / "miner_buy_signal.json"

SUBSIDY_CURRENT = 3.125
HALVING_INTERVAL = 210_000
NEXT_HALVING_HEIGHT = 1_050_000
BLOCKS_PER_DAY = 144
HR_AVG_DAYS = 3
HP_SMA_DAYS = 7
PERCENTILE_WINDOW = 365
HYSTERESIS_DAYS = 3
PAYBACK_HORIZON_DAYS = 540
DIFF_NOTE_THRESHOLD_PCT = 3.0
PH_PER_H = 1e-15
DAY_S = 86_400

LEVEL_GOOD = "GOOD TIME TO BUY"
LEVEL_NEUTRAL = "NEUTRAL"
LEVEL_POOR = "POOR TIME TO BUY"

LEVEL_READINGS = {
    LEVEL_GOOD: (
        "Mining pays poorly, so miners are usually cheap; a good window to shop"
    ),
    LEVEL_NEUTRAL: (
        "Hashprice is in its normal range; no reason to add or avoid miners on this signal."
    ),
    LEVEL_POOR: (
        "Mining pays well, so miners are pricey; better to hold or sell"
    ),
}

# Confirmed inputs (2026-12-06). There is no machine-price field.
DEFAULT_CONFIG: Dict[str, Any] = {
    "machine_name": "Antminer S21",
    "machine_TH": 200,
    "J_per_TH": 17.5,
    "power_rate_usd_kWh": 0.0835,
    "pool_fee_pct": 2.5,
    "payback_horizon_days": PAYBACK_HORIZON_DAYS,
    "next_halving_height": NEXT_HALVING_HEIGHT,
    "include_negative_margin_days": True,
}


def _f(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v: Any) -> Optional[int]:
    n = _f(v)
    if n is None:
        return None
    try:
        return int(n)
    except (TypeError, ValueError, OverflowError):
        return None


def day_floor(ts: Any) -> Optional[int]:
    n = _f(ts)
    if n is None:
        return None
    if n > 1e12:
        n = n / 1000.0
    return int(n) // DAY_S * DAY_S


def subsidy_at_height(height: Any) -> Optional[float]:
    h = _i(height)
    if h is None or h < 0:
        return None
    halvings = h // HALVING_INTERVAL
    if halvings >= 64:
        return 0.0
    return 50.0 / (2 ** halvings)


def format_hashprice(v: Any) -> str:
    n = _f(v)
    if n is None:
        return "—"
    return f"${n:,.2f}"


def hashprice_usd_per_ph_day(
    reward_btc: Any,
    btc_usd: Any,
    hashrate_ph: Any,
) -> Optional[float]:
    """144 × reward × BTC_USD ÷ network hashrate in PH/s."""
    reward = _f(reward_btc)
    price = _f(btc_usd)
    hr = _f(hashrate_ph)
    if reward is None or price is None or hr is None:
        return None
    if hr <= 0 or reward < 0 or price < 0:
        return None
    return (BLOCKS_PER_DAY * reward * price) / hr


def mean(values: Sequence[float]) -> Optional[float]:
    if not values:
        return None
    return sum(values) / len(values)


def sma(values: Sequence[float], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    if window <= 0:
        return [None] * len(values)
    for i in range(len(values)):
        if i + 1 < window:
            out.append(None)
            continue
        chunk = list(values[i + 1 - window : i + 1])
        out.append(sum(chunk) / window)
    return out


def reward_from_stats(
    total_fee_sats: Any,
    block_count: Any,
    subsidy: float = SUBSIDY_CURRENT,
) -> Optional[float]:
    """3.125 + average fees per block over the last `block_count` blocks."""
    fees = _f(total_fee_sats)
    n = _f(block_count)
    if fees is None or n is None or n <= 0 or subsidy < 0:
        return None
    return subsidy + (fees / n) / 1e8


def block_count_from_stats(raw: Any) -> Optional[int]:
    if not isinstance(raw, dict):
        return None
    start = _i(raw.get("startBlock"))
    end = _i(raw.get("endBlock"))
    if start is None or end is None or end < start:
        return None
    return end - start + 1


def three_day_avg_hashrate_ph(
    hashrate_hs_points: Sequence[Dict[str, Any]],
    *,
    at_day: Optional[int] = None,
) -> Optional[float]:
    """Average of the last three daily hashrate samples, in PH/s.

    Samples must be consecutive daily points whose timestamps span at most
    two days (a 3-day window). ``at_day`` is a UTC midnight unix timestamp;
    when omitted, the last point in the series is used.
    """
    days: List[Tuple[int, float]] = []
    seen = set()
    for p in hashrate_hs_points:
        if not isinstance(p, dict):
            continue
        d = day_floor(p.get("t") if p.get("t") is not None else p.get("timestamp"))
        v = _f(p.get("v") if p.get("v") is not None else p.get("avgHashrate"))
        if d is None or v is None or v <= 0 or d in seen:
            continue
        seen.add(d)
        days.append((d, v))
    days.sort(key=lambda x: x[0])
    if at_day is not None:
        days = [x for x in days if x[0] <= at_day]
    if len(days) < HR_AVG_DAYS:
        return None
    window = days[-HR_AVG_DAYS:]
    if window[-1][0] - window[0][0] > (HR_AVG_DAYS - 1) * DAY_S:
        return None
    return mean([v * PH_PER_H for _, v in window])


def daily_series_from_points(
    points: Iterable[Dict[str, Any]],
    *,
    t_keys: Sequence[str] = ("t", "timestamp", "time"),
    v_keys: Sequence[str] = ("v",),
    reduce: str = "last",
) -> Dict[int, float]:
    buckets: Dict[int, List[float]] = {}
    for p in points:
        if not isinstance(p, dict):
            continue
        t = None
        for k in t_keys:
            if p.get(k) is not None:
                t = day_floor(p.get(k))
                break
        v = None
        for k in v_keys:
            if p.get(k) is not None:
                v = _f(p.get(k))
                break
        if t is None or v is None:
            continue
        buckets.setdefault(t, []).append(v)
    out: Dict[int, float] = {}
    for t, vals in buckets.items():
        if reduce == "mean":
            m = mean(vals)
            if m is not None:
                out[t] = m
        else:
            out[t] = vals[-1]
    return out


def rewards_to_daily_btc(rows: Any) -> Dict[int, float]:
    """Map UTC day → average block reward in BTC (subsidy + fees)."""
    if not isinstance(rows, list):
        return {}
    pts = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        sats = _f(row.get("avgRewards"))
        if sats is None:
            continue
        pts.append({
            "t": row.get("timestamp") if row.get("timestamp") is not None else row.get("t"),
            "v": sats / 1e8,
        })
    return daily_series_from_points(pts, reduce="mean")


def prices_to_daily_usd(rows: Any) -> Dict[int, float]:
    if isinstance(rows, dict) and "prices" in rows:
        rows = rows.get("prices")
    if not isinstance(rows, list):
        return {}
    pts = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        usd = _f(row.get("USD") if row.get("USD") is not None else row.get("v"))
        if usd is None:
            continue
        pts.append({
            "t": row.get("time") if row.get("time") is not None else row.get("t"),
            "v": usd,
        })
    return daily_series_from_points(pts, reduce="last")


def build_daily_hashprice(
    hashrate_hs_points: Sequence[Dict[str, Any]],
    reward_btc_by_day: Dict[int, float],
    price_usd_by_day: Dict[int, float],
) -> List[Dict[str, float]]:
    """Daily hashprice using the 3-day average hashrate on each day."""
    days: List[Tuple[int, float]] = []
    seen = set()
    for p in hashrate_hs_points:
        if not isinstance(p, dict):
            continue
        d = day_floor(p.get("t") if p.get("t") is not None else p.get("timestamp"))
        v = _f(p.get("v") if p.get("v") is not None else p.get("avgHashrate"))
        if d is None or v is None or v <= 0 or d in seen:
            continue
        seen.add(d)
        days.append((d, v))
    days.sort(key=lambda x: x[0])
    rewards = {day_floor(k): v for k, v in reward_btc_by_day.items() if day_floor(k) is not None}
    prices = {day_floor(k): v for k, v in price_usd_by_day.items() if day_floor(k) is not None}
    out: List[Dict[str, float]] = []
    for i in range(HR_AVG_DAYS - 1, len(days)):
        window = days[i - (HR_AVG_DAYS - 1) : i + 1]
        t = window[-1][0]
        if window[-1][0] - window[0][0] > (HR_AVG_DAYS - 1) * DAY_S:
            continue
        reward = _f(rewards.get(t))
        price = _f(prices.get(t))
        hr_ph = mean([v * PH_PER_H for _, v in window])
        hp = hashprice_usd_per_ph_day(reward, price, hr_ph)
        if hp is None:
            continue
        out.append({"t": float(t), "v": hp})
    return out


def build_hp7_series(daily_hp: Sequence[Dict[str, float]]) -> List[Dict[str, float]]:
    ordered = sorted((p for p in daily_hp if _f(p.get("t")) is not None and _f(p.get("v")) is not None), key=lambda p: p["t"])
    values = [float(p["v"]) for p in ordered]
    avgs = sma(values, HP_SMA_DAYS)
    out: List[Dict[str, float]] = []
    for p, avg in zip(ordered, avgs):
        if avg is None:
            continue
        out.append({"t": float(p["t"]), "v": avg})
    return out


def percentile_rank(values: Sequence[float], today: float) -> Optional[float]:
    """Percentile of `today` within `values` (inclusive): 100 * count(v <= today) / n."""
    nums = [float(v) for v in values if _f(v) is not None]
    if not nums:
        return None
    n = len(nums)
    count = sum(1 for v in nums if v <= today)
    return 100.0 * count / n


def trailing_window(series: Sequence[Dict[str, float]], days: int) -> List[Dict[str, float]]:
    if not series:
        return []
    ordered = sorted(series, key=lambda p: p["t"])
    last_t = float(ordered[-1]["t"])
    cutoff = last_t - (days - 1) * DAY_S
    return [p for p in ordered if float(p["t"]) >= cutoff]


def raw_level(p: Optional[float], margin_positive: Optional[bool] = None) -> Optional[str]:
    """Tab badge band from today's HP7 percentile only.

    ``margin_positive`` is accepted for backward compatibility and ignored.
    Payback / breakeven do not affect the badge.

    API change: P ≤ 20 is always GOOD TIME TO BUY (no longer OPPORTUNISTIC
    vs WAIT). P ≥ 70 is POOR TIME TO BUY (was RICH).
    """
    if p is None:
        return None
    if p <= 20:
        return LEVEL_GOOD
    if p >= 70:
        return LEVEL_POOR
    return LEVEL_NEUTRAL


def efficiency_cutoff_j_per_th(hp7: Any, config: Dict[str, Any]) -> Optional[float]:
    """Max J/TH that still has a non-negative power margin at today's HP7.

    J/TH_max = HP7 × (1 − fee) ÷ (24 × rate)
    """
    hp = _f(hp7)
    rate = _f((config or {}).get("power_rate_usd_kWh"))
    fee_pct = _f((config or {}).get("pool_fee_pct"))
    if hp is None or rate is None or rate <= 0:
        return None
    fee = (fee_pct or 0.0) / 100.0
    if fee >= 1:
        return None
    return hp * (1.0 - fee) / (24.0 * rate)


def format_power_cents(rate: Any) -> Optional[str]:
    """Format $/kWh as a ¢ figure taken from the config rate, not hardcoded."""
    n = _f(rate)
    if n is None:
        return None
    cents = n * 100.0
    # Compact: 8, 8.4, or 8.35 — keep significant fraction from the json.
    text = f"{cents:.2f}".rstrip("0").rstrip(".")
    return f"{text}¢"


def format_cutoff_info_line(cutoff: Any, config: Dict[str, Any]) -> Optional[str]:
    """Info-only line for the tab. Never drives the badge."""
    x = _f(cutoff)
    cents = format_power_cents((config or {}).get("power_rate_usd_kWh"))
    if x is None or x <= 0 or not cents:
        return None
    return f"Machines need under {x:.1f} J/TH to beat {cents} power right now"


def apply_hysteresis(daily_raw: Sequence[Optional[str]], *, streak: int = HYSTERESIS_DAYS) -> List[Optional[str]]:
    """Official level switches only after `streak` straight days in a new band."""
    official: Optional[str] = None
    run_band: Optional[str] = None
    run = 0
    out: List[Optional[str]] = []
    for raw in daily_raw:
        if raw is None:
            run_band = None
            run = 0
            out.append(official)
            continue
        if raw == run_band:
            run += 1
        else:
            run_band = raw
            run = 1
        if run >= streak and official != raw:
            official = raw
        out.append(official)
    return out


def days_to_halving(
    tip_height: Any,
    *,
    next_height: int = NEXT_HALVING_HEIGHT,
    seconds_per_block: Optional[float] = None,
) -> Optional[float]:
    h = _i(tip_height)
    if h is None:
        return None
    left = next_height - h
    if left <= 0:
        return 0.0
    spb = _f(seconds_per_block)
    if spb is None or spb <= 0:
        spb = 600.0
    return left * spb / DAY_S


def seconds_per_block_from_adjustment(adj: Optional[Dict[str, Any]]) -> Optional[float]:
    """Prefer mempool timeAvg / remainingTime, converting millisecond fields."""
    if not isinstance(adj, dict):
        return None
    time_avg = _f(adj.get("timeAvg") if "timeAvg" in adj else adj.get("time_avg"))
    if time_avg is not None and time_avg > 0:
        # Observed mempool timeAvg is milliseconds per block (~600_000).
        return time_avg / 1000.0 if time_avg > 10_000 else time_avg
    remaining = _f(adj.get("remainingTime") if "remainingTime" in adj else adj.get("remaining_time_s"))
    blocks = _f(adj.get("remainingBlocks") if "remainingBlocks" in adj else adj.get("remaining_blocks"))
    if remaining is not None and blocks is not None and blocks > 0 and remaining > 0:
        sec = remaining / 1000.0 if remaining > 1e7 else remaining
        return sec / blocks
    return None


def retarget_days(adj: Optional[Dict[str, Any]], *, now: Optional[datetime] = None) -> Optional[float]:
    if not isinstance(adj, dict):
        return None
    iso = adj.get("estimated_retarget_at") or adj.get("estimatedRetargetDate")
    if iso is not None:
        if isinstance(iso, (int, float)) or (isinstance(iso, str) and iso.isdigit()):
            ts = _f(iso)
            if ts is not None and ts > 1e12:
                ts = ts / 1000.0
            if ts is not None:
                delta = ts - (now or datetime.now(timezone.utc)).timestamp()
                return max(0.0, delta / DAY_S)
        try:
            dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = (dt - (now or datetime.now(timezone.utc))).total_seconds()
            return max(0.0, delta / DAY_S)
        except ValueError:
            pass
    remaining = _f(adj.get("remaining_time_s") if adj.get("remaining_time_s") is not None else adj.get("remainingTime"))
    if remaining is None or remaining < 0:
        return None
    sec = remaining / 1000.0 if remaining > 1e7 else remaining
    return sec / DAY_S


def revenue_and_cost_per_th(hp7: Any, config: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Return today's (pre-halving) rev, cost, and margin per TH/s per day."""
    th_ref = _f(config.get("machine_TH")) or 200.0
    jth = _f(config.get("J_per_TH"))
    rate = _f(config.get("power_rate_usd_kWh"))
    fee_pct = _f(config.get("pool_fee_pct"))
    hp = _f(hp7)
    if hp is None or jth is None or jth < 0 or rate is None or rate < 0 or fee_pct is None:
        return None
    if hp < 0 or fee_pct >= 100:
        return None
    fee = fee_pct / 100.0
    rev_th = (hp / 1000.0) * (1.0 - fee)
    cost_th = (jth / 1000.0) * 24.0 * rate
    return {
        "rev_th_day": rev_th,
        "cost_th_day": cost_th,
        "margin_th_day": rev_th - cost_th,
        "machine_TH": th_ref,
    }


def breakeven_per_th(
    hp7: Any,
    config: Dict[str, Any],
    *,
    days_to_halving_val: Optional[float],
) -> Dict[str, Any]:
    """Most 1 TH/s can cost and still pay back in the horizon at today's HP7.

    Sums (rev − cost) over 540 days. Revenue is halved after the next
    halving ETA. Days whose margin is negative (typical after the halving
    when today's margin is thin) are included as-is and pull the total
    down. That choice is conservative and is recorded on the config as
    include_negative_margin_days.
    """
    parts = revenue_and_cost_per_th(hp7, config)
    horizon = _i(config.get("payback_horizon_days")) or PAYBACK_HORIZON_DAYS
    if parts is None:
        return {
            "breakeven_usd_per_th": None,
            "breakeven_usd_ref": None,
            "margin_th_day": None,
            "rev_th_day": None,
            "cost_th_day": None,
            "margin_positive": None,
            "label": "needs inputs",
            "needs": "HP7" if _f(hp7) is None else "power or fee inputs",
            "machine_TH": _f((config or {}).get("machine_TH")) or 200.0,
        }

    rev_th = parts["rev_th_day"]
    cost_th = parts["cost_th_day"]
    margin = parts["margin_th_day"]
    th_ref = parts["machine_TH"]
    halving_after = days_to_halving_val
    if halving_after is None:
        halving_after = float("inf")

    total = 0.0
    for day in range(1, horizon + 1):
        rev = rev_th / 2.0 if day > halving_after else rev_th
        total += rev - cost_th

    margin_positive = bool(margin > 0 and total > 0)
    return {
        "breakeven_usd_per_th": total,
        "breakeven_usd_ref": total * th_ref,
        "margin_th_day": margin,
        "rev_th_day": rev_th,
        "cost_th_day": cost_th,
        "margin_positive": margin_positive,
        "label": format_breakeven(total),
        # When <= 0, label is the no-payback wording; leave label_ref blank
        # so the UI does not repeat the same phrase after a middle dot.
        "label_ref": "" if total <= 0 else format_breakeven(total * th_ref, suffix=f" for {th_ref:.0f} TH"),
        "needs": None,
        "machine_TH": th_ref,
        "horizon_days": horizon,
        "include_negative_margin_days": True,
    }


NO_PAYBACK_LABEL = "No price pays back right now"


def format_breakeven(v: Any, *, suffix: str = "/TH") -> str:
    n = _f(v)
    if n is None:
        return "—"
    # Chris (2026-12-06): when breakeven is <= 0, do not show a negative
    # $/TH or $ per 200 TH figure. No machine price pays back in that case.
    if n <= 0:
        return NO_PAYBACK_LABEL
    return f"${n:,.2f}{suffix}"



def difficulty_note(
    change_pct: Any,
    days_n: Any,
    hp7: Any,
) -> Optional[Dict[str, Any]]:
    chg = _f(change_pct)
    days = _f(days_n)
    hp = _f(hp7)
    if chg is None or hp is None or hp <= 0:
        return None
    if abs(chg) < DIFF_NOTE_THRESHOLD_PCT:
        return None
    expected = hp / (1.0 + chg / 100.0)
    x = abs(expected / hp - 1.0) * 100.0
    n_label = ""
    n_days = None
    if days is not None:
        n_days = max(0, int(round(days)))
        n_label = f" in {n_days} days"
    if chg >= DIFF_NOTE_THRESHOLD_PCT:
        text = f"next adjustment likely pushes hashprice ~{x:.1f}% lower{n_label}"
    elif chg <= -DIFF_NOTE_THRESHOLD_PCT:
        # Spec's short form is "likely lifts ~X%"; include the same N-days
        # window as the upside case so the note is usable on the tab.
        text = f"next adjustment likely lifts hashprice ~{x:.1f}%{n_label}"
    else:
        return None
    return {
        "text": text,
        "expected_hp": expected,
        "change_pct": chg,
        "days": n_days,
    }


def load_signal_config(path: Optional[Path] = None) -> Dict[str, Any]:
    dest = path or CONFIG_PATH
    cfg = dict(DEFAULT_CONFIG)
    if dest.is_file():
        try:
            raw = json.loads(dest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            cfg.update(raw)
    return cfg


def build_miner_signal(
    *,
    hp7_series: Sequence[Dict[str, float]],
    daily_hashprice: Sequence[Dict[str, float]],
    current_hp7: Optional[float],
    config: Dict[str, Any],
    tip_height: Optional[int],
    adjustment: Optional[Dict[str, Any]],
    seconds_per_block: Optional[float] = None,
) -> Dict[str, Any]:
    """Assemble the signal payload for the FCC Bitcoin tab."""
    ordered_hp7 = sorted(
        (p for p in hp7_series if _f(p.get("t")) is not None and _f(p.get("v")) is not None),
        key=lambda p: p["t"],
    )
    window = trailing_window(ordered_hp7, PERCENTILE_WINDOW)
    enough = len(window) >= PERCENTILE_WINDOW
    p = None
    lo = None
    hi = None
    if enough and current_hp7 is not None:
        vals = [float(x["v"]) for x in window]
        p = percentile_rank(vals, current_hp7)
        lo = min(vals)
        hi = max(vals)

    spb = seconds_per_block
    if spb is None:
        spb = seconds_per_block_from_adjustment(adjustment)
    dth = days_to_halving(
        tip_height,
        next_height=int(config.get("next_halving_height") or NEXT_HALVING_HEIGHT),
        seconds_per_block=spb,
    )
    brk = breakeven_per_th(current_hp7, config, days_to_halving_val=dth)

    # Each day's P uses the trailing 365 days ending that day.
    # The tab badge is percentile-only; breakeven stays in the payload
    # for deal-watch but does not choose the band.
    raw_hist: List[Optional[str]] = []
    for i, pt in enumerate(ordered_hp7):
        start = i + 1 - PERCENTILE_WINDOW
        if start < 0:
            raw_hist.append(None)
            continue
        vals = [float(x["v"]) for x in ordered_hp7[start : i + 1]]
        pi = percentile_rank(vals, float(pt["v"]))
        raw_hist.append(raw_level(pi))
    official_hist = apply_hysteresis(raw_hist) if raw_hist else []
    level = official_hist[-1] if official_hist else None

    history_label = None if enough else "not enough history"
    note = difficulty_note(
        (adjustment or {}).get("difficulty_change_pct")
        if adjustment and adjustment.get("difficulty_change_pct") is not None
        else (adjustment or {}).get("difficultyChange"),
        retarget_days(adjustment),
        current_hp7,
    )

    if current_hp7 is None:
        hp7_label = "—"
    else:
        hp7_label = format_hashprice(current_hp7)

    reading = LEVEL_READINGS.get(level or "") if level else None
    cutoff = efficiency_cutoff_j_per_th(current_hp7, config)
    efficiency_info = format_cutoff_info_line(cutoff, config)

    return {
        "hp7": current_hp7,
        "hp7_label": hp7_label,
        "percentile": p,
        "range_365_min": lo,
        "range_365_max": hi,
        "history": "ok" if enough else "not enough history",
        "history_label": history_label,
        "level": level,
        "reading": reading,
        # breakeven stays in the payload for Grok's deal-watch routine
        # and for backward compatibility. The tab must not render it.
        "breakeven": brk,
        "efficiency_cutoff_j_per_th": cutoff,
        "efficiency_info": efficiency_info,
        "difficulty_note": note["text"] if note else None,
        "difficulty_note_detail": note,
        "days_to_halving": dth,
        "daily_hashprice_points": len(daily_hashprice),
        "hp7_points": len(hp7_series),
    }


def attach_current_hashprice(
    *,
    reward_btc: Optional[float],
    btc_usd: Optional[float],
    hashrate_ph_3d: Optional[float],
    daily_hp: Sequence[Dict[str, float]],
    today_t: Optional[int] = None,
) -> Tuple[Optional[float], Optional[float], List[Dict[str, float]], List[Dict[str, float]]]:
    """Return (current_daily_hp, hp7, daily_series, hp7_series).

    Today's hashprice uses the specified 144-block fee window, live USD, and
    3-day average hashrate, then is appended to the historical daily series
    before HP7 is computed.
    """
    series = [dict(p) for p in daily_hp]
    today_hp = hashprice_usd_per_ph_day(reward_btc, btc_usd, hashrate_ph_3d)
    if today_hp is not None:
        t = today_t if today_t is not None else day_floor(datetime.now(timezone.utc).timestamp())
        if t is not None:
            series = [p for p in series if int(p["t"]) != int(t)]
            series.append({"t": float(t), "v": today_hp})
            series.sort(key=lambda p: p["t"])
    hp7s = build_hp7_series(series)
    hp7 = hp7s[-1]["v"] if hp7s else None
    return today_hp, hp7, series, hp7s
