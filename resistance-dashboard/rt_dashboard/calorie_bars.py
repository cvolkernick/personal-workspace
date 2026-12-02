"""Calorie pacing and civil-day in/out delta for the Today tab.

Today-card *totals* (consumed, remaining, in/out) use the ET calendar day,
midnight → now (approved 2026-12-02, t368u). Logged today kcal equals the
in-vs-out **in** figure by construction.

Pace uses a fixed 7:00 AM–11:00 PM window inside that calendar day
(``calendar_day_pace_window``), never last wake / bedtime / ``empty_at``:
before 7:00 AM there is no ahead/behind call ("window opens 7:00 AM"),
inside the window pace is linear, after 11:00 PM expected = full target.
``eating_window_fraction`` stays as a library helper for non-Today callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Union


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        s = str(value).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _food_log_as_dict(log: Any) -> Optional[dict]:
    if log is None:
        return None
    if isinstance(log, dict):
        return log
    if hasattr(log, "to_dict"):
        try:
            d = log.to_dict()
            return d if isinstance(d, dict) else None
        except Exception:
            pass
    # Duck-type FoodLogEntry
    date = getattr(log, "date", None)
    if not date:
        return None
    return {
        "date": date,
        "time": getattr(log, "time", None),
        "calories": getattr(log, "calories", None),
        "protein_g": getattr(log, "protein_g", None),
        "carbs_g": getattr(log, "carbs_g", None),
        "fat_g": getattr(log, "fat_g", None),
        "name": getattr(log, "name", None),
        "nutrients": getattr(log, "nutrients", None) or {},
    }


def food_log_event_time(
    log: Any, *, default_tz: Optional[timezone] = None
) -> Optional[datetime]:
    """Local civil datetime for a food log (date + HH:MM when present).

    Logs without a time stamp are placed at local noon so full-day rows still
    land inside a typical multi-day wake window.
    """
    d = _food_log_as_dict(log)
    if not d:
        return None
    day = str(d.get("date") or "")[:10]
    if len(day) < 10:
        return None
    try:
        y, m, dd = int(day[0:4]), int(day[5:7]), int(day[8:10])
    except ValueError:
        return None
    if default_tz is None:
        from .timeutil import local_tz

        tz = local_tz()
    else:
        tz = default_tz
    hh, mm = 12, 0  # noon fallback for date-only logs
    traw = d.get("time")
    if traw:
        ts = str(traw).strip()
        # Accept HH:MM or HH:MM:SS
        parts = ts.replace(".", ":").split(":")
        try:
            if len(parts) >= 2:
                hh = int(parts[0])
                mm = int(parts[1])
        except (TypeError, ValueError):
            hh, mm = 12, 0
    try:
        return datetime(y, m, dd, hh, mm, 0, tzinfo=tz)
    except ValueError:
        return None


def sum_intake_in_window(
    food_logs: Optional[Sequence[Any]],
    *,
    window_start: Any,
    window_end: Any,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Sum macros for food logs with event time in [window_start, cutoff].

    cutoff = min(now, window_end) so future meals past bedtime are excluded.
    Spans midnight correctly when the wake window crosses civil days.
    """
    if now is None:
        from .timeutil import local_now

        now = local_now()
    elif now.tzinfo is None:
        from .timeutil import local_tz

        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz())

    start = _parse_dt(window_start)
    end = _parse_dt(window_end)
    if start is None or end is None:
        return {
            "calories": 0.0,
            "protein_g": 0.0,
            "carbs_g": 0.0,
            "fat_g": 0.0,
            "log_count": 0,
            "source": "none",
        }
    start = start.astimezone(now.tzinfo)
    end = end.astimezone(now.tzinfo)
    cutoff = min(now, end)

    totals = {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0}
    count = 0
    nutrient_maps: List[Any] = []
    for log in food_logs or []:
        dt = food_log_event_time(log, default_tz=now.tzinfo)  # type: ignore[arg-type]
        if dt is None:
            continue
        dt = dt.astimezone(now.tzinfo)
        if dt < start or dt > cutoff:
            continue
        d = _food_log_as_dict(log) or {}
        try:
            totals["calories"] += float(d.get("calories") or 0)
            totals["protein_g"] += float(d.get("protein_g") or 0)
            totals["carbs_g"] += float(d.get("carbs_g") or 0)
            totals["fat_g"] += float(d.get("fat_g") or 0)
            count += 1
            nutrient_maps.append(d.get("nutrients"))
        except (TypeError, ValueError):
            continue

    from .nutrition_micros import sum_micros

    micros = sum_micros(nutrient_maps) if count else {}
    out = {
        "calories": round(totals["calories"], 1),
        "protein_g": round(totals["protein_g"], 1),
        "carbs_g": round(totals["carbs_g"], 1),
        "fat_g": round(totals["fat_g"], 1),
        "log_count": count,
        "source": "eating_window_logs" if count else "none",
        "window_start": start.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "cutoff": cutoff.isoformat(timespec="seconds"),
    }
    if micros:
        out["micros"] = micros
    return out


def eating_window_fraction(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    last_wake_at: Any = None,
    empty_at: Any = None,
    awake_budget_hours: float = 15.0,
    mode: str = "eating",
) -> Dict[str, Any]:
    """Fraction of the eating/wake window elapsed in [0, 1].

    Window start = last wake; end = empty_at or wake + awake_budget_hours.
    Fallback (no wake): viewer civil day so far (midnight → now / 24h).
    Same clock as sleep-battery wake → empty — not a second 08:00–20:00 window.

    ``mode``:
      eating (default) — after empty_at, civil midnight→now / 24 so calorie
        pacing is not pinned to yesterday's finished cycle.
      hydration — after empty_at, hold the wake→empty clock at fraction 1.0
        (source ``sleep_battery_after_empty``). Hydration actual is already
        timed sips in that window; mixing it with civil /24 is a false ahead.
    """
    if now is None or tz_name:
        from .timeutil import local_now

        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        from .timeutil import local_tz

        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz(tz_name))

    wake = _parse_dt(last_wake_at)
    end = _parse_dt(empty_at)
    budget = max(1.0, float(awake_budget_hours or 15.0))
    source = "sleep_battery"

    def _civil_day_window(src: str) -> Dict[str, Any]:
        # Stay on the clock attached to `now` (viewer TZ when dashboard passes it).
        # Do not re-project through process TZ (UTC on Vercel).
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = start + timedelta(hours=24)
        total = max(1.0, (day_end - start).total_seconds())
        elapsed = (now - start).total_seconds()
        frac = max(0.0, min(1.0, elapsed / total))
        return {
            "fraction": round(frac, 4),
            "hours_elapsed": round(max(0.0, elapsed / 3600.0), 2),
            "hours_total": round(total / 3600.0, 2),
            "hours_left": round(max(0.0, (day_end - now).total_seconds() / 3600.0), 2),
            "window_start": start.isoformat(timespec="seconds"),
            "window_end": day_end.isoformat(timespec="seconds"),
            "source": src,
        }

    if wake is None:
        return _civil_day_window("civil_day_fallback")

    wake_local = wake.astimezone(now.tzinfo)
    if wake_local > now:
        # Planned alarm / 7am approx is not an eating-window start.
        return _civil_day_window("civil_day_before_wake")
    if end is None:
        end = wake_local + timedelta(hours=budget)
    else:
        end = end.astimezone(now.tzinfo)

    # Wake→empty already finished (battery empty / overdue for sleep).
    # Eating: keep pacing on the *current* civil day so we don't pin intake
    # to the completed cycle (e.g. yesterday's meals at 100% of an expired
    # window). Hydration: hold the wake clock at 100% — consumed is already
    # [last_wake_at, empty_at] and must not mix with civil /24.
    if now > end:
        mode_key = (mode or "eating").strip().lower()
        if mode_key == "hydration":
            total_sec = max(1.0, (end - wake_local).total_seconds())
            hours_total = total_sec / 3600.0
            return {
                "fraction": 1.0,
                "hours_elapsed": round(hours_total, 2),
                "hours_total": round(hours_total, 2),
                "hours_left": 0.0,
                "window_start": wake_local.isoformat(timespec="seconds"),
                "window_end": end.isoformat(timespec="seconds"),
                "source": "sleep_battery_after_empty",
            }
        return _civil_day_window("civil_day_after_empty")

    wake = wake_local
    total_sec = max(1.0, (end - wake).total_seconds())
    elapsed_sec = (now - wake).total_seconds()
    frac = max(0.0, min(1.0, elapsed_sec / total_sec))
    hours_elapsed = max(0.0, elapsed_sec / 3600.0)
    hours_total = total_sec / 3600.0
    hours_left = max(0.0, (end - now).total_seconds() / 3600.0)

    return {
        "fraction": round(frac, 4),
        "hours_elapsed": round(hours_elapsed, 2),
        "hours_total": round(hours_total, 2),
        "hours_left": round(hours_left, 2),
        "window_start": wake.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "source": source,
    }


# Fixed Today pace window inside the ET calendar day (approved t368u).
PACE_WINDOW_START_HOUR = 7
PACE_WINDOW_END_HOUR = 23
PACE_WINDOW_OPENS_LABEL = "7:00 AM"
PACE_WINDOW_CLOSES_LABEL = "11:00 PM"


def _tz_short_label(now: datetime) -> str:
    key = str(getattr(now.tzinfo, "key", "") or "")
    if key in ("America/New_York", "US/Eastern"):
        return "ET"
    return str(now.tzname() or "").strip()


def pace_window_label(now: Optional[datetime] = None) -> str:
    """Athlete-facing window label, e.g. ``window 7:00 AM–11:00 PM ET``."""
    tz = _tz_short_label(now) if now is not None else "ET"
    base = f"window {PACE_WINDOW_OPENS_LABEL}–{PACE_WINDOW_CLOSES_LABEL}"
    return f"{base} {tz}".strip()


def calendar_day_pace_window(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Pace fraction on the fixed 7:00 AM–11:00 PM window of today's date.

    Depends only on the clock: no ``last_wake_at``, bedtime or ``empty_at``.

    * before 7:00 AM: fraction 0, ``state`` = ``before`` (no ahead/behind).
    * 7:00 AM–11:00 PM: fraction = elapsed / 16h, ``state`` = ``open``.
    * 11:00 PM–midnight: fraction 1.0, ``state`` = ``after``.
    """
    if now is None or tz_name:
        from .timeutil import local_now

        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        from .timeutil import local_tz

        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz(tz_name))

    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = now.replace(
        hour=PACE_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )
    end = now.replace(hour=PACE_WINDOW_END_HOUR, minute=0, second=0, microsecond=0)
    total = max(1.0, (end - start).total_seconds())
    if now < start:
        state = "before"
        frac = 0.0
        elapsed = 0.0
    elif now >= end:
        state = "after"
        frac = 1.0
        elapsed = total
    else:
        state = "open"
        elapsed = (now - start).total_seconds()
        frac = max(0.0, min(1.0, elapsed / total))
    hours_left = max(0.0, (end - now).total_seconds() / 3600.0)
    return {
        "fraction": round(frac, 4),
        "hours_elapsed": round(max(0.0, elapsed / 3600.0), 2),
        "hours_total": round(total / 3600.0, 2),
        "hours_left": round(hours_left, 2),
        "window_start": start.isoformat(timespec="seconds"),
        "window_end": end.isoformat(timespec="seconds"),
        "day_start": day_start.isoformat(timespec="seconds"),
        "date": day_start.strftime("%Y-%m-%d"),
        "state": state,
        "open": state == "open",
        "opens_at": PACE_WINDOW_OPENS_LABEL,
        "closes_at": PACE_WINDOW_CLOSES_LABEL,
        "label": pace_window_label(now),
        "clock": "calendar_day",
        "source": "calendar_day_window",
    }


# Calories: green (and the "on pace" label) within ±10% of paced expected,
# both over and under. Other macros/micros keep the 5% ladder.
CALORIE_PACE_GREEN_MAX = 0.10


def _pace_rel_denom(paced: float, target: float) -> float:
    """Shared denominator for pace relative error (band + calorie label)."""
    return max(paced, target * 0.05, 1.0)


def _calorie_on_pace(*, delta: float, paced: float, target: float) -> bool:
    """Label rule: exactly the calorie green band (rel <= 0.10, same denominator
    and float expression as pace_vs_expected), so on_pace iff green."""
    rel = abs(delta) / _pace_rel_denom(paced, target)
    return rel <= CALORIE_PACE_GREEN_MAX


def calorie_pacing(
    *,
    consumed: float,
    target: float,
    window_fraction: float,
    window_state: str = "open",
) -> Dict[str, Any]:
    """Paced budget vs calendar-day intake for the calorie pacing bar.

    paced_budget = target * clamp(window_fraction, 0, 1)
    fill_pct = consumed / target (0–100+, capped display later)
    expected_pct = window_fraction * 100  (marker on the track)
    ``window_state`` = ``before`` (pre 7:00 AM): totals only, status
    ``start``, no ahead/behind call.
    """
    consumed = max(0.0, float(consumed or 0))
    target = max(0.0, float(target or 0))
    frac = max(0.0, min(1.0, float(window_fraction or 0)))
    if str(window_state or "") == "before":
        frac = 0.0

    if target <= 0:
        return {
            "consumed": round(consumed, 1),
            "target": 0.0,
            "window_fraction": frac,
            "paced_budget": 0.0,
            "delta_vs_pace": round(consumed, 1),
            "fill_pct": 0.0,
            "expected_pct": round(frac * 100.0, 1),
            "status": "no_target",
            "summary": "Set a calorie target to pace intake.",
        }

    paced = target * frac
    fill_pct = min(150.0, (consumed / target) * 100.0)
    expected_pct = frac * 100.0
    delta = consumed - paced  # + ahead of pace, − behind

    if str(window_state or "") == "before":
        # Before 7:00 AM: no judgment on overnight intake on the new date.
        return {
            "consumed": round(consumed, 1),
            "target": round(target, 1),
            "window_fraction": 0.0,
            "paced_budget": 0.0,
            "delta_vs_pace": 0.0,
            "fill_pct": round(fill_pct, 1),
            "expected_pct": 0.0,
            "status": "start",
            "window_state": "before",
            "summary": (
                f"{consumed:g} / {target:g} kcal · window opens "
                f"{PACE_WINDOW_OPENS_LABEL}"
            ),
        }
    if frac <= 0.02 and consumed <= 0:
        status = "start"
        summary = f"Pace window just opened · target {target:g} kcal"
    elif _calorie_on_pace(delta=delta, paced=paced, target=target):
        status = "on_pace"
        summary = (
            f"{consumed:g} / {target:g} kcal · on pace "
            f"(budget ~{paced:.0f} at {frac * 100:.0f}% of window)"
        )
    elif delta > 0:
        status = "ahead"
        summary = (
            f"{consumed:g} / {target:g} kcal · {delta:.0f} ahead of pace "
            f"(~{paced:.0f} expected now)"
        )
    else:
        status = "behind"
        summary = (
            f"{consumed:g} / {target:g} kcal · {abs(delta):.0f} behind pace "
            f"(~{paced:.0f} expected now)"
        )

    return {
        "consumed": round(consumed, 1),
        "target": round(target, 1),
        "window_fraction": round(frac, 4),
        "paced_budget": round(paced, 1),
        "delta_vs_pace": round(delta, 1),
        "fill_pct": round(fill_pct, 1),
        "expected_pct": round(expected_pct, 1),
        "status": status,
        "summary": summary,
    }


# Nutrient kind → canonical key. Unknown kinds fall back to calories/symmetric.
_PACE_KIND_ALIASES = {
    "calories": "calories",
    "kcal": "calories",
    "cal": "calories",
    "protein": "protein",
    "protein_g": "protein",
    "p": "protein",
    "carbs": "carbs",
    "carbs_g": "carbs",
    "c": "carbs",
    "carbohydrates": "carbs",
    "fat": "fat",
    "fat_g": "fat",
    "f": "fat",
    "hydration": "hydration",
    "water": "hydration",
    "water_ml": "hydration",
    "ml": "hydration",
    "fiber": "fiber",
    "fiber_g": "fiber",
    "floor": "floor",
    "sugar": "sugar",
    "sugar_g": "sugar",
    "sodium": "sodium",
    "sodium_mg": "sodium",
    "sodium_g": "sodium",
    "salt": "sodium",
    "limit": "limit",
}
# floor: behind is the problem (hydration, fiber). Ahead stays green.
# limit: ahead is the problem (sugar, sodium). Behind stays green.
_PACE_FLOOR_KINDS = frozenset({"hydration", "fiber", "floor"})
_PACE_LIMIT_KINDS = frozenset({"sugar", "sodium", "limit"})


def _canonical_pace_kind(kind: Optional[str]) -> str:
    key = (kind or "calories").strip().lower()
    return _PACE_KIND_ALIASES.get(key, "calories")


def _pace_direction(kind_key: str) -> str:
    """Which side of pace is the problem state.

    ``floor`` — under/behind is bad (hydration, fiber). Ahead is fine.
    ``limit`` — over/ahead is bad (sugar, sodium). Behind is fine.
    ``symmetric`` — both sides use the |rel| ladder (calories, carbs, fat).
    Protein is symmetric with a looser *over* threshold, applied separately.
    """
    if kind_key in _PACE_FLOOR_KINDS:
        return "floor"
    if kind_key in _PACE_LIMIT_KINDS:
        return "limit"
    return "symmetric"


def _pace_unit(kind_key: str) -> str:
    if kind_key == "calories":
        return "kcal"
    if kind_key == "hydration":
        return "ml"
    if kind_key == "sodium":
        return "mg"
    return "g"


def present_micro(blob: Optional[dict], key: str) -> Optional[float]:
    """fiber_g / sugar_g / sodium_mg from a consumed dict. Absent → None (never 0)."""
    if not blob:
        return None
    nested = blob.get("micros") if isinstance(blob.get("micros"), dict) else None
    sources = [blob]
    if nested:
        sources.append(nested)
    if key == "sodium_mg":
        for src in sources:
            raw = src.get("sodium_mg")
            if raw is not None and raw != "":
                try:
                    return float(raw)
                except (TypeError, ValueError):
                    pass
            raw_g = src.get("sodium_g")
            if raw_g is not None and raw_g != "":
                try:
                    return float(raw_g) * 1000.0
                except (TypeError, ValueError):
                    pass
        return None
    for src in sources:
        raw = src.get(key)
        if raw is None or raw == "":
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return None


def _optional_target(targets: Optional[dict], key: str) -> Optional[float]:
    if not targets:
        return None
    raw = targets.get(key)
    if raw is None or raw == "":
        return None
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _resolved_micro_target(
    applied: Optional[dict], recommended: Optional[dict], key: str
) -> Optional[float]:
    """Applied micro first; else coach recommended. Never invent 0."""
    got = _optional_target(applied, key)
    if got is not None:
        return got
    return _optional_target(recommended, key)


def _muted_micro_pace(
    *,
    kind: str,
    consumed: Optional[float],
    target: float,
    window_fraction: float,
    status: str,
) -> Dict[str, Any]:
    kind_key = _canonical_pace_kind(kind)
    frac = max(0.0, min(1.0, float(window_fraction or 0)))
    if status == "no_data":
        summary = f"No logged {kind_key} yet."
    else:
        summary = f"Set a {kind_key} target to pace intake."
    return {
        "kind": kind_key,
        "direction": _pace_direction(kind_key),
        "consumed": None if consumed is None else round(float(consumed), 1),
        "target": round(float(target or 0), 1),
        "window_fraction": round(frac, 4),
        "paced_expected": 0.0,
        "delta_vs_pace": None,
        "rel_error": None,
        "side": "none",
        "band": "muted",
        "color": "muted",
        "bar_pct": 0.0,
        "status": status,
        "summary": summary,
    }


def micro_pace_vs_expected(
    *,
    consumed: Optional[float],
    target: Optional[float],
    window_fraction: float,
    kind: str,
    window_state: str = "open",
) -> Dict[str, Any]:
    """Pace a micro: missing logged values stay muted — never fabricated as 0."""
    tgt = float(target) if target is not None else 0.0
    if consumed is None:
        return _muted_micro_pace(
            kind=kind,
            consumed=None,
            target=tgt,
            window_fraction=window_fraction,
            status="no_data" if tgt > 0 else "no_target",
        )
    return pace_vs_expected(
        consumed=consumed,
        target=tgt,
        window_fraction=window_fraction,
        kind=kind,
        window_state=window_state,
    )


def pace_vs_expected(
    *,
    consumed: float,
    target: float,
    window_fraction: float,
    kind: str = "calories",
    window_state: str = "open",
) -> Dict[str, Any]:
    """Signed deviation from paced expected intake (center = on pace).

    ``paced = target * clamp(window_fraction)``. Relative error uses
    ``max(paced, 5% of day target)`` so early-window tiny budgets don't go red
    after a normal first meal.

    Color bands (coach defaults) on the *problem* side of ``direction``:
      green  |rel| ≤ 5% of paced denom (calories: ≤ 10%, both sides)
      yellow 5% < |rel| ≤ 20%
      red    |rel| > 20%

    Direction (from ``kind``, one ladder — do not fork for #571):
      ``floor`` (hydration, fiber, or kind=floor): behind uses the ladder;
        ahead is always green.
      ``limit`` (sugar, sodium, or kind=limit): ahead uses the ladder;
        behind is always green.
      ``symmetric`` (calories, carbs, fat): both sides use the ladder.

    Protein *over* is looser (green to 15%, yellow to 30%) — surplus protein on
    a cut is usually fine; under-protein stays on the tight ladder.

    ``window_state="before"`` (before 7:00 AM on the calendar day): muted,
    status ``start``, no ahead/behind side — intake vs day target only.
    """
    consumed = max(0.0, float(consumed or 0))
    target = max(0.0, float(target or 0))
    frac = max(0.0, min(1.0, float(window_fraction or 0)))
    kind_key = _canonical_pace_kind(kind)
    direction = _pace_direction(kind_key)

    if target <= 0:
        return {
            "kind": kind_key,
            "direction": direction,
            "consumed": round(consumed, 1),
            "target": 0.0,
            "window_fraction": round(frac, 4),
            "paced_expected": 0.0,
            "delta_vs_pace": round(consumed, 1),
            "rel_error": None,
            "side": "none",
            "band": "muted",
            "color": "muted",
            "bar_pct": 0.0,
            "status": "no_target",
            "summary": f"Set a {kind_key} target to pace intake.",
        }

    if str(window_state or "") == "before":
        unit = _pace_unit(kind_key)
        return {
            "kind": kind_key,
            "direction": direction,
            "consumed": round(consumed, 1),
            "target": round(target, 1),
            "window_fraction": 0.0,
            "paced_expected": 0.0,
            "delta_vs_pace": 0.0,
            "rel_error": None,
            "side": "start",
            "band": "muted",
            "color": "muted",
            "bar_pct": 0.0,
            "status": "start",
            "window_state": "before",
            "summary": (
                f"{consumed:g} / {target:g} {unit} · window opens "
                f"{PACE_WINDOW_OPENS_LABEL}"
            ),
        }

    paced = target * frac
    # Denom avoids divide-by-near-zero early in the window
    rel_denom = _pace_rel_denom(paced, target)
    delta = consumed - paced
    rel = abs(delta) / rel_denom

    # Half-track scale: 30% relative error fills the side (readable severity)
    bar_pct = min(100.0, (rel / 0.30) * 100.0)

    if frac <= 0.02 and consumed <= 0:
        side = "start"
        band = "green"
        color = "green"
        status = "start"
        summary = f"{kind_key}: pace window opening · day target {target:g}"
    else:
        if abs(delta) < 0.5 or rel < 0.005:
            side = "on"
        elif delta > 0:
            side = "ahead"
        else:
            side = "behind"

        # Thresholds
        if kind_key == "protein" and delta > 0:
            green_max, yellow_max = 0.15, 0.30
        elif kind_key == "calories":
            green_max, yellow_max = CALORIE_PACE_GREEN_MAX, 0.20
        else:
            green_max, yellow_max = 0.05, 0.20

        # Direction-aware: the good side of floor/limit never warns.
        if direction == "floor" and side == "ahead":
            band, color = "green", "green"
            status = "ahead_ok"
        elif direction == "limit" and side == "behind":
            band, color = "green", "green"
            status = "behind_ok"
        elif rel <= green_max:
            band, color = "green", "green"
            status = "on_pace" if side in ("on", "start") else f"{side}_ok"
        elif rel <= yellow_max:
            band, color = "yellow", "yellow"
            status = f"{side}_watch"
        else:
            band, color = "red", "red"
            status = f"{side}_off"

        unit = _pace_unit(kind_key)
        if side == "on":
            summary = (
                f"{consumed:g} / paced ~{paced:.0f} {unit} · on pace "
                f"({frac * 100:.0f}% of window · day {target:g})"
            )
        elif side == "ahead":
            summary = (
                f"{consumed:g} {unit} · +{delta:.0f} ahead of pace "
                f"(~{paced:.0f} expected now · day {target:g})"
            )
        else:
            summary = (
                f"{consumed:g} {unit} · {abs(delta):.0f} behind pace "
                f"(~{paced:.0f} expected now · day {target:g})"
            )

    return {
        "kind": kind_key,
        "direction": direction,
        "consumed": round(consumed, 1),
        "target": round(target, 1),
        "window_fraction": round(frac, 4),
        "paced_expected": round(paced, 1),
        "delta_vs_pace": round(delta, 1),
        "rel_error": round(rel, 4),
        "side": side,
        "band": band,
        "color": color,
        "bar_pct": round(bar_pct, 1),
        "status": status,
        "summary": summary,
    }


def civil_day_macros(today_consumed: Optional[dict] = None) -> Dict[str, float]:
    """Calendar-day intake totals (midnight–midnight). Missing keys are 0, not invented."""
    civil = today_consumed or {}
    out: Dict[str, float] = {}
    for key in ("calories", "protein_g", "carbs_g", "fat_g"):
        try:
            out[key] = round(float(civil.get(key) or 0), 1)
        except (TypeError, ValueError):
            out[key] = 0.0
    return out


def pace_clock_copy(window_source: Optional[str] = None) -> str:
    """Athlete-facing label for which clock pace / on-pace / ahead / behind uses."""
    src = str(window_source or "").strip()
    if src == "calendar_day_window":
        return f"calendar day · {pace_window_label()}"
    if src == "civil_day_after_empty":
        return "pace clock = calendar day (after bedtime)"
    if src in ("civil_day_fallback", "civil_day_before_wake"):
        return "pace clock = calendar day (no wake yet)"
    if src == "sleep_battery_after_empty":
        return "pace clock = wake window (ended)"
    if src:
        return "pace clock = wake window"
    return ""


# Distance from phase target delta → tone. Near = green; drift either way
# shades amber then red. 200 kcal is daily CICO noise; 600 is a skipped or
# cheat-meal miss; issue #763 extremes (−1500 cut / +1500 bulk) are red.
PHASE_DELTA_GREEN_MAX_KCAL = 200.0
PHASE_DELTA_AMBER_MAX_KCAL = 600.0


def _phase_delta_color(actual_delta: float, target_delta: float) -> str:
    drift = abs(float(actual_delta) - float(target_delta))
    if drift <= PHASE_DELTA_GREEN_MAX_KCAL:
        return "green"
    if drift <= PHASE_DELTA_AMBER_MAX_KCAL:
        return "amber"
    return "red"


def _resolve_phase_target(
    *,
    phase: Optional[str] = None,
    target_delta: Optional[float] = None,
    tdee_kcal: Optional[float] = None,
    applied_calories: Optional[float] = None,
    deficit_kcal: Optional[float] = None,
) -> tuple:
    """Return (canonical_phase, target_delta) or (None, None) if unset."""
    from .phase_barometer import canonical_phase, phase_calorie_target_delta

    raw = str(phase or "").strip()
    if not raw:
        return None, None
    canon = canonical_phase(raw)
    if target_delta is not None:
        try:
            return canon, float(target_delta)
        except (TypeError, ValueError):
            pass
    kpis: Dict[str, Any] = {}
    if deficit_kcal is not None:
        kpis["deficit_kcal"] = deficit_kcal
    elif tdee_kcal is not None and applied_calories is not None:
        try:
            kpis["deficit_kcal"] = float(tdee_kcal) - float(applied_calories)
        except (TypeError, ValueError):
            pass
    tgt = phase_calorie_target_delta(canon, kpis)
    if tgt is None:
        return None, None
    return canon, float(tgt)


# Smallest half-track when the day is still small. 1000 pinned every
# |delta| under ~100 kcal on the center tick. 200 lets in 215 / out 302
# (|delta|=87) fill ~22% of the full track. A day with 0.5×energy ≥ 1000
# still uses that larger scale.
_DELTA_SCALE_FLOOR_KCAL = 200.0


def calorie_in_out_delta(
    *,
    intake: float,
    burned: float,
    scale_kcal: Optional[float] = None,
    phase: Optional[str] = None,
    target_delta: Optional[float] = None,
    tdee_kcal: Optional[float] = None,
    applied_calories: Optional[float] = None,
    deficit_kcal: Optional[float] = None,
) -> Dict[str, Any]:
    """Signed intake − burned for bidirectional bar (midpoint 0).

    Bar *direction* is the sign of delta (left = deficit, right = surplus).
    Bar *color* is phase-aware when ``phase`` is set: green near the phase
    target delta, amber/red as the day drifts off in either direction.
    No phase → legacy sign coloring (deficit red / surplus green).

    bar_pct is 0–100 of half-track toward that side (capped).
    """
    intake = max(0.0, float(intake or 0))
    burned_raw = burned
    try:
        burned_f = float(burned) if burned is not None else None
    except (TypeError, ValueError):
        burned_f = None

    if burned_f is None:
        return {
            "intake": round(intake, 1),
            "burned": None,
            "delta": None,
            "side": "none",
            "color": "muted",
            "bar_pct": 0.0,
            "scale_kcal": float(scale_kcal or _DELTA_SCALE_FLOOR_KCAL),
            "status": "no_burned",
            "summary": "No same-day burned calories yet — delta unavailable.",
            "color_source": "sign",
            "phase": None,
            "target_delta": None,
            "drift_kcal": None,
        }

    burned_f = max(0.0, burned_f)
    delta = intake - burned_f
    # Half-track scale must NOT include |delta| — otherwise large deficits/surpluses
    # all cap at 100% and are not proportionate. Floor + size of day.
    # Floor is 200, not 1000: a 1000 floor painted |delta|≈87 on a partial
    # morning (in 215 / out 302) as ~4% of the full track, flush with the
    # center tick (#885). Days whose 0.5×energy is already ≥1000
    # (−500 → 50%, −1000 → 100%) do not move.
    if scale_kcal is not None and float(scale_kcal) > 0:
        scale = float(scale_kcal)
    else:
        scale = max(_DELTA_SCALE_FLOOR_KCAL, 0.5 * max(intake, burned_f, 1.0))
    scale = max(100.0, scale)
    bar_pct = min(100.0, (abs(delta) / scale) * 100.0)

    if abs(delta) < 1.0:
        side = "equilibrium"
        color = "neutral"
        summary = f"Equilibrium · in {intake:g} · out {burned_f:g}"
    elif delta < 0:
        side = "deficit"
        color = "red"
        # Magnitude only. delta is already negative; "Deficit -87" is a double negative.
        summary = f"Deficit {abs(delta):.0f} kcal · in {intake:g} · out {burned_f:g}"
    else:
        side = "surplus"
        color = "green"
        summary = f"Surplus +{delta:.0f} kcal · in {intake:g} · out {burned_f:g}"

    canon, tgt = _resolve_phase_target(
        phase=phase,
        target_delta=target_delta,
        tdee_kcal=tdee_kcal,
        applied_calories=applied_calories,
        deficit_kcal=deficit_kcal,
    )
    color_source = "sign"
    drift = None
    if tgt is not None:
        color = _phase_delta_color(delta, tgt)
        color_source = "phase"
        drift = round(delta - tgt, 1)

    return {
        "intake": round(intake, 1),
        "burned": round(burned_f, 1),
        "delta": round(delta, 1),
        "side": side,
        "color": color,
        "bar_pct": round(bar_pct, 1),
        "scale_kcal": round(scale, 1),
        "status": "ok",
        "summary": summary,
        "color_source": color_source,
        "phase": canon,
        "target_delta": tgt,
        "drift_kcal": drift,
    }


def build_calorie_bars_payload(
    *,
    today_consumed: Optional[dict] = None,
    targets: Optional[dict] = None,
    sleep_battery: Optional[dict] = None,
    calories_burned_today: Optional[float] = None,
    food_logs: Optional[Sequence[Any]] = None,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    recommended_targets: Optional[dict] = None,
    phase: Optional[str] = None,
    tdee_kcal: Optional[float] = None,
    deficit_kcal: Optional[float] = None,
    sleep_intervals: Optional[Sequence[Any]] = None,
    calories_burned: Optional[Sequence[Any]] = None,
    nutrition_day: Optional[dict] = None,
    daily_sleep: Optional[Sequence[Any]] = None,
    recipe_logs: Optional[Sequence[dict]] = None,
) -> Dict[str, Any]:
    """Compose both bar payloads for the dashboard JSON.

    Every number on the calorie pacing card, Logged today and Today so far
    is the ET calendar day (midnight → now), the same ``in`` as the
    in-vs-out card (approved 2026-12-02, t368u). A 12:30 AM log counts on
    the new date.

    Pace uses ``calendar_day_pace_window`` (fixed 7:00 AM–11:00 PM, clock
    only). ``sleep_battery`` / ``last_wake_at`` / ``empty_at`` never move
    the pace fraction. ``nutrition_day`` stays in the payload as metadata
    only.

    The in-vs-out card is the local civil calendar day (#892). Out is
    the wearable row for that date, including sleep hours already in
    it, not the wake→now share. In is food logged on that same date.
    When ``calories_burned`` is omitted, ``calories_burned_today`` is
    the fallback for callers that only have a single number.

    ``recipe_logs`` are today's FitDash recipe-card logs. Logged today adds
    them onto the calendar-day totals (``add_recipe_logs_to_consumed``); the
    same helper feeds calorie pacing, the Today so far rows and the in-vs-out
    ``in`` here, so there is one intake number everywhere (t371u). ``out``,
    targets and phase are untouched.
    """
    if now is None or tz_name:
        from .timeutil import local_now

        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        from .timeutil import local_tz

        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz(tz_name))

    from .nutrition_day import (
        civil_burn_on,
        compose_civil_today,
        compose_nutrition_today,
        parse_dt,
    )

    bat = sleep_battery or {}
    # Waking-day composition is kept only for metadata and the single-number
    # burned fallback below (in-vs-out math unchanged). Not a Today total.
    composed = compose_nutrition_today(
        now=now,
        tz_name=tz_name,
        sleep_intervals=sleep_intervals,
        sleep_battery=bat,
        daily_sleep=daily_sleep,
        food_logs=food_logs,
        calories_burned=calories_burned,
    )
    nd = nutrition_day if isinstance(nutrition_day, dict) else composed["nutrition_day"]
    caller = today_consumed or {}

    # Meal-slot timing (planner regen) keeps its wake → empty bounds; that is
    # a later Nourish pass. Exposed as ``meal_window`` only — never pace.
    nd_start = parse_dt(nd.get("start")) or parse_dt(bat.get("last_wake_at"))
    bat_empty = parse_dt(bat.get("empty_at"))
    empty_for_meals = None
    if bat_empty is not None and nd_start is not None and bat_empty > nd_start:
        empty_for_meals = bat_empty
    meal_window = eating_window_fraction(
        now=now,
        tz_name=tz_name,
        last_wake_at=nd_start,
        empty_at=empty_for_meals,
        awake_budget_hours=float(bat.get("awake_budget_hours") or 15.0),
    )

    if food_logs is not None:
        # One intake everywhere: calendar-day Health logs + FitDash recipe-card
        # logs through the same helper the Logged today tile uses (t371u).
        from .recipe_store import add_recipe_logs_to_consumed

        civil_today = add_recipe_logs_to_consumed(
            compose_civil_today(food_logs, now=now)["today_consumed"],
            recipe_logs or [],
        )
        civil_logged: Optional[Dict[str, Any]] = civil_today
        used: Dict[str, Any] = civil_today
        _n_logs = int(civil_today.get("food_log_count") or 0) + int(
            civil_today.get("recipe_log_count") or 0
        )
        civil_today["food_log_count"] = _n_logs
        pacing_source = "calendar_day_logs" if _n_logs > 0 else "none"
    else:
        civil_logged = None
        used = caller
        pacing_source = str(caller.get("source") or "caller") if caller else "none"
    civil_macros = civil_day_macros(used)
    targets = targets or {}
    target = float(targets.get("calories") or 0)

    window = calendar_day_pace_window(now=now)
    window_state = str(window.get("state") or "open")
    pace_clock = f"calendar day · {window.get('label')}"
    pacing_consumed = float(civil_macros["calories"])
    macro_intake = dict(civil_macros)
    micro_src = used

    def _micro_consumed(key: str) -> Optional[float]:
        # Calendar-day value or None (omitted) — never another clock's micros.
        return present_micro(micro_src, key)

    frac = float(window["fraction"])
    pacing = calorie_pacing(
        consumed=pacing_consumed,
        target=target,
        window_fraction=frac,
        window_state=window_state,
    )
    pacing["window"] = window
    pacing["window_state"] = window_state
    pacing["clock"] = "calendar_day"
    pacing["intake_source"] = pacing_source
    pacing["window_intake"] = {
        "calories": civil_macros["calories"],
        "protein_g": civil_macros["protein_g"],
        "carbs_g": civil_macros["carbs_g"],
        "fat_g": civil_macros["fat_g"],
        "log_count": int(used.get("food_log_count") or 0),
        "source": pacing_source,
    }
    pacing["food_log_count"] = int(used.get("food_log_count") or 0)
    pacing["civil_day_consumed"] = civil_macros["calories"]
    pacing["civil_day"] = civil_macros
    pacing["nutrition_day"] = nd
    pacing["pace_clock"] = pace_clock

    # Severity band for the main calorie pacing fill (same ladder as macros)
    cal_pace = pace_vs_expected(
        consumed=pacing_consumed,
        target=target,
        window_fraction=frac,
        kind="calories",
        window_state=window_state,
    )
    if window_state == "before":
        # Neutral "start" fill until the window opens (no band judgment).
        pacing["band"] = None
        pacing["color"] = None
        pacing["rel_error"] = None
    else:
        pacing["band"] = cal_pace.get("band")
        pacing["color"] = cal_pace.get("color")
        pacing["rel_error"] = cal_pace.get("rel_error")

    def _pace(consumed_v: float, key: str, kind: str) -> Dict[str, Any]:
        return pace_vs_expected(
            consumed=consumed_v,
            target=float(targets.get(key) or 0),
            window_fraction=frac,
            kind=kind,
            window_state=window_state,
        )

    def _micro(key: str, kind: str) -> Dict[str, Any]:
        return micro_pace_vs_expected(
            consumed=_micro_consumed(key),
            target=_resolved_micro_target(targets, recommended_targets, key),
            window_fraction=frac,
            kind=kind,
            window_state=window_state,
        )

    macro_pace = {
        "calories": cal_pace,
        "protein_g": _pace(macro_intake["protein_g"], "protein_g", "protein"),
        "carbs_g": _pace(macro_intake["carbs_g"], "carbs_g", "carbs"),
        "fat_g": _pace(macro_intake["fat_g"], "fat_g", "fat"),
        "fiber_g": _micro("fiber_g", "fiber"),
        "sugar_g": _micro("sugar_g", "sugar"),
        "sodium_mg": _micro("sodium_mg", "sodium"),
        "window_fraction": round(frac, 4),
        "window_state": window_state,
        "window": window,
        "clock": "calendar_day",
        "intake_source": pacing_source,
        "window_macros": {
            "calories": round(macro_intake["calories"], 1),
            "protein_g": round(macro_intake["protein_g"], 1),
            "carbs_g": round(macro_intake["carbs_g"], 1),
            "fat_g": round(macro_intake["fat_g"], 1),
        },
        "civil_day": civil_macros,
        "pace_clock": pace_clock,
    }
    for mk in ("fiber_g", "sugar_g", "sodium_mg"):
        mv = _micro_consumed(mk)
        if mv is not None:
            macro_pace["window_macros"][mk] = round(mv, 1)

    phase_raw = phase if phase is not None else targets.get("phase")
    applied = targets.get("calories")
    if calories_burned is not None:
        # Series present: missing today is "no row", not the wake share.
        burned_val = civil_burn_on(calories_burned, now=now)
    else:
        burned_val = composed.get("calories_burned_today")
        if burned_val is None:
            burned_val = calories_burned_today
    if civil_logged is not None:
        # Same total as Logged today, calorie pacing and Today so far (t371u).
        delta_intake = float(civil_logged["calories"])
    else:
        delta_intake = pacing_consumed
    delta = calorie_in_out_delta(
        intake=delta_intake,
        burned=burned_val,
        phase=phase_raw,
        tdee_kcal=tdee_kcal,
        applied_calories=applied,
        deficit_kcal=deficit_kcal,
    )
    # Out is the wearable civil-day total, not the intake pace target (#892).
    if delta.get("status") == "ok" and burned_val is not None:
        delta["clock"] = "civil_day"
        delta["summary"] = (
            f"{delta['summary']} · calendar day (midnight–now, includes sleep)"
        )
    return {
        "pacing": pacing,
        "delta": delta,
        "macro_pace": macro_pace,
        "nutrition_day": nd,
        "meal_window": {
            "window_start": meal_window.get("window_start"),
            "window_end": meal_window.get("window_end"),
            "source": meal_window.get("source"),
        },
    }


def apply_phase_aware_delta_color(payload: Optional[dict]) -> dict:
    """Recolor ``calorie_bars.delta`` from the phase barometer (SoT for phase).

    No-op when the barometer is missing/unavailable or phase is unset — the
    bar keeps sign coloring (deficit red / surplus green). Mutates payload.
    """
    data = payload if isinstance(payload, dict) else {}
    bars = data.get("calorie_bars")
    if not isinstance(bars, dict):
        return data
    delta = bars.get("delta")
    if not isinstance(delta, dict) or delta.get("status") != "ok":
        return data
    if delta.get("delta") is None:
        return data
    baro = data.get("phase_barometer")
    if not isinstance(baro, dict) or not baro.get("available"):
        return data
    phase = baro.get("phase")
    if not str(phase or "").strip():
        return data
    kpis = baro.get("kpis") if isinstance(baro.get("kpis"), dict) else {}
    painted = calorie_in_out_delta(
        intake=delta.get("intake") or 0,
        burned=delta.get("burned"),
        scale_kcal=delta.get("scale_kcal"),
        phase=phase,
        deficit_kcal=kpis.get("deficit_kcal"),
        tdee_kcal=kpis.get("tdee_kcal"),
        applied_calories=(_as_applied_calories(kpis)),
    )
    if painted.get("status") != "ok":
        return data
    # Keep the already-computed bar geometry / summary (data layer). Only
    # the judgment fields come from the barometer.
    delta["color"] = painted.get("color")
    delta["color_source"] = painted.get("color_source")
    delta["phase"] = painted.get("phase")
    delta["target_delta"] = painted.get("target_delta")
    delta["drift_kcal"] = painted.get("drift_kcal")
    return data


def _as_applied_calories(kpis: dict) -> Optional[float]:
    applied = kpis.get("applied") if isinstance(kpis.get("applied"), dict) else {}
    cal = applied.get("calories")
    try:
        return float(cal) if cal is not None and cal != "" else None
    except (TypeError, ValueError):
        return None
