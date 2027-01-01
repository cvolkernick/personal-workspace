"""Canonical FitDash nutrition day: wake → sleep onset (issue #828).

One function (`resolve_nutrition_day` / `list_nutrition_days`) owns "today"
for every nutrition surface. Civil midnight and the sleep-battery eating
window are not day boundaries.

Rules
=====
* A nutrition day opens at actual wake (end of an overnight sleep session)
  and closes at the next overnight sleep *onset*. Food logged at 1:30 AM
  before that onset belongs to the day that began that morning. Food after
  onset belongs to the new day.
* Naps do not flip the day (same overnight classifier as sleep_quest).
* The eating window (wake → empty_at) is a pacing overlay only. Food
  outside the window still counts toward the current waking day.
* Day id is the viewer-local civil date of the wake that opened the day
  (storage / trends axis). Historical rebucketing is expected.

Backstop (explicit — no silent default)
=======================================
When the athlete is still awake and no overnight sleep onset is recorded:

1. ``wake_plus_20h`` — roll a new day at ``last_wake + 20h``.
2. ``next_logged_wake`` — if a later wake exists with no intervening
   overnight sleep, roll at that wake (takes precedence when earlier).
3. ``missing_sleep_civil`` — no sleep/wake data at all: civil midnight
   of the viewer-local day.

Burn for CICO uses the same day ids. Civil-day burned totals are split
across days by hour overlap. The nominal window is ``[wake, next_wake)``
(~24h of TDEE, including the following sleep) so sleep BMR stays on the
day that just closed. ``burn_domains`` clips each window to the next
span's start. An open in-sleep span leaves that sleep on the previous
day when the previous window already runs through the coming wake.
The windows are a partition: one civil day's burn is counted once.
Intake uses ``[wake, sleep_onset)``.

Today calories-out (#881) is that same row for the current day id. Sleep
hours already inside the domain are in the total. An open waking day is
only the hours since wake: the sleep that ended at that wake stays on
the day that closed, and tonight is not a window until an interval is
logged. ``calories_burned_today`` does not add a second basal term and
does not invent a night. Measured intervals win over daily 7am
approximations (``merge_sleep_interval_sources``); a second calendar
must not move the basal.

In-vs-out (#892) is a different clock. The Today card and the
intake-vs-burned chart use the local civil calendar day: the wearable
row for that date, including sleep hours already inside it. An open day
keeps the cumulative midnight→now total (#886) and is not clipped to
wake→now. ``calories_burned_today`` and ``trends_calories_burned`` stay
the wake-window partition for pacing and other nutrition-day callers.
The card does not add that partition on top of the civil total.

Today cards (2026-12-02, approved t368u)
========================================
The Today tab no longer uses the waking day. Hydration pacing, calorie
pacing, Logged today, Today so far and the meal planner's consumed /
leftovers all use the ET calendar day (midnight → now) via
``compose_civil_today``, the same totals as in-vs-out **in**. This module
stays as the library for historical wake-day partitions and non-Today
callers.
"""

from __future__ import annotations

import bisect
import contextvars
import copy
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .sleep_battery import merge_sleep_interval_sources, normalize_intervals
from .sleep_quest import _is_overnight
from .timeutil import local_now, local_tz

# Explicit backstop when still awake with no sleep onset recorded.
WAKE_BACKSTOP_HOURS = 20.0

SOURCE_SLEEP = "sleep_intervals"
SOURCE_BATTERY_WAKE = "sleep_battery_wake"
SOURCE_BACKSTOP_20H = "wake_plus_20h"
SOURCE_NEXT_WAKE = "next_logged_wake"
SOURCE_MISSING_CIVIL = "missing_sleep_civil"


def parse_dt(value: Any) -> Optional[datetime]:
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


def food_log_as_dict(log: Any) -> Optional[dict]:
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
        "meal_type": getattr(log, "meal_type", None),
        "serving_label": getattr(log, "serving_label", None),
        "source": getattr(log, "source", None),
    }


def food_log_event_time(
    log: Any, *, default_tz: Optional[timezone] = None
) -> Optional[datetime]:
    """Local civil datetime for a food log (date + HH:MM when present).

    Logs without a time stamp are placed at local noon so full-day rows still
    land inside a typical multi-day wake window.
    """
    d = food_log_as_dict(log)
    if not d:
        return None
    day = str(d.get("date") or "")[:10]
    if len(day) < 10:
        return None
    try:
        y, m, dd = int(day[0:4]), int(day[5:7]), int(day[8:10])
    except ValueError:
        return None
    tz = default_tz if default_tz is not None else local_tz()
    hh, mm = 12, 0
    traw = d.get("time")
    if traw:
        ts = str(traw).strip()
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


def _as_local(dt: datetime, tz) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).astimezone(tz)
    return dt.astimezone(tz)


def _day_id(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


@dataclass
class NutritionDaySpan:
    """One wake-to-sleep nutrition day."""

    day_id: str
    start: datetime
    end: datetime
    sleep_onset: Optional[datetime]
    next_wake: Optional[datetime]
    open: bool
    source: str
    backstop: Optional[str] = None
    # Food logged during the sleep that ended at ``start`` (or within
    # PRE_WAKE_GRACE before it) belongs to this day, not to nobody.
    intake_start: Optional[datetime] = None

    def contains(self, dt: datetime) -> bool:
        if dt is None:
            return False
        local = _as_local(dt, self.start.tzinfo)
        return self.start <= local < self.end

    @property
    def intake_from(self) -> datetime:
        if self.intake_start is not None and self.intake_start < self.start:
            return self.intake_start
        return self.start

    def contains_intake(self, dt: datetime) -> bool:
        if dt is None:
            return False
        local = _as_local(dt, self.start.tzinfo)
        return self.intake_from <= local < self.end

    @property
    def burn_end(self) -> datetime:
        """Nominal CICO end: next wake when known, else this day's end.

        Not disjoint by itself. ``burn_domains`` clips these windows so
        spans do not share hours.
        """
        if self.next_wake is not None and self.next_wake > self.start:
            return self.next_wake
        return self.end

    def as_dict(self) -> Dict[str, Any]:
        return {
            "day_id": self.day_id,
            "start": self.start.isoformat(timespec="seconds"),
            "end": self.end.isoformat(timespec="seconds"),
            "sleep_onset": (
                self.sleep_onset.isoformat(timespec="seconds")
                if self.sleep_onset
                else None
            ),
            "next_wake": (
                self.next_wake.isoformat(timespec="seconds")
                if self.next_wake
                else None
            ),
            "intake_start": self.intake_from.isoformat(timespec="seconds"),
            "open": self.open,
            "source": self.source,
            "backstop": self.backstop,
            "clock": "waking_day",
            "wake_backstop_hours": WAKE_BACKSTOP_HOURS,
            "note": (
                "Nutrition day is wake → overnight sleep onset. "
                "Eating window is pacing only. "
                "Awake with no sleep recorded rolls at wake+20h "
                "or the next logged wake; no sleep data uses civil midnight."
            ),
        }


def _overnight_sessions(
    intervals: Sequence[dict], now: datetime
) -> List[Tuple[datetime, datetime]]:
    """Overnight (start, end) pairs. End may be in the future if currently sleeping."""
    tz = now.tzinfo
    out: List[Tuple[datetime, datetime]] = []
    for row in normalize_intervals(list(intervals or [])):
        st = parse_dt(row.get("start"))
        en = parse_dt(row.get("end"))
        if not st or not en or en <= st:
            continue
        st_l = _as_local(st, tz)
        en_l = _as_local(en, tz)
        hours = (en_l - st_l).total_seconds() / 3600.0
        if hours <= 0:
            continue
        if not _is_overnight(st_l, en_l, hours):
            continue
        if st_l > now:
            continue
        out.append((st_l, en_l))
    out.sort(key=lambda pair: pair[0])
    return out


def _append_day(
    days: List[NutritionDaySpan],
    *,
    start: datetime,
    end: datetime,
    sleep_onset: Optional[datetime],
    next_wake: Optional[datetime],
    open: bool,
    source: str,
    backstop: Optional[str] = None,
) -> None:
    if end <= start:
        return
    days.append(
        NutritionDaySpan(
            day_id=_day_id(start),
            start=start,
            end=end,
            sleep_onset=sleep_onset,
            next_wake=next_wake,
            open=open,
            source=source,
            backstop=backstop,
        )
    )


def _open_end(now: datetime, start: datetime) -> datetime:
    """Exclusive end that still contains ``now``."""
    end = now + timedelta(microseconds=1)
    if end <= start:
        return start + timedelta(seconds=1)
    return end


def _fill_open_from_wake(
    days: List[NutritionDaySpan],
    *,
    wake: datetime,
    now: datetime,
    source: str,
) -> None:
    """Open [wake, now] with 20h backstop rolls if still awake."""
    cap = wake + timedelta(hours=WAKE_BACKSTOP_HOURS)
    if now <= cap:
        _append_day(
            days,
            start=wake,
            end=_open_end(now, wake),
            sleep_onset=None,
            next_wake=None,
            open=True,
            source=source,
            backstop=None,
        )
        return
    _append_day(
        days,
        start=wake,
        end=cap,
        sleep_onset=cap,
        next_wake=cap,
        open=False,
        source=source,
        backstop=SOURCE_BACKSTOP_20H,
    )
    cursor = cap
    while cursor <= now:
        nxt_cap = cursor + timedelta(hours=WAKE_BACKSTOP_HOURS)
        if now <= nxt_cap:
            _append_day(
                days,
                start=cursor,
                end=_open_end(now, cursor),
                sleep_onset=None,
                next_wake=None,
                open=True,
                source=SOURCE_BACKSTOP_20H,
                backstop=SOURCE_BACKSTOP_20H,
            )
            return
        _append_day(
            days,
            start=cursor,
            end=nxt_cap,
            sleep_onset=nxt_cap,
            next_wake=nxt_cap,
            open=False,
            source=SOURCE_BACKSTOP_20H,
            backstop=SOURCE_BACKSTOP_20H,
        )
        cursor = nxt_cap


def _merged_sleep_intervals(
    sleep_intervals: Optional[Sequence[dict]],
    daily_sleep: Optional[Sequence[Any]],
    now: datetime,
) -> List[dict]:
    """Timed intervals, plus a daily fill only when that feed is lagging.

    Blindly concatenating every 7am approximation invents a second night
    on top of a measured interval and moves sleep basal onto the wrong
    day. The battery already refuses that; Today uses the same merge.
    """
    try:
        merged, _source = merge_sleep_interval_sources(
            sleep_intervals, daily_sleep, now=now
        )
    except Exception:
        return normalize_intervals(list(sleep_intervals or []))
    return merged


PRE_WAKE_GRACE = timedelta(minutes=60)


def _attach_intake_starts(
    days: List[NutritionDaySpan], nights: Sequence[Tuple[datetime, datetime]]
) -> None:
    """Give each wake-started day the food logged in the sleep gap before it.

    Days run wake → next overnight onset, so [onset, wake) belonged to no
    day and food logged there (e.g. breakfast logged a few minutes before
    the tracker's wake time) silently vanished. Assign it to the new day:
    anything in the preceding sleep, or within PRE_WAKE_GRACE of wake,
    never reaching back into the previous day's span.
    """
    onset_by_wake = {wake: onset for onset, wake in nights}
    prev_end: Optional[datetime] = None
    for span in days:
        onset = onset_by_wake.get(span.start)
        if onset is not None:
            back = min(onset, span.start - PRE_WAKE_GRACE)
            if prev_end is not None and back < prev_end:
                back = prev_end
            if back < span.start:
                span.intake_start = back
        prev_end = span.end


def list_nutrition_days(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    sleep_intervals: Optional[Sequence[dict]] = None,
    sleep_battery: Optional[dict] = None,
    daily_sleep: Optional[Sequence[Any]] = None,
) -> List[NutritionDaySpan]:
    """All nutrition days from sleep evidence up to ``now`` (inclusive current)."""
    if now is None or tz_name:
        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz(tz_name))
    tz = now.tzinfo

    nights = _overnight_sessions(
        _merged_sleep_intervals(sleep_intervals, daily_sleep, now), now
    )
    days: List[NutritionDaySpan] = []

    if nights:
        for i, (onset, wake) in enumerate(nights):
            next_pair = nights[i + 1] if i + 1 < len(nights) else None
            if wake > now:
                if onset <= now:
                    # Currently in this overnight sleep: new day opened at onset.
                    _append_day(
                        days,
                        start=onset,
                        end=_open_end(now, onset),
                        sleep_onset=None,
                        next_wake=wake,
                        open=True,
                        source=SOURCE_SLEEP,
                    )
                continue
            if next_pair is None:
                _fill_open_from_wake(days, wake=wake, now=now, source=SOURCE_SLEEP)
            else:
                next_onset, next_wake = next_pair
                close_at = next_onset
                backstop = None
                src = SOURCE_SLEEP
                cap = wake + timedelta(hours=WAKE_BACKSTOP_HOURS)
                if next_onset > cap and (next_wake - wake).total_seconds() / 3600.0 > WAKE_BACKSTOP_HOURS:
                    # Gap: no overnight between wakes — roll at next wake if
                    # sooner than 20h, else 20h then remainder until next onset.
                    close_at = min(next_wake, cap) if next_wake <= cap else cap
                    if next_wake <= cap:
                        close_at = next_wake
                        backstop = SOURCE_NEXT_WAKE
                        src = SOURCE_NEXT_WAKE
                    else:
                        close_at = cap
                        backstop = SOURCE_BACKSTOP_20H
                _append_day(
                    days,
                    start=wake,
                    end=close_at,
                    sleep_onset=next_onset if close_at == next_onset else close_at,
                    next_wake=next_wake,
                    open=False,
                    source=src,
                    backstop=backstop,
                )
                if close_at < next_onset and close_at == cap:
                    # Synthetic days in the gap until next overnight onset.
                    cursor = cap
                    while cursor < next_onset:
                        nxt = min(next_onset, cursor + timedelta(hours=WAKE_BACKSTOP_HOURS))
                        _append_day(
                            days,
                            start=cursor,
                            end=nxt,
                            sleep_onset=next_onset if nxt == next_onset else nxt,
                            next_wake=next_wake,
                            open=False,
                            source=SOURCE_BACKSTOP_20H,
                            backstop=SOURCE_BACKSTOP_20H,
                        )
                        cursor = nxt
        if days:
            _attach_intake_starts(days, nights)
            return days

    bat = sleep_battery if isinstance(sleep_battery, dict) else {}
    wake = parse_dt(bat.get("last_wake_at"))
    if wake is not None:
        wake_l = _as_local(wake, tz)
        if wake_l <= now:
            _fill_open_from_wake(
                days, wake=wake_l, now=now, source=SOURCE_BATTERY_WAKE
            )
            if days:
                return days

    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = now if now > start else start + timedelta(seconds=1)
    _append_day(
        days,
        start=start,
        end=end,
        sleep_onset=None,
        next_wake=None,
        open=True,
        source=SOURCE_MISSING_CIVIL,
        backstop=SOURCE_MISSING_CIVIL,
    )
    return days


def resolve_nutrition_day(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    sleep_intervals: Optional[Sequence[dict]] = None,
    sleep_battery: Optional[dict] = None,
    daily_sleep: Optional[Sequence[Any]] = None,
) -> NutritionDaySpan:
    """The nutrition day that contains ``now``."""
    if now is None or tz_name:
        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc).astimezone(local_tz(tz_name))
    days = list_nutrition_days(
        now=now,
        tz_name=tz_name,
        sleep_intervals=sleep_intervals,
        sleep_battery=sleep_battery,
        daily_sleep=daily_sleep,
    )
    for span in reversed(days):
        if span.contains(now) or (span.open and span.start <= now):
            return span
    if days:
        return days[-1]
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return NutritionDaySpan(
        day_id=_day_id(start),
        start=start,
        end=now if now > start else start + timedelta(seconds=1),
        sleep_onset=None,
        next_wake=None,
        open=True,
        source=SOURCE_MISSING_CIVIL,
        backstop=SOURCE_MISSING_CIVIL,
    )


def assign_event_day(
    event_at: Any, days: Sequence[NutritionDaySpan]
) -> Optional[NutritionDaySpan]:
    dt = parse_dt(event_at) if not isinstance(event_at, datetime) else event_at
    if dt is None:
        return None
    for span in days:
        if span.contains(dt):
            return span
    return None


class PreparedFoodLogs:
    """Food logs converted and parsed once, sorted by local event time.

    ``items`` holds ``(event_dt, input_index, as_dict, was_dict)``. Spans read
    their slice with bisect instead of re-parsing every log per span.
    """

    __slots__ = ("tz", "items", "times")

    def __init__(self, food_logs: Optional[Sequence[Any]], tz: Any):
        self.tz = tz
        items: List[Tuple[datetime, int, dict, bool]] = []
        for idx, log in enumerate(food_logs or []):
            d = food_log_as_dict(log)
            if not d:
                continue
            dt = food_log_event_time(d, default_tz=tz)
            if dt is None:
                continue
            items.append((dt.astimezone(tz), idx, d, isinstance(log, dict)))
        items.sort(key=lambda t: (t[0], t[1]))
        self.items = items
        self.times = [t[0] for t in items]

    def window(self, lo: datetime, hi: datetime) -> List[Tuple[datetime, int, dict, bool]]:
        """Items with lo <= dt < hi, in original input order."""
        if hi <= lo:
            return []
        a = bisect.bisect_left(self.times, lo)
        b = bisect.bisect_left(self.times, hi)
        got = self.items[a:b]
        got.sort(key=lambda t: t[1])
        return got


def prepare_food_logs(
    food_logs: Any, tz: Any
) -> PreparedFoodLogs:
    if isinstance(food_logs, PreparedFoodLogs) and food_logs.tz == tz:
        return food_logs
    if isinstance(food_logs, PreparedFoodLogs):
        food_logs = [t[2] for t in sorted(food_logs.items, key=lambda t: t[1])]
    return PreparedFoodLogs(food_logs, tz)


def _row_copy(d: dict, was_dict: bool) -> dict:
    # Dict inputs were returned as-is before; dataclass inputs got a fresh
    # to_dict() per call. Keep both contracts.
    return d if was_dict else copy.deepcopy(d)


def sum_intake_for_span(
    food_logs: Any,
    span: NutritionDaySpan,
    *,
    now: Optional[datetime] = None,
    with_rows: bool = True,
) -> Dict[str, Any]:
    """Sum macros for logs with event time in [span.start, span.end).

    Includes food outside the eating window. cutoff = min(now, span.end)
    so future-dated logs past now are excluded on an open day.
    ``food_logs`` may be a ``PreparedFoodLogs`` (parsed once per build).
    """
    clock = now if now is not None else span.end
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=span.start.tzinfo)
    else:
        clock = clock.astimezone(span.start.tzinfo)
    cutoff = min(clock, span.end)
    totals = {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0}
    count = 0
    nutrient_maps: List[Any] = []
    rows: List[dict] = []
    prepared = prepare_food_logs(food_logs, span.start.tzinfo)
    for _dt, _idx, d, was_dict in prepared.window(span.intake_from, cutoff):
        try:
            totals["calories"] += float(d.get("calories") or 0)
            totals["protein_g"] += float(d.get("protein_g") or 0)
            totals["carbs_g"] += float(d.get("carbs_g") or 0)
            totals["fat_g"] += float(d.get("fat_g") or 0)
            count += 1
            nutrient_maps.append(d.get("nutrients"))
            if with_rows:
                rows.append(_row_copy(d, was_dict))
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
        "source": "waking_day_logs" if count else "none",
        "date": span.day_id,
        "window_start": span.start.isoformat(timespec="seconds"),
        "window_end": span.end.isoformat(timespec="seconds"),
        "cutoff": cutoff.isoformat(timespec="seconds"),
        "food_log_count": count,
    }
    if micros:
        out["micros"] = micros
    from .nutrition_micros import day_micro_status

    status = day_micro_status(nutrient_maps)
    for key in ("fiber_g", "sugar_g", "fiber_partial", "sugar_partial"):
        out[key] = status.get(key)
    out["logs"] = rows
    return out


def food_logs_for_span(
    food_logs: Any, span: NutritionDaySpan
) -> List[dict]:
    prepared = prepare_food_logs(food_logs, span.start.tzinfo)
    return [
        _row_copy(d, was_dict)
        for _dt, _idx, d, was_dict in prepared.window(span.intake_from, span.end)
    ]


def _overlap_hours(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    lo = max(a0, b0)
    hi = min(a1, b1)
    if hi <= lo:
        return 0.0
    return (hi - lo).total_seconds() / 3600.0


def bucket_intake_by_nutrition_day(
    food_logs: Optional[Sequence[Any]],
    days: Sequence[NutritionDaySpan],
    *,
    nutrition_rollups: Optional[Sequence[Any]] = None,
) -> List[Dict[str, Any]]:
    """Trends intake series keyed by nutrition day_id.

    Timed logs win. A civil rollup fills a day_id only when that day has
    no timed logs (cannot rebucket a midnight-midnight total).
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    tz0 = days[0].start.tzinfo if days else None
    prepared = prepare_food_logs(food_logs, tz0) if days else food_logs
    for span in days:
        got = sum_intake_for_span(prepared, span, now=span.end, with_rows=False)
        by_id[span.day_id] = {
            "date": span.day_id,
            "calories": got["calories"] if got["log_count"] else None,
            "protein_g": got["protein_g"] if got["log_count"] else None,
            "carbs_g": got["carbs_g"] if got["log_count"] else None,
            "fat_g": got["fat_g"] if got["log_count"] else None,
            "source": got["source"],
            "food_log_count": got["log_count"],
        }
        if got.get("micros"):
            by_id[span.day_id]["micros"] = got["micros"]
    if nutrition_rollups:
        for row in nutrition_rollups:
            if hasattr(row, "to_dict"):
                d = row.to_dict()
            elif isinstance(row, dict):
                d = row
            else:
                d = {
                    "date": getattr(row, "date", None),
                    "calories": getattr(row, "calories", None),
                    "protein_g": getattr(row, "protein_g", None),
                    "carbs_g": getattr(row, "carbs_g", None),
                    "fat_g": getattr(row, "fat_g", None),
                    "source": getattr(row, "source", None),
                }
            day = str(d.get("date") or "")[:10]
            if len(day) < 10:
                continue
            slot = by_id.get(day)
            if slot is None:
                by_id[day] = {
                    "date": day,
                    "calories": d.get("calories"),
                    "protein_g": d.get("protein_g"),
                    "carbs_g": d.get("carbs_g"),
                    "fat_g": d.get("fat_g"),
                    "source": d.get("source") or "daily_rollup",
                    "food_log_count": 0,
                }
                continue
            if int(slot.get("food_log_count") or 0) > 0:
                continue
            if slot.get("calories") is None and d.get("calories") is not None:
                slot["calories"] = d.get("calories")
                slot["protein_g"] = d.get("protein_g")
                slot["carbs_g"] = d.get("carbs_g")
                slot["fat_g"] = d.get("fat_g")
                slot["source"] = d.get("source") or "daily_rollup"
    return [by_id[k] for k in sorted(by_id.keys())]


def _is_open_in_sleep(span: NutritionDaySpan) -> bool:
    """New day opened at overnight onset; that sleep has not ended yet."""
    return bool(
        span.open
        and span.source == SOURCE_SLEEP
        and span.sleep_onset is None
        and span.next_wake is not None
        and span.next_wake > span.start
    )


def burn_domains(
    days: Sequence[NutritionDaySpan],
) -> List[Tuple[datetime, datetime]]:
    """Disjoint half-open burn intervals, one per span, in input order.

    Nominal window is ``[start, burn_end)`` (through the next wake) so
    sleep BMR stays on the day that just closed. Windows are then cut:

    * A later span that is not an open in-sleep span clips this window
      at its start. Sleep-gap synthetics no longer nest inside the real
      span's ``next_wake``.
    * An open in-sleep span yields when the previous window already runs
      through the coming wake, and its interval is empty. With no previous
      window covering that wake, it keeps ``[start, burn_end)`` so the
      hours are not dropped.

    Computed at request time. Stored civil-day burn rows are not rewritten.
    """
    spans = list(days)
    n = len(spans)
    if n == 0:
        return []
    order = sorted(range(n), key=lambda i: (spans[i].start, i))
    placed: List[Optional[Tuple[datetime, datetime]]] = [None] * n
    prev_end: Optional[datetime] = None
    for pos, idx in enumerate(order):
        span = spans[idx]
        nxt = spans[order[pos + 1]] if pos + 1 < n else None
        if (
            _is_open_in_sleep(span)
            and prev_end is not None
            and span.next_wake is not None
            and prev_end >= span.next_wake
        ):
            wake = span.next_wake
            placed[idx] = (wake, wake)
            continue
        end = span.burn_end
        if end < span.start:
            end = span.start
        if nxt is not None and not _is_open_in_sleep(nxt) and nxt.start < end:
            end = nxt.start
        if end < span.start:
            end = span.start
        placed[idx] = (span.start, end)
        prev_end = end
    return [
        placed[i] if placed[i] is not None else (spans[i].start, spans[i].start)
        for i in range(n)
    ]


def _civil_burn_window(
    start: datetime,
    now: Optional[datetime],
) -> Tuple[datetime, float]:
    """Return ``(window_end, hour_divisor)`` for one civil burn row.

    A finished day is ``[midnight, midnight+24h)`` split by 24. The civil
    date that contains ``now`` is still cumulative midnight→now, so the
    same divisor would park kcal on hours that have not happened (#886).
    That row uses ``[midnight, now)`` and the elapsed hour count. Dates
    before or after ``now`` stay on /24.
    """
    full_end = start + timedelta(hours=24)
    if now is None or start.tzinfo is None:
        return full_end, 24.0
    if now.tzinfo is None:
        now_local = now.replace(tzinfo=start.tzinfo)
    else:
        now_local = now.astimezone(start.tzinfo)
    if start < now_local < full_end:
        elapsed = (now_local - start).total_seconds() / 3600.0
        if elapsed > 0:
            return now_local, elapsed
    return full_end, 24.0


def bucket_burn_by_nutrition_day(
    burned: Optional[Sequence[Any]],
    days: Sequence[NutritionDaySpan],
    *,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Split civil-day burned kcal onto nutrition days by hour overlap.

    Domains come from ``burn_domains`` and do not overlap, so the fractions
    of one civil day sum to the share of that day the spans cover. Sleep
    BMR stays on the day that closed at that night's onset. One row per
    nutrition day id: shared ids are already summed in the accumulator.

    Completed civil days divide by 24. The in-progress civil day divides
    by hours since local midnight so today's wearable total is not left
    on future hours (#886). Callers that omit ``now`` keep the /24 split.
    """
    if not days:
        return []
    tz = days[0].start.tzinfo
    civil: List[Tuple[datetime, datetime, float, str, float]] = []
    for row in burned or []:
        if hasattr(row, "to_dict"):
            d = row.to_dict()
        elif isinstance(row, dict):
            d = row
        else:
            d = {
                "date": getattr(row, "date", None),
                "calories": getattr(row, "calories", None),
                "source": getattr(row, "source", None),
            }
        day = str(d.get("date") or "")[:10]
        if len(day) < 10:
            continue
        try:
            y, m, dd = int(day[0:4]), int(day[5:7]), int(day[8:10])
            start = datetime(y, m, dd, 0, 0, 0, tzinfo=tz)
        except ValueError:
            continue
        try:
            kcal = float(d.get("calories") or 0)
        except (TypeError, ValueError):
            continue
        window_end, divisor = _civil_burn_window(start, now if tz is not None else None)
        civil.append(
            (
                start,
                window_end,
                kcal,
                str(d.get("source") or "google_health"),
                divisor,
            )
        )
    domains = burn_domains(days)
    acc: Dict[str, float] = {span.day_id: 0.0 for span in days}
    hit: Dict[str, bool] = {span.day_id: False for span in days}
    for c0, c1, kcal, _src, divisor in civil:
        if divisor <= 0:
            continue
        for span, (d0, d1) in zip(days, domains):
            hours = _overlap_hours(c0, c1, d0, d1)
            if hours <= 0:
                continue
            acc[span.day_id] += kcal * (hours / divisor)
            hit[span.day_id] = True
    # One row per day id. The accumulator already summed disjoint spans.
    # Emitting once per span and adding again double-counts a shared id.
    return [
        {
            "date": day_id,
            "calories": round(acc[day_id], 1),
            "source": "waking_day_split",
        }
        for day_id in sorted(acc)
        if hit.get(day_id)
    ]


def _clock(now: Optional[datetime], tz_name: Optional[str]) -> datetime:
    """Same localization rule as ``compose_nutrition_today``.

    A named zone or a missing clock folds into viewer / dashboard TZ.
    An aware clock with no zone name stays on that clock.
    """
    if now is None or tz_name:
        return local_now(tz_name, now=now)
    if now.tzinfo is None:
        return local_now(tz_name, now=now)
    return now


def _series_row_dict(row: Any) -> Optional[dict]:
    if hasattr(row, "to_dict"):
        d = row.to_dict()
        return d if isinstance(d, dict) else None
    if isinstance(row, dict):
        return row
    date = getattr(row, "date", None)
    if not date:
        return None
    return {
        "date": date,
        "calories": getattr(row, "calories", None),
        "protein_g": getattr(row, "protein_g", None),
        "carbs_g": getattr(row, "carbs_g", None),
        "fat_g": getattr(row, "fat_g", None),
        "source": getattr(row, "source", None),
    }


def _civil_midnight(day: str, tz) -> Optional[datetime]:
    text = str(day or "")[:10]
    if len(text) < 10:
        return None
    try:
        y, m, dd = int(text[0:4]), int(text[5:7]), int(text[8:10])
        return datetime(y, m, dd, 0, 0, 0, tzinfo=tz)
    except ValueError:
        return None


def civil_burn_series(
    burned: Optional[Sequence[Any]],
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Wearable civil burn rows. Not wake-rebucketed (#892).

    A finished date keeps its row total. The civil date that contains
    ``now`` keeps the cumulative midnight→now total already on that row
    (#886). Future dates are omitted. Rows for one date are summed once.
    """
    clock = _clock(now, tz_name)
    tz = clock.tzinfo
    acc: Dict[str, Dict[str, Any]] = {}
    for row in burned or []:
        d = _series_row_dict(row)
        if not d:
            continue
        start = _civil_midnight(d.get("date"), tz)
        if start is None or start > clock:
            continue
        raw = d.get("calories")
        if raw is None or raw == "":
            continue
        try:
            kcal = float(raw)
        except (TypeError, ValueError):
            continue
        day = start.strftime("%Y-%m-%d")
        slot = acc.get(day)
        if slot is None:
            acc[day] = {
                "date": day,
                "calories": kcal,
                "source": str(d.get("source") or "google_health"),
            }
        else:
            slot["calories"] += kcal
    today = clock.strftime("%Y-%m-%d")
    out = []
    for day in sorted(acc):
        row = {
            "date": day,
            "calories": round(float(acc[day]["calories"]), 1),
            "source": acc[day]["source"],
        }
        if day == today:
            # Midnight → now only. Charts must not pair it as a full day.
            row["partial"] = True
        out.append(row)
    return out


def civil_burn_on(
    burned: Optional[Sequence[Any]],
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> Optional[float]:
    """Kcal on the civil date of ``now``, or None when that row is absent.

    Does not clip to wake→now and does not borrow another date's row.
    """
    clock = _clock(now, tz_name)
    day = clock.strftime("%Y-%m-%d")
    for row in civil_burn_series(burned, now=clock):
        if row.get("date") == day:
            try:
                return float(row["calories"])
            except (TypeError, ValueError):
                return None
    return None


def sum_intake_for_civil_day(
    food_logs: Optional[Sequence[Any]],
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Macros for logs whose event time is in ``[local midnight, now)``.

    A meal after midnight belongs to that civil date, including when the
    nutrition day that opened yesterday is still open.
    """
    clock = _clock(now, tz_name)
    tz = clock.tzinfo
    start = clock.replace(hour=0, minute=0, second=0, microsecond=0)
    totals = {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0}
    count = 0
    for log in food_logs or []:
        dt = food_log_event_time(log, default_tz=tz)
        if dt is None:
            continue
        dt = dt.astimezone(tz)
        if dt < start or dt >= clock:
            continue
        d = food_log_as_dict(log) or {}
        try:
            totals["calories"] += float(d.get("calories") or 0)
            totals["protein_g"] += float(d.get("protein_g") or 0)
            totals["carbs_g"] += float(d.get("carbs_g") or 0)
            totals["fat_g"] += float(d.get("fat_g") or 0)
            count += 1
        except (TypeError, ValueError):
            continue
    return {
        "calories": round(totals["calories"], 1),
        "protein_g": round(totals["protein_g"], 1),
        "carbs_g": round(totals["carbs_g"], 1),
        "fat_g": round(totals["fat_g"], 1),
        "log_count": count,
        "food_log_count": count,
        "source": "civil_day_logs" if count else "none",
        "date": start.strftime("%Y-%m-%d"),
    }


def compose_civil_today(
    food_logs: Optional[Sequence[Any]],
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Today-card intake on the ET calendar day (midnight → now).

    Totals come from ``sum_intake_for_civil_day`` — the same function the
    calories-in-vs-out card uses for **in** — so Logged today, Today so far,
    calorie pacing, the meal planner and in-vs-out can never disagree.
    Rows / micros use the identical ``[local midnight, now)`` filter.
    A 12:30 AM log belongs to the new date, not to yesterday's wake.
    """
    from .nutrition_micros import micros_from_nutrients

    clock = _clock(now, tz_name)
    tz = clock.tzinfo
    start = clock.replace(hour=0, minute=0, second=0, microsecond=0)
    totals = sum_intake_for_civil_day(food_logs, now=clock)
    rows: List[dict] = []
    nutrient_maps: List[Any] = []
    for log in food_logs or []:
        dt = food_log_event_time(log, default_tz=tz)
        if dt is None:
            continue
        dt = dt.astimezone(tz)
        if dt < start or dt >= clock:
            continue
        d = food_log_as_dict(log)
        if not d:
            continue
        nutrient_maps.append(d.get("nutrients"))
        row = dict(d) if isinstance(log, dict) else copy.deepcopy(d)
        if not row.get("micros"):
            row_micros = micros_from_nutrients(row.get("nutrients"))
            if row_micros:
                row["micros"] = row_micros
        rows.append(row)
    from .nutrition_micros import sum_micros

    micros = sum_micros(nutrient_maps) if rows else {}
    consumed: Dict[str, Any] = {
        "calories": totals["calories"],
        "protein_g": totals["protein_g"],
        "carbs_g": totals["carbs_g"],
        "fat_g": totals["fat_g"],
        "date": totals["date"],
        "source": totals["source"],
        "food_log_count": int(totals["food_log_count"] or 0),
        "clock": "calendar_day",
        "window_start": start.isoformat(timespec="seconds"),
        "cutoff": clock.isoformat(timespec="seconds"),
    }
    if micros:
        consumed["micros"] = micros
    from .nutrition_micros import day_micro_status

    status = day_micro_status(nutrient_maps)
    for key in ("fiber_g", "sugar_g", "fiber_partial", "sugar_partial"):
        consumed[key] = status.get(key)
    return {
        "date": totals["date"],
        "today_consumed": consumed,
        "food_logs_today": rows,
    }


FOOD_LOG_INFLATION_RATIO = 1.10


def flag_inflated_day(slot: Dict[str, Any], rollup: Optional[Dict[str, Any]]) -> bool:
    """Food-log sum > 110% of Google's daily total → trust Google's total.

    Keeps the log sum on ``food_log_calories`` and sets ``inflated``. Fixes
    edited entries counted twice (Sep 30: 1 bowl + 5 cup = +6,500 kcal).
    """
    if not rollup:
        return False
    try:
        logs = float(slot.get("calories") or 0)
        google = float(rollup.get("calories"))
    except (TypeError, ValueError):
        return False
    if google <= 0 or logs <= google * FOOD_LOG_INFLATION_RATIO:
        return False
    slot["inflated"] = True
    slot["food_log_calories"] = round(logs, 1)
    slot["google_calories"] = round(google, 1)
    slot["calories"] = round(google, 1)
    for key in ("protein_g", "carbs_g", "fat_g"):
        if rollup.get(key) is not None:
            slot[key] = rollup.get(key)
    slot["source"] = "daily_rollup_inflation_guard"
    return True


def bucket_intake_by_civil_day(
    food_logs: Optional[Sequence[Any]],
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    nutrition_rollups: Optional[Sequence[Any]] = None,
) -> List[Dict[str, Any]]:
    """Intake series keyed by the civil date of each log.

    Timed logs win. A civil rollup fills a date only when that date has
    no timed logs. The open date stops at ``now``. Future dates are omitted.
    """
    clock = _clock(now, tz_name)
    tz = clock.tzinfo
    today = clock.strftime("%Y-%m-%d")
    by_id: Dict[str, Dict[str, Any]] = {}
    for log in food_logs or []:
        dt = food_log_event_time(log, default_tz=tz)
        if dt is None:
            continue
        dt = dt.astimezone(tz)
        if dt >= clock:
            continue
        day = dt.strftime("%Y-%m-%d")
        if day > today:
            continue
        d = food_log_as_dict(log) or {}
        slot = by_id.get(day)
        if slot is None:
            slot = {
                "date": day,
                "calories": 0.0,
                "protein_g": 0.0,
                "carbs_g": 0.0,
                "fat_g": 0.0,
                "source": "civil_day_logs",
                "food_log_count": 0,
            }
            by_id[day] = slot
        try:
            slot["calories"] += float(d.get("calories") or 0)
            slot["protein_g"] += float(d.get("protein_g") or 0)
            slot["carbs_g"] += float(d.get("carbs_g") or 0)
            slot["fat_g"] += float(d.get("fat_g") or 0)
            slot["food_log_count"] += 1
        except (TypeError, ValueError):
            continue
    for day, slot in by_id.items():
        if int(slot.get("food_log_count") or 0) <= 0:
            continue
        for key in ("calories", "protein_g", "carbs_g", "fat_g"):
            slot[key] = round(float(slot[key]), 1)
    rollup_by: Dict[str, Dict[str, Any]] = {}
    for row in nutrition_rollups or []:
        d = _series_row_dict(row)
        if d and len(str(d.get("date") or "")) >= 10:
            rollup_by[str(d["date"])[:10]] = d
    for day, slot in by_id.items():
        flag_inflated_day(slot, rollup_by.get(day))
    if nutrition_rollups:
        for row in nutrition_rollups:
            d = _series_row_dict(row)
            if not d:
                continue
            day = str(d.get("date") or "")[:10]
            if len(day) < 10 or day > today:
                continue
            slot = by_id.get(day)
            if slot is not None and int(slot.get("food_log_count") or 0) > 0:
                continue
            if slot is None:
                by_id[day] = {
                    "date": day,
                    "calories": d.get("calories"),
                    "protein_g": d.get("protein_g"),
                    "carbs_g": d.get("carbs_g"),
                    "fat_g": d.get("fat_g"),
                    "source": d.get("source") or "daily_rollup",
                    "food_log_count": 0,
                }
    if today in by_id:
        # Open civil day: intake so far only. Not a full day for charts.
        by_id[today]["partial"] = True
    return [by_id[k] for k in sorted(by_id.keys())]


def publish_civil_inout_chart(
    health: Dict[str, Any],
    *,
    food_logs: Optional[Sequence[Any]] = None,
    calories_burned: Optional[Sequence[Any]] = None,
    nutrition_rollups: Optional[Sequence[Any]] = None,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Point the in/out chart at civil dates (#892).

    Replaces whatever is on ``nutrition`` and ``calories_burned``.
    Nutrition-day trends stay on ``compose_nutrition_today`` for pacing
    and planner callers. They are not added to these rows.
    """
    if not isinstance(health, dict):
        return health
    health["nutrition"] = bucket_intake_by_civil_day(
        food_logs,
        now=now,
        tz_name=tz_name,
        nutrition_rollups=nutrition_rollups,
    )
    health["calories_burned"] = civil_burn_series(
        calories_burned, now=now, tz_name=tz_name
    )
    return health


def burned_for_span(
    burned: Optional[Sequence[Any]],
    span: NutritionDaySpan,
) -> Optional[float]:
    """Burn for one span with no neighbor context.

    Prefer ``bucket_burn_by_nutrition_day`` on the full day list. A lone
    in-sleep span cannot see that the previous day already owns the sleep.
    """
    rows = bucket_burn_by_nutrition_day(burned, [span])
    if not rows:
        return None
    try:
        return float(rows[0]["calories"])
    except (TypeError, ValueError, KeyError):
        return None


def _compose_nutrition_today_uncached(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    sleep_intervals: Optional[Sequence[dict]] = None,
    sleep_battery: Optional[dict] = None,
    daily_sleep: Optional[Sequence[Any]] = None,
    food_logs: Optional[Sequence[Any]] = None,
    nutrition_rollups: Optional[Sequence[Any]] = None,
    calories_burned: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Single composition used by dashboard, planner, bars, and trends."""
    # Match build_calorie_bars_payload: only fold into viewer/DASHBOARD_TZ
    # when the caller omitted now or named a zone. Aware clocks from tests
    # (process-local wake windows) must stay put — otherwise midnight-span
    # food logs fall after the remapped cutoff and intake goes to "caller".
    if now is None or tz_name:
        now = local_now(tz_name, now=now)
    elif now.tzinfo is None:
        now = local_now(tz_name, now=now)
    span = resolve_nutrition_day(
        now=now,
        tz_name=tz_name,
        sleep_intervals=sleep_intervals,
        sleep_battery=sleep_battery,
        daily_sleep=daily_sleep,
    )
    days = list_nutrition_days(
        now=now,
        tz_name=tz_name,
        sleep_intervals=sleep_intervals,
        sleep_battery=sleep_battery,
        daily_sleep=daily_sleep,
    )
    food_logs = _memo_prepared(food_logs, span.start.tzinfo)
    intake = sum_intake_for_span(food_logs, span, now=now)
    logs_today = food_logs_for_span(food_logs, span)
    if intake["log_count"] <= 0 and nutrition_rollups:
        # Honest fallback: civil rollup for this day_id only when the span
        # does not cross midnight (otherwise the rollup is the wrong clock).
        same_civil = span.start.date() == (span.end - timedelta(seconds=1)).date()
        if same_civil:
            for row in nutrition_rollups:
                date = str(getattr(row, "date", None) or (row.get("date") if isinstance(row, dict) else "") or "")[:10]
                if date != span.day_id:
                    continue
                def _g(obj: Any, key: str) -> Any:
                    if isinstance(obj, dict):
                        return obj.get(key)
                    return getattr(obj, key, None)

                intake["calories"] = float(_g(row, "calories") or 0)
                intake["protein_g"] = float(_g(row, "protein_g") or 0)
                intake["carbs_g"] = float(_g(row, "carbs_g") or 0)
                intake["fat_g"] = float(_g(row, "fat_g") or 0)
                intake["source"] = "daily_rollup"
                break
    trends_in = bucket_intake_by_nutrition_day(
        food_logs, days, nutrition_rollups=nutrition_rollups
    )
    trends_out = bucket_burn_by_nutrition_day(calories_burned, days, now=now)
    # Same partition as the chart. Isolated burned_for_span would recount
    # sleep onto an open in-sleep span.
    burned_today = None
    for row in trends_out:
        if row.get("date") != span.day_id:
            continue
        try:
            burned_today = float(row["calories"])
        except (TypeError, ValueError):
            burned_today = None
        break
    consumed = {
        "calories": round(float(intake.get("calories") or 0), 1),
        "protein_g": round(float(intake.get("protein_g") or 0), 1),
        "carbs_g": round(float(intake.get("carbs_g") or 0), 1),
        "fat_g": round(float(intake.get("fat_g") or 0), 1),
        "date": span.day_id,
        "source": intake.get("source") or "none",
        "food_log_count": int(intake.get("log_count") or 0),
    }
    if intake.get("micros"):
        consumed["micros"] = intake["micros"]
    for key in ("fiber_g", "sugar_g", "fiber_partial", "sugar_partial"):
        if key in intake:
            consumed[key] = intake.get(key)
    return {
        "nutrition_day": span.as_dict(),
        "span": span,
        "days": days,
        "today_consumed": consumed,
        "food_logs_today": logs_today,
        "calories_burned_today": burned_today,
        "trends_nutrition": trends_in,
        "trends_calories_burned": trends_out,
    }


# ---------------------------------------------------------------------------
# Per-build sharing (speed fix #1). One dashboard build calls
# compose_nutrition_today from the server, planner, calorie bars and trends.
# Inside ``nutrition_build_scope`` identical calls are computed once and the
# food logs are parsed/sorted once. Outside a scope nothing is cached.
# ---------------------------------------------------------------------------

_BUILD_MEMO: "contextvars.ContextVar[Optional[dict]]" = contextvars.ContextVar(
    "fitdash_nutrition_build_memo", default=None
)


@contextmanager
def nutrition_build_scope():
    if _BUILD_MEMO.get() is not None:
        yield
        return
    token = _BUILD_MEMO.set({"compose": {}, "prepared": {}, "refs": []})
    try:
        yield
    finally:
        _BUILD_MEMO.reset(token)


def _food_fp(seq: Any) -> Any:
    if seq is None:
        return None
    if isinstance(seq, PreparedFoodLogs):
        return ("prepared", id(seq))
    out = []
    for x in seq:
        if isinstance(x, dict):
            g = x.get
        else:
            g = lambda k, _x=x: getattr(_x, k, None)  # noqa: E731
        out.append(
            (
                id(x), g("date"), g("time"), g("calories"), g("protein_g"),
                g("carbs_g"), g("fat_g"), g("name"), id(g("nutrients")),
            )
        )
    return tuple(out)


def _generic_fp(obj: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return repr(sorted(obj.items(), key=lambda kv: str(kv[0])))
    if isinstance(obj, (list, tuple)):
        return tuple(repr(x) for x in obj)
    return repr(obj)


def _memo_prepared(food_logs: Any, tz: Any) -> Any:
    memo = _BUILD_MEMO.get()
    if memo is None or isinstance(food_logs, PreparedFoodLogs):
        return food_logs
    key = (str(tz), _food_fp(food_logs))
    hit = memo["prepared"].get(key)
    if hit is None:
        hit = PreparedFoodLogs(food_logs, tz)
        memo["prepared"][key] = hit
        memo["refs"].append(list(food_logs or []))
    return hit


def compose_nutrition_today(
    *,
    now: Optional[datetime] = None,
    tz_name: Optional[str] = None,
    sleep_intervals: Optional[Sequence[dict]] = None,
    sleep_battery: Optional[dict] = None,
    daily_sleep: Optional[Sequence[Any]] = None,
    food_logs: Optional[Sequence[Any]] = None,
    nutrition_rollups: Optional[Sequence[Any]] = None,
    calories_burned: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """Single composition used by dashboard, planner, bars, and trends."""
    kwargs = dict(
        now=now,
        tz_name=tz_name,
        sleep_intervals=sleep_intervals,
        sleep_battery=sleep_battery,
        daily_sleep=daily_sleep,
        food_logs=food_logs,
        nutrition_rollups=nutrition_rollups,
        calories_burned=calories_burned,
    )
    memo = _BUILD_MEMO.get()
    if memo is None or now is None:
        return _compose_nutrition_today_uncached(**kwargs)
    key = (
        repr(now), tz_name,
        _generic_fp(sleep_intervals), _generic_fp(sleep_battery),
        _generic_fp(daily_sleep), _food_fp(food_logs),
        _generic_fp(nutrition_rollups), _generic_fp(calories_burned),
    )
    hit = memo["compose"].get(key)
    if hit is None:
        hit = _compose_nutrition_today_uncached(**kwargs)
        memo["compose"][key] = hit
        memo["refs"].append(
            [sleep_intervals, sleep_battery, daily_sleep, food_logs,
             nutrition_rollups, calories_burned]
        )
    # Callers may mutate what they get back; hand out a private copy.
    return copy.deepcopy(hit)
