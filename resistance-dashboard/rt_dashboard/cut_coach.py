"""Cut-rate coach. Bands come from coach_rules.json.

The fast-yellow edge is the cut band's ``hi``. The strength-trip edge
stays the rules value (0.5). A staged phase calendar changes targets
only when ``enabled`` is true and ``approved_by`` is set.
"""

from __future__ import annotations

import copy
import math
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence

from .coach_steps import (
    adherence_kcal_over,
    cut_band,
    cut_target_band,
    days_between,
    kcal_bump_size,
    kcal_cut_size,
    kcal_floor_per_lb,
    kcal_tolerance,
    load_rules,
    maintenance_band,
    parse_day,
    steps_cfg,
    strength_trip_pct,
    week_monday,
)
from .phase_calendar import (
    _advisory_offset_days,
    calendar_active,
    effective,
    kcal_track,
    last_calendar_step,
    load_calendar,
    phase_bounds,
    pre_draw_reminder,
    resolve_draw_date,
    staged_panel,
    steps_resolution,
    track_active,
)

FAST_LOSS_NOTE = "losing faster than 0.5%/wk, flagged to coach"

# Filled by ``refresh_bands``. Tests read ``BANDS["cut"]``.
BANDS: Dict[str, tuple] = {}


def refresh_bands(rules: Optional[dict] = None) -> Dict[str, tuple]:
    """Rebuild ``BANDS`` from rules. Missing keys use the 0.25–0.5 default."""
    rules = load_rules() if rules is None else rules
    built = {
        "cut": cut_band(rules),
        "cut_target": cut_target_band(rules),
        "maintenance": maintenance_band(rules),
    }
    BANDS.clear()
    BANDS.update(built)
    return BANDS


refresh_bands()


def fast_yellow(rate_pct: Any, hi: Any, *, strength_yellow: bool = False) -> bool:
    """Strength-yellow fires when the loss rate is above the band's hi."""
    if not strength_yellow:
        return False
    try:
        rate = float(rate_pct)
        edge = float(hi)
    except (TypeError, ValueError):
        return False
    return rate > edge


def _counted(weeks: Sequence[Any]) -> List[dict]:
    out = []
    for raw in weeks or []:
        if isinstance(raw, dict) and raw.get("counted", True) is not False:
            out.append(raw)
    return out


def _rate(week: dict) -> Optional[float]:
    try:
        return float(week.get("rate_pct"))
    except (TypeError, ValueError):
        return None


def _negate_rates(weeks: Sequence[Any]) -> List[Any]:
    """Copy weeks with ``rate_pct`` flipped. Gain mode compares -loss."""
    out: List[Any] = []
    for raw in weeks or []:
        if not isinstance(raw, dict):
            out.append(raw)
            continue
        row = dict(raw)
        rate = _rate(row)
        if rate is not None:
            row["rate_pct"] = -rate
        out.append(row)
    return out


def _two(weeks: Sequence[Any]) -> List[dict]:
    return _counted(weeks)[-2:]


def _too_fast(weeks: Sequence[Any], hi: float) -> bool:
    rows = _two(weeks)
    if len(rows) < 2:
        return False
    rates = [_rate(w) for w in rows]
    return all(r is not None and r > hi for r in rates)


def _too_slow(weeks: Sequence[Any], lo: float) -> bool:
    rows = _two(weeks)
    if len(rows) < 2:
        return False
    rates = [_rate(w) for w in rows]
    return all(r is not None and r < lo for r in rates)


def _near_zero(weeks: Sequence[Any], n: int = 3, eps: float = 0.1) -> bool:
    rows = _counted(weeks)[-n:]
    if len(rows) < n:
        return False
    rates = [_rate(w) for w in rows]
    return all(r is not None and abs(r) < eps for r in rates)


def _fmt_pct(n: float) -> str:
    return f"{float(n):.2f}".rstrip("0").rstrip(".")


def _md(iso: Any) -> str:
    day = parse_day(iso)
    if not day:
        return str(iso or "")
    return f"{day.month}/{day.day}"


def _phase_label(phase_id: str, phase: str) -> str:
    if phase_id == "P1" or phase == "cut":
        name = "Gentle cut" if phase_id == "P1" else "Cut"
    else:
        name = "Maintenance"
    return name


def _floor_kcal(state: dict, rules: dict, phase_floor: Optional[int]) -> int:
    per_lb = kcal_floor_per_lb(rules)
    try:
        weight = float(state.get("weight_lbs") or 0)
    except (TypeError, ValueError):
        weight = 0.0
    from_weight = int(round(per_lb * weight)) if weight > 0 else 0
    if phase_floor is not None:
        return max(int(phase_floor), from_weight)
    if state.get("kcal_floor") not in (None, ""):
        try:
            return max(int(state.get("kcal_floor")), from_weight)
        except (TypeError, ValueError):
            pass
    return from_weight


def _position(rate: Optional[float], lo: float, hi: float) -> str:
    if rate is None:
        return "unknown"
    if rate < lo:
        return "below"
    if rate > hi:
        return "above"
    return "inside"


def _week_rates(weeks: Sequence[Any]) -> tuple:
    rows = _counted(weeks)
    if not rows:
        return None, None
    this = _rate(rows[-1])
    last_two = [_rate(w) for w in rows[-2:]]
    last_two = [r for r in last_two if r is not None]
    two = sum(last_two) / len(last_two) if last_two else None
    return this, two


def _adherence(weeks: Sequence[Any], step_target: int) -> Optional[float]:
    rows = _counted(weeks)
    if not rows or step_target <= 0:
        return None
    try:
        avg = float(rows[-1].get("steps_avg"))
    except (TypeError, ValueError):
        return None
    return avg / float(step_target)


def _kcal_avg(weeks: Sequence[Any]) -> Optional[float]:
    rows = _counted(weeks)
    if not rows:
        return None
    try:
        return float(rows[-1].get("kcal_avg"))
    except (TypeError, ValueError):
        return None


def _has_event(events: Sequence[Any], day: str, kind: str) -> bool:
    for raw in events or []:
        if isinstance(raw, dict) and str(raw.get("date") or "")[:10] == day and raw.get("kind") == kind:
            return True
    return False


def _deload_active(deload: Any) -> bool:
    if deload is True:
        return True
    if isinstance(deload, dict):
        return bool(deload.get("active", True))
    return False


def weekly_kcal_mean(
    as_of: Any,
    live_kcal: int,
    *,
    rules: dict,
    booking_date: Any = None,
    labs: Any = None,
) -> int:
    day = parse_day(as_of) or date.today()
    start = week_monday(day)
    active = calendar_active(rules)
    total = 0
    for i in range(7):
        current = start + timedelta(days=i)
        phase = (
            effective(current, rules=rules, booking_date=booking_date, labs=labs)
            if active
            else None
        )
        if phase and phase.get("kcal") is not None:
            total += int(phase["kcal"])
        else:
            total += int(live_kcal)
    return int(round(total / 7.0))


def kcal_indicator_for(
    as_of: Any,
    live_kcal: int,
    *,
    rules: dict,
    phase: Optional[dict] = None,
    booking_date: Any = None,
    labs: Any = None,
    live_phase: Any = None,
) -> dict:
    tol = kcal_tolerance(rules)
    kcal_on = track_active(kcal_track(rules))
    if not kcal_on:
        mean = int(live_kcal)
        phase = None
    else:
        mean = weekly_kcal_mean(
            as_of, live_kcal, rules=rules, booking_date=booking_date, labs=labs
        )
    if phase and phase.get("phase") == "maintenance":
        source = "maintenance"
    elif phase and phase.get("phase_id"):
        source = f"calendar {phase['phase_id']}"
    else:
        from .phase_barometer import coach_rate_mode

        live = live_phase if live_phase not in (None, "") else (phase or {}).get("phase") or "cut"
        source = coach_rate_mode(live, rules)["kcal_label"]
    low = int(mean) - tol
    high = int(mean) + tol
    label = "cut" if source == "cut" else source
    if source == "cut":
        shown = "cut"
    elif phase and phase.get("phase") and phase.get("phase_id"):
        shown = str(phase.get("phase") or "")
    else:
        shown = label
    return {
        "target": int(mean),
        "daily_target": int(phase["kcal"]) if phase and phase.get("kcal") is not None else int(live_kcal),
        "tolerance": tol,
        "low": low,
        "high": high,
        "weekly_mean": int(mean),
        "source": source,
        "phase_label": shown,
        "text": (
            f"Target {int(mean):,} ± {tol} ({low:,}–{high:,}) · {label}"
        ),
    }


def _live_band(state: dict, rules: dict) -> tuple:
    """Scale-tile band for the live phase. Cut is a loss band; bulk is a gain band."""
    from .phase_barometer import coach_rate_mode

    return coach_rate_mode(state.get("phase") or "cut", rules)["band"]


STEP_HIT_LABEL = "Hit the step target"
STEP_BELOW_LABEL = "Below the step target"


def _label_number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _step_label(average: Any, target: Any) -> Optional[str]:
    avg = _label_number(average)
    goal = _label_number(target)
    if avg is None or goal is None or goal <= 0:
        return None
    return STEP_HIT_LABEL if avg >= goal else STEP_BELOW_LABEL


def _gain_label(gain: Optional[float], two_week: Optional[float], lo: float, hi: float) -> Optional[str]:
    """Describe signed weight change (negative = loss) against the gain band."""
    if gain is None:
        return None
    band = f"{_fmt_pct(lo)}–{_fmt_pct(hi)}%/wk gain band"
    if gain < lo:
        if gain < 0:
            return f"losing {-gain:.2f}%/wk, below the {band}"
        if gain == 0:
            return f"no weight change, below the {band}"
        return f"gaining {gain:.2f}%/wk, below the {band}"
    if gain > hi:
        return f"gaining faster than {_fmt_pct(hi)}%/wk, flagged to coach"
    if two_week is not None and two_week > hi:
        return f"two-week average gaining faster than {_fmt_pct(hi)}%/wk, flagged to coach"
    return None


def _is_gain_label(label: str) -> bool:
    return (
        ("gain band" in label and ", below the " in label)
        or label.startswith("gaining faster than ")
        or label.startswith("two-week average gaining faster than ")
    )


def _apply_display_labels(
    card: dict,
    *,
    average_steps: Any,
    target_steps: Any,
    gain: Optional[float],
    two_week: Optional[float],
    lo: float,
    hi: float,
    gain_mode: bool,
) -> None:
    """Set display labels without changing recommendations, targets, or state."""
    labels = card["labels"]
    out = [x for x in labels if x not in (STEP_HIT_LABEL, STEP_BELOW_LABEL)]
    step_label = _step_label(average_steps, target_steps)
    if step_label:
        out.insert(1 if out and out[0] == "Restore deload" else 0, step_label)
    if gain_mode:
        rate_label = _gain_label(gain, two_week, lo, hi)
        out = [x for x in out if not _is_gain_label(x)]
        if rate_label:
            out.append(rate_label)
        notes = card.get("notes") or []
        if any(_is_gain_label(x) for x in notes):
            corrected = [x for x in notes if not _is_gain_label(x)]
            if rate_label:
                corrected.append(rate_label)
            card["notes"] = corrected
    card["labels"] = out


def decide(
    *,
    as_of: Any,
    state: Optional[dict] = None,
    rules: Optional[dict] = None,
    weeks: Optional[Sequence[dict]] = None,
    deload: Any = None,
    booking_date: Any = None,
    labs: Any = None,
    mini_cut: bool = False,
) -> dict:
    """Recommendation for one date. Does not mutate ``state``."""
    rules = copy.deepcopy(load_rules() if rules is None else rules)
    refresh_bands(rules)
    incoming = copy.deepcopy(state or {})
    out_state = copy.deepcopy(incoming)
    day = parse_day(as_of)
    day_s = day.isoformat() if day else str(as_of or "")[:10]
    weeks = list(weeks or incoming.get("weeks") or [])
    cfg = steps_cfg(rules)
    phase = effective(
        day_s, rules=rules, booking_date=booking_date, labs=labs
    )
    active = phase is not None and bool(phase.get("kcal"))
    steps_info = steps_resolution(day_s, rules=rules)
    overrides: Dict[str, Any] = {}
    try:
        from .coaching_targets import load_overrides

        overrides = load_overrides()
    except Exception:
        overrides = {}
    if overrides.get("steps") is not None:
        # Settings replace the calendar number. Deload still applies on top.
        steps_info = {
            "applied": True,
            "past_end": False,
            "step_target": int(overrides["steps"]),
            "carry_step": None,
            "carry_last_up": None,
        }
    live_kcal = int(incoming.get("kcal_target") or 0)
    live_steps = int(incoming.get("step_target") or cfg["default_target"])
    events = list(out_state.get("step_events") or [])
    labels: List[str] = []
    notes: List[str] = []
    action = "none"
    detail = ""
    steps_applied = bool(steps_info.get("applied"))
    scheduled = steps_info.get("step_target")
    past_end = bool(steps_info.get("past_end"))

    from .phase_barometer import coach_rate_mode

    mode = coach_rate_mode(incoming.get("phase") or "cut", rules)
    if active:
        kcal = int(phase["kcal"]) if phase.get("kcal") is not None else live_kcal
        base_steps = int(phase["step_target"]) if phase.get("step_target") is not None else live_steps
        band = tuple(phase["rate_band"]) if phase.get("rate_band") else _live_band(incoming, rules)
        if phase.get("rate_target"):
            target_band = tuple(phase["rate_target"])
        elif mode["direction"] == "loss":
            target_band = cut_target_band(rules)
        else:
            target_band = mode["band"]
        floor = _floor_kcal(incoming, rules, phase.get("floor"))
        auto_steps = False
        if phase.get("rate_band"):
            # A calendar row names its own band, in the loss-percent units
            # the calendar has always used. Do not flip those weeks.
            direction = "loss"
            rate_word = "loss" if float(band[0]) >= 0 and float(band[1]) > 0 else "change"
            metric_weeks = weeks
        else:
            direction = mode["direction"]
            rate_word = mode["rate_word"]
            metric_weeks = _negate_rates(weeks) if direction == "gain" else weeks
    else:
        kcal = live_kcal
        base_steps = live_steps
        band = mode["band"]
        target_band = cut_target_band(rules) if mode["direction"] == "loss" else mode["band"]
        floor = _floor_kcal(incoming, rules, None)
        auto_steps = True
        direction = mode["direction"]
        rate_word = mode["rate_word"]
        metric_weeks = _negate_rates(weeks) if direction == "gain" else weeks
    if steps_applied and scheduled is not None:
        base_steps = int(scheduled)
        if base_steps != live_steps and not _has_event(events, day_s, "calendar"):
            events.append(
                {"date": day_s, "kind": "calendar", "step_target": base_steps}
            )
        if base_steps != live_steps:
            auto_steps = False
    elif past_end and steps_info.get("carry_step") is not None:
        base_steps = int(steps_info["carry_step"])
        last_up = steps_info.get("carry_last_up")
        if not _has_event(events, day_s, "carry"):
            events.append(
                {
                    "date": day_s,
                    "kind": "carry",
                    "step_target": base_steps,
                    "last_step_up_date": last_up,
                }
            )
        if last_up:
            out_state["last_step_up_date"] = last_up
        out_state["auto_steps"] = True
        auto_steps = True

    lo, hi = float(band[0]), float(band[1])
    # Stored rates stay loss-positive so the phase-check chip can say
    # "losing" vs "gaining" from the sign. Comparisons use the phase metric.
    stored_this, stored_two = _week_rates(weeks)
    this_week, two_week = _week_rates(metric_weeks)
    position = _position(this_week, lo, hi)
    trip = strength_trip_pct(rules)
    latest = _counted(metric_weeks)[-1] if _counted(metric_weeks) else {}
    strength_yellow = fast_yellow(
        _rate(latest) if latest else None,
        hi,
        strength_yellow=bool(latest.get("strength_yellow")),
    )
    strength_trip = bool(latest.get("strength_trip")) and (
        _rate(latest) is not None and _rate(latest) > trip
    )

    displayed_steps = base_steps
    if _deload_active(deload):
        displayed_steps = max(cfg["floor"], base_steps - cfg["deload_drop"])
        labels.append("Restore deload")

    adherence_basis = live_steps if not active else base_steps
    adherence = _adherence(weeks, adherence_basis)
    cut_size = kcal_cut_size(rules)
    over = adherence_kcal_over(rules)
    avg = _kcal_avg(weeks)
    p1_hold = active and phase and phase.get("phase_id") == "P1" and phase.get("flags", {}).get("too_slow")

    fast_loss = (
        (this_week is not None and this_week > hi)
        or (two_week is not None and two_week > hi)
    )
    if direction == "gain":
        fast_note = f"gaining faster than {_fmt_pct(hi)}%/wk, flagged to coach"
    else:
        fast_note = FAST_LOSS_NOTE
    if mini_cut and active and phase and phase.get("flags", {}).get("mini_cut_allowed") is False:
        action = "mini_cut_blocked"
        detail = "Mini-cut blocked while the phase calendar is on."
    elif fast_loss or strength_yellow or strength_trip:
        # Past the fast edge is a flag only. It does not change kcal advice.
        if fast_loss or (this_week is not None and this_week > hi):
            labels.append(fast_note)
            notes.append(fast_note)
        detail = fast_note if fast_loss else ""
    elif direction == "gain" and lo > 0 and _too_slow(metric_weeks, lo):
        # A slow (or negative) gain is not a cut. Do not drop kcal or add steps.
        action = "flag_to_grok"
        detail = "Below the gain band: flag to Grok. No change."
    elif lo > 0 and _too_slow(metric_weeks, lo):
        slow_lo = lo
        if p1_hold:
            if _near_zero(weeks):
                action = "accept_recomp"
                detail = "Accept as recomp"
            else:
                action = "hold_targets"
                detail = (
                    f"Below {_fmt_pct(slow_lo)}%/wk: hold {kcal:,} kcal; "
                    "hit the kcal and step targets"
                )
        elif avg is not None and avg > kcal + over:
            action = "hit_target"
            detail = f"Hit current target (avg {avg:.0f} vs {kcal:,} kcal)"
        elif kcal - cut_size < floor:
            action = "steps_plus_1500"
            detail = "Floor hit — step-up path"
            if auto_steps and _step_up_allowed(
                out_state, weeks, day, cfg, adherence, kcal_cut_same_week=False
            ):
                displayed_steps = base_steps + cfg["step_up"]
                if not _has_event(events, day_s, "auto"):
                    events.append(
                        {"date": day_s, "kind": "auto", "step_target": displayed_steps}
                    )
            else:
                action = "steps_plus_1500"
                detail = "Floor hit — step-up path"
                if not auto_steps:
                    action = "hold_targets"
                    detail = (
                        f"Below {_fmt_pct(slow_lo)}%/wk: hold {kcal:,} kcal; "
                        "hit the kcal and step targets"
                    )
        else:
            action = "kcal_minus_150"
            kcal = kcal - cut_size
            detail = f"Cut {cut_size} kcal"

    if action == "steps_plus_1500" and not auto_steps:
        action = "hold_targets"
        displayed_steps = base_steps if not _deload_active(deload) else displayed_steps

    # Calendar off must not rewrite the stored targets. The recommendation
    # can still name a change; the stored step and kcal stay put.
    steps_tracked = steps_applied or past_end
    if not steps_tracked and not active:
        out_state["kcal_target"] = live_kcal
        out_state["step_target"] = live_steps
        out_state["step_events"] = list(incoming.get("step_events") or [])
        events_out: List[dict] = []
    else:
        out_state["kcal_target"] = live_kcal
        out_state["step_target"] = int(base_steps)
        out_state["phase"] = incoming.get("phase") or "cut"
        out_state["step_events"] = events
        events_out = [e for e in events if e not in (incoming.get("step_events") or [])]

    reminder = None
    cal_file = load_calendar(rules)
    if isinstance(cal_file, dict):
        draw_info = resolve_draw_date(
            cal_file,
            rules=rules,
            booking_date=booking_date,
            labs=labs,
            use_store=False,
        )
        reminder = pre_draw_reminder(
            draw_info.get("date"), offset_days=_advisory_offset_days(cal_file)
        )

    pill = _pill(incoming, phase)
    chip = _chip(band, this_week, two_week, position, rate_word)
    indicator = kcal_indicator_for(
        day_s,
        live_kcal if not active else int(phase["kcal"]) if phase and phase.get("kcal") is not None else live_kcal,
        rules=rules,
        phase=phase,
        booking_date=booking_date,
        labs=labs,
        live_phase=incoming.get("phase") or "cut",
    )
    # Indicator uses the weekly mean of the targets in effect, not a
    # one-day bump from a too-fast recommendation.
    card = {
        "as_of": day_s,
        "phase_pill": pill,
        "phase": (phase or {}).get("phase") or incoming.get("phase") or "cut",
        "phase_id": (phase or {}).get("phase_id"),
        "calendar_applied": bool(active),
        "auto_steps": bool(auto_steps) and not active,
        "rate": {
            "band_pct": [lo, hi],
            "target_pct": [float(target_band[0]), float(target_band[1])],
            "direction": direction,
            "this_week": None if stored_this is None else round(stored_this, 3),
            "two_week": None if stored_two is None else round(stored_two, 3),
            "position": position,
        },
        "rate_chip": chip,
        "targets": {
            "kcal_target": int(kcal) if active or action in ("kcal_plus_150", "kcal_minus_150") else live_kcal,
            "step_target": int(displayed_steps if active or action == "steps_plus_1500" else live_steps),
            "kcal_floor": floor,
            "base_step_target": int(base_steps if active else live_steps),
        },
        "kcal_indicator": indicator,
        "recommendation": {"action": action, "detail": detail},
        "labels": labels,
        "notes": notes,
        "step_events": events_out,
        "macros": (phase or {}).get("macros"),
        "flags": (phase or {}).get("flags") or {},
        "mini_cut_allowed": (phase or {}).get("flags", {}).get("mini_cut_allowed", True) if active else True,
        "next_step_up_earliest": _next_step_up(out_state, cfg),
        "staged": staged_panel(rules=rules, booking_date=booking_date, labs=labs),
        "pre_draw_reminder": reminder,
        "state": {
            "kcal_target": out_state.get("kcal_target"),
            "step_target": out_state.get("step_target"),
            "last_step_up_date": out_state.get("last_step_up_date"),
            "step_events": out_state.get("step_events") or [],
            "phase": out_state.get("phase") or incoming.get("phase"),
        },
    }
    # Displayed recommendation kcal must not leak into stored state while off,
    # and the card's live targets stay the stored numbers when the calendar
    # is off even if the recommendation names a cut or a bump.
    card["targets"]["kcal_target"] = live_kcal if not active else int(
        phase.get("kcal") if phase and phase.get("kcal") is not None else live_kcal
    )
    if steps_tracked or _deload_active(deload):
        card["targets"]["step_target"] = int(displayed_steps)
        card["targets"]["base_step_target"] = int(base_steps)
    elif action == "steps_plus_1500" and auto_steps:
        card["targets"]["step_target"] = live_steps
        card["targets"]["base_step_target"] = live_steps
    else:
        card["targets"]["step_target"] = live_steps
        card["targets"]["base_step_target"] = live_steps
    card["steps_applied"] = bool(steps_applied or past_end)
    card["kcal_applied"] = bool(active)
    card["recommendation"]["proposed_kcal"] = int(live_kcal if fast_loss else kcal)
    card["recommendation"]["proposed_steps"] = int(displayed_steps)
    if overrides.get("kcal") is not None:
        card["targets"]["kcal_target"] = int(overrides["kcal"])
        card["state"]["kcal_target"] = int(overrides["kcal"])
    try:
        from .coaching_targets import effective_hydration_ml

        card["targets"]["hydration_ml"] = effective_hydration_ml(rules)
    except Exception:
        pass

    counted_weeks = _counted(weeks)
    _apply_display_labels(
        card,
        average_steps=counted_weeks[-1].get("steps_avg") if counted_weeks else None,
        target_steps=card["targets"]["step_target"],
        gain=this_week,
        two_week=two_week,
        lo=lo,
        hi=hi,
        gain_mode=direction == "gain",
    )
    return card


def _step_up_allowed(
    state: dict,
    weeks: Sequence[Any],
    day: Optional[date],
    cfg: dict,
    adherence: Optional[float],
    *,
    kcal_cut_same_week: bool,
) -> bool:
    if kcal_cut_same_week:
        return False
    if len(_counted(weeks)) < int(cfg["counted_weeks"]):
        return False
    if adherence is None or adherence < float(cfg["adherence_gate"]):
        return False
    gap = days_between(state.get("last_step_up_date"), day)
    if state.get("last_step_up_date") and (gap is None or gap < int(cfg["min_spacing_days"])):
        return False
    return True


def _next_step_up(state: dict, cfg: dict) -> Optional[str]:
    last = parse_day(state.get("last_step_up_date"))
    if not last:
        return None
    return (last + timedelta(days=int(cfg["min_spacing_days"]))).isoformat()


def _pill(state: dict, phase: Optional[dict]) -> str:
    if phase and phase.get("phase_id"):
        name = _phase_label(str(phase.get("phase_id")), str(phase.get("phase") or ""))
        return (
            f"{phase['phase_id']} {name} · {_md(phase.get('start'))}–{_md(phase.get('end'))} (calendar)"
        )
    from .phase_barometer import phase_label

    return f"{phase_label(state.get('phase') or 'cut')} (live)"


def _chip(
    band: tuple,
    this_week: Optional[float],
    two_week: Optional[float],
    position: str,
    rate_word: str = "loss",
) -> str:
    lo, hi = float(band[0]), float(band[1])
    kind = rate_word if rate_word in ("loss", "gain", "change") else (
        "loss" if hi > 0 and lo >= 0 else "change"
    )
    this_s = f"{this_week:.2f}" if this_week is not None else "—"
    two_s = f"{two_week:.2f}" if two_week is not None else "—"
    return (
        f"Band {_fmt_pct(lo)}–{_fmt_pct(hi)}%/wk {kind} · "
        f"this wk {this_s} · 2-wk {two_s} · {position}"
    )


def decision_view(card: dict) -> dict:
    """Applied coach output. The staged panel and the advisory reminder are display-only."""
    skip = {"staged", "pre_draw_reminder"}
    return {k: v for k, v in card.items() if k not in skip}


def build_card(**kwargs) -> dict:
    return decide(**kwargs)


def today_targets(card: dict) -> dict:
    """Targets a Today payload would expose. Calendar-off leaves stored values."""
    targets = card.get("targets") if isinstance(card.get("targets"), dict) else {}
    state = card.get("state") if isinstance(card.get("state"), dict) else {}
    if card.get("calendar_applied"):
        kcal = targets.get("kcal_target")
        steps = targets.get("step_target")
    else:
        kcal = state.get("kcal_target", targets.get("kcal_target"))
        steps = state.get("step_target", targets.get("step_target"))
    return {
        "kcal_target": kcal,
        "step_target": steps,
        "hydration_ml": targets.get("hydration_ml"),
        "calendar_applied": bool(card.get("calendar_applied")),
    }


def coach_card_for_payload(payload: Optional[dict], *, as_of: Any = None) -> dict:
    """Card from a dashboard payload.

    The weekly section stays read-only here. A body-fat phase flip, when the
    median rule is met and auto-flip is on, is applied inside the body-fat
    block through the nutrition target writers.
    """
    data = payload if isinstance(payload, dict) else {}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    day = as_of or meta.get("local_today") or ""
    nut = data.get("nutrition_store") if isinstance(data.get("nutrition_store"), dict) else {}
    targets = nut.get("targets") if isinstance(nut.get("targets"), dict) else {}
    coach = data.get("coach") if isinstance(data.get("coach"), dict) else {}
    nt = coach.get("nutrition_targets") if isinstance(coach.get("nutrition_targets"), dict) else {}
    applied = nt.get("applied") if isinstance(nt.get("applied"), dict) else {}
    kcal = applied.get("calories", targets.get("calories"))
    try:
        kcal_i = int(round(float(kcal))) if kcal not in (None, "") else None
    except (TypeError, ValueError):
        kcal_i = None
    from .guardrails import resolve_phase

    # Same phase the guardrail scale tile uses (barometer, then nutrition
    # targets, else cut). Do not read a second copy off the applied macros.
    phase = resolve_phase(data)
    rules = load_rules()
    cfg = steps_cfg(rules)
    state = {
        "kcal_target": kcal_i if kcal_i is not None else 2000,
        "step_target": cfg["default_target"],
        "phase": phase,
        "step_events": [],
    }
    if kcal_i is None:
        state["kcal_target"] = 2000
    day_s = str(day or "2026-10-28")[:10]
    from . import coach_weekly as cw

    store = cw.load_store()
    try:
        weeks = cw.build_weekly_rows(data, as_of=day_s, store=store)
    except Exception:
        weeks = []
    card = decide(as_of=day_s, state=state, rules=rules, weeks=cw.decision_weeks(weeks))
    apply_weekly(card, weeks, rules=rules, store=store, live_kcal=int(state["kcal_target"]))
    health = data.get("health") if isinstance(data.get("health"), dict) else {}
    logs = health.get("food_logs") or []
    try:
        from .nutrition_micros import build_sat_fat_chip

        card["sat_fat_chip"] = build_sat_fat_chip(logs, as_of=card.get("as_of"), rules=rules)
    except Exception:
        card["sat_fat_chip"] = None
    block = _bf_phase_block(data, day_s, card)
    card["bf_phase"] = block
    report = block.get("phase_report") if isinstance(block, dict) else None
    card["phase_report"] = report if isinstance(report, dict) else None
    card["phase_check"] = _phase_check_block(data, card, block)
    return card


def optional_as_of(query: str) -> Optional[str]:
    """YYYY-MM-DD from ``as_of``, or None when the query omits it."""
    from urllib.parse import parse_qs

    raw = (parse_qs(query or "", keep_blank_values=False).get("as_of") or [None])[0]
    if raw in (None, ""):
        return None
    day = parse_day(raw)
    if day is None:
        raise ValueError("as_of must be YYYY-MM-DD")
    return day.isoformat()


def agent_phase_body(payload: Optional[dict], *, as_of: Any = None) -> dict:
    """Structured phase for ``GET /api/agent/phase`` and MCP ``get_phase``."""
    card = coach_card_for_payload(payload, as_of=as_of)
    report = card.get("phase_report") if isinstance(card.get("phase_report"), dict) else {}
    body = {"ok": True, "as_of": card.get("as_of"), **report}
    if isinstance(card.get("phase_check"), dict):
        body["phase_check"] = card["phase_check"]
    return body


def agent_coach_card_body(payload: Optional[dict], *, as_of: Any = None) -> dict:
    """Coach card plus the same ``phase_report`` object ``get_phase`` returns."""
    card = coach_card_for_payload(payload, as_of=as_of)
    body: Dict[str, Any] = {"ok": True, "coach_card": card}
    report = card.get("phase_report") if isinstance(card.get("phase_report"), dict) else None
    if report is not None:
        body["phase_report"] = report
    return body


def _phase_check_block(data: dict, card: dict, block: Optional[dict]) -> Optional[dict]:
    """Display-only Phase check (FF-4). Reads ``bf_phase``; never writes targets."""
    try:
        from .phase_check import build_phase_check

        return build_phase_check(data, card, block)
    except Exception:
        return None


def _bf_phase_block(data: dict, day_s: str, card: dict) -> Optional[dict]:
    """Body-fat median gate. May auto-apply a phase flip through the target writers."""
    try:
        try:
            from body_fat_phase import bf_phase_for_payload
        except ImportError:
            import sys
            from pathlib import Path

            parent = str(Path(__file__).resolve().parents[1])
            if parent not in sys.path:
                sys.path.insert(0, parent)
            from body_fat_phase import bf_phase_for_payload

        weekly = card.get("weekly") if isinstance(card.get("weekly"), dict) else {}
        tdee_block = weekly.get("tdee") if isinstance(weekly.get("tdee"), dict) else {}
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        return bf_phase_for_payload(
            data,
            as_of=day_s,
            tdee=tdee_block.get("tdee"),
            user_id=str(meta.get("user_id") or ""),
        )
    except Exception:
        return None


def apply_weekly(
    card: dict, weeks: Sequence[dict], *, rules: dict, store: dict, live_kcal: int
) -> dict:
    """Attach the weekly section and enforce the counted-week gate and steps-first rule.

    Fewer than 2 counted weeks: the card says "weekly data building" and makes
    no recommendation. Kcal track off: the only lever is steps, and the
    recommendation never names a kcal or macro change.
    """
    from . import coach_weekly as cw
    from .phase_barometer import coach_rate_mode

    rate = card.get("rate") if isinstance(card.get("rate"), dict) else {}
    mode = coach_rate_mode(card.get("phase") or "cut", rules)
    band = rate.get("band_pct") or list(mode["band"])
    direction = rate.get("direction") or mode["direction"]
    step = today_targets(card).get("step_target") or steps_cfg(rules)["default_target"]
    weekly = cw.weekly_section(
        weeks, as_of=card.get("as_of") or "", band=band, step_target=int(step),
        rules=rules, store=store, direction=direction,
    )
    card["weekly"] = weekly
    # Match labels to the last completed week shown on the card, even if that
    # week was excluded from decisions as noise or incomplete data.
    if weeks and isinstance(card.get("labels"), list):
        current = weeks[-1]
        last_loss = _label_number(current.get("loss_pct"))
        decision = _label_number(weekly["rate"].get("decision_loss_pct_2wk"))
        two = None
        if decision is not None and current.get("counted") and not current.get("noise"):
            two = -decision
        _apply_display_labels(
            card,
            average_steps=current.get("avg_steps") if current.get("steps_used") else None,
            target_steps=(card.get("targets") or {}).get("step_target") or step,
            gain=-last_loss + 0.0 if last_loss is not None else None,
            two_week=two,
            lo=float(band[0]),
            hi=float(band[1]),
            gain_mode=direction == "gain",
        )
    kcal_on = track_active(kcal_track(rules))
    if weekly["status"] != "ready" or not kcal_on:
        adv = weekly["advisory"]
        card["recommendation"] = {
            "action": adv["action"],
            "detail": adv["detail"],
            "lever": adv.get("lever"),
            "proposed_kcal": int(live_kcal),
            "proposed_steps": int(adv["proposed_steps"]),
            "applies_automatically": False,
        }
        if not kcal_on:
            card["macros"] = None
    return card


def persist_weekly(card: Optional[dict]) -> bool:
    """Keep TDEE history (one row per card week). Best effort; read-only hosts skip."""
    try:
        from . import coach_weekly as cw

        weekly = (card or {}).get("weekly") or {}
        week = (weekly.get("week") or {}).get("start")
        store = cw.load_store()
        if cw.record_tdee(store, week, weekly.get("tdee")):
            cw.save_store(store)
            return True
    except Exception:
        return False
    return False


def attach_coach_card(payload: dict, *, as_of: Any = None) -> dict:
    try:
        payload["coach_card"] = coach_card_for_payload(payload, as_of=as_of)
    except Exception:
        payload["coach_card"] = None
    if payload.get("coach_card"):
        persist_weekly(payload["coach_card"])
    return payload
