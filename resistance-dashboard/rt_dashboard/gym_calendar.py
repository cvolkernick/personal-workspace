"""FitDash gym sessions → Google Calendar (mirror of meal_calendar).

Coach places one tagged 1.5h ``Gym`` event per training day at plan-generation
time. Rest days get no event; a leftover tagged event is deleted.

Reconciliation contract (one writer, one key) (#901):
- Idempotency key is the description marker ``[fitdash-gym:YYYY-MM-DD]``.
  Exactly one event per date. The private extended property is a stamp
  the morning writer sets at creation; it is not a second lookup key.
- Single writer: ``role="coach"`` (morning / plan generation) creates.
  Create always writes the description marker and private
  ``fitdashGym``, ``fitdashGymDate``, ``fitdashGymPlannedStart``.
- Reconcile (``role="monitor"``) only updates that event or deletes
  extras. It does not create. A second create is a bug.
- Lookup scans the civil-day agenda for the description marker, then
  unions extended-property hits, so a marker-only morning event is the
  same id. That agenda is ordered by start time. When more than one
  event matches, the survivor is the earliest Google ``created``, not
  the first row. A user-locked extra is not deleted. If an extra is
  locked and the earliest event is not, the locked event is the survivor.
- Monitor may move a tagged event when its window now overlaps another event.
- Neither side moves an event whose start ≠ ``fitdashGymPlannedStart``
  (user moved it = locked). Monitor reports any move it makes.
- Rest day: delete an unlocked tagged event. A user-locked event stays.
- Dashboard load (#811): if today's tagged event *end* has passed and
  ``ppl_logged_for_planning`` is empty, reschedule in place via ``pick_slot``
  from now through end of civil day. In-progress, logged, user-locked, and
  no-remaining-slot cases stay put. Never roll to tomorrow.
- Cross-club fallback (#813): home club first. If a ranked window fits at
  or under ``HOME_OCCUPANCY_THRESHOLD_PCT`` (default 50) and home is open,
  keep that pick. Otherwise score (slot × club) across home + Tamiami +
  N. Fort Myers on occupancy + drive-time penalty. Alt clubs without
  captured occupancy are skipped. If no pair is feasible, keep the home
  pick rather than placing nothing.
- Overnight starts already on the calendar stay (#818). A new chip is
  never created with a start in 00:00–03:59 ET (#951). 04:00 may book.
- Gym clock time is a preference (2026-11-02). Prefer 21:00–22:30, then
  the nearest clean later-evening slot, then any free 90-minute gap that
  day. The 22:30–23:00 walk, the 13:00–21:00 Drive block, and running
  past midnight are score penalties, not exclusions. 01:15 is the outer
  limit (end at or before sleep). Book nothing only when no gap fits.
  An event that has already started or ended is never moved or deleted.
- A persisted close for the day deletes the unlocked ``[fitdash-gym:D]``
  chip and does not create another (#951). A partial log (no close stamp)
  still keeps the chip. A user-locked chip stays.
- Booking uses the close instant's America/New_York date, not a stale
  ``last_wake_at`` (#1064). A session logged after 00:00 ET on civil day D
  counts for D. ``role="coach"`` does not create a chip when that day is
  already logged, and it deletes an unlocked chip when the session is
  closed. Once a chip has been created, ``context.gym_chip_created``
  remembers the date. A later miss does not create another unless
  ``rearm`` is set (explicit replan or ``gym_chip_rearm``).
- Session-bound Calendar API only (main login, not Health OAuth). Stored
  refresh tokens / headless daily run are out of scope (#609).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from . import gcal_session as gcal

_LOG = logging.getLogger(__name__)
NO_SLOT_REASON = "no_evening_window_free"

PROP_GYM = "fitdashGym"
PROP_DATE = "fitdashGymDate"
PROP_PLANNED_START = "fitdashGymPlannedStart"

DESC_TAG_RE = re.compile(r"\[fitdash-gym:(\d{4}-\d{2}-\d{2})\]")

DURATION = timedelta(hours=1, minutes=30)
POPUP_REMINDER_MINUTES = 30
GYM_TZ_NAME = "America/New_York"
BUSYNESS_REL = "fitness/gym/busyness.json"
EVENT_TITLE = "Gym"

HOME_LOCATION = "Planet Fitness, 3853 Cleveland Ave, Fort Myers, FL 33901"
ALT_LOCATION = "18911 S Tamiami Trail, Fort Myers, FL"
SECOND_ALT_LOCATION = "15201 N Cleveland Ave, North Fort Myers"
HOME_CLOSED_START = "2026-09-17T12:00:00"
HOME_CLOSED_END = "2026-09-19T12:00:00"

CLUB_HOME = "home"
CLUB_ALT = "alternate"
CLUB_SECOND = "second_alternate"
CLUB_IDS = (CLUB_HOME, CLUB_ALT, CLUB_SECOND)
# Phase 2 occupancy trigger (#813). Overridable via busyness.json.
HOME_OCCUPANCY_THRESHOLD_PCT = 50
DRIVE_PENALTY_PER_MINUTE = 0.5
DEFAULT_DRIVE_MINUTES = {CLUB_HOME: 0, CLUB_ALT: 20, CLUB_SECOND: 15}

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

# (user_id, civil day) chips this process already created (#1064).
_PROCESS_CHIPS: set[Tuple[str, str]] = set()

# Gym clock preference (owner ruling 2026-11-02, amended): nothing here is a
# hard exclusion except the 01:15 sleep limit and the #951 quiet-hours start.
# Score favors 21:00-22:30, then other clean slots by distance (a clean
# 23:00-00:30 beats a far morning), then slots that overlap the walk or the
# Drive block. Those overlaps are booked only when no clean gap fits.
# Bookable starts are 04:00 through 23:45 so a 90-minute session ends by 01:15.
PREFERRED_WINDOW = ("21:00", "22:30")
WALK_BLOCK = ("22:30", "23:00")
DRIVE_BLOCK = ("13:00", "21:00")
EVENING_START_MIN = 20 * 60 + 30
PREF_START_MIN = 21 * 60
PREF_END_MIN = 22 * 60 + 30
WALK_START_MIN = 22 * 60 + 30
WALK_END_MIN = 23 * 60
DRIVE_START_MIN = 13 * 60
DRIVE_END_MIN = 21 * 60
BOOKABLE_START_MIN = 4 * 60
SLEEP_END_MIN = 24 * 60 + 75  # 01:15 next morning; session must end by then
MIDNIGHT_MIN = 24 * 60
DURATION_MIN = int(DURATION.total_seconds() // 60)
# Minutes past midnight. Keeps a 23:00 start ahead of 23:45 without
# outweighing a real distance gap to the next clean morning slot.
LATE_PENALTY_PER_MIN = 2

_FALLBACK_RANKED = {
    "mon": [("05:00", "06:30", 30), ("22:30", "00:00", 33), ("06:30", "08:00", 38)],
    "tue": [("05:00", "06:30", 31), ("22:30", "00:00", 35), ("07:00", "08:30", 43)],
    "wed": [("22:30", "00:00", 30), ("05:00", "06:30", 31), ("06:30", "08:00", 40)],
    "thu": [("22:00", "23:30", 28), ("05:00", "06:30", 30), ("06:30", "08:00", 37)],
    "fri": [("05:00", "06:30", 30), ("21:30", "23:00", 45), ("07:00", "08:30", 47)],
    "sat": [("05:00", "06:30", 20), ("22:00", "23:30", 32), ("07:00", "08:30", 40)],
    "sun": [("05:00", "06:30", 18), ("22:00", "23:30", 23), ("07:00", "08:30", 30)],
}


@dataclass(frozen=True)
class QuietWindow:
    start_hhmm: str
    end_hhmm: str
    occupancy_pct: int


def _hhmm_min(text: str) -> int:
    parts = str(text or "").strip().split(":")
    return int(parts[0]) * 60 + (int(parts[1]) if len(parts) > 1 else 0)


def _span_minutes(start_hhmm: str, end_hhmm: str) -> Optional[Tuple[int, int]]:
    """Clock span in minutes from local midnight. An end at or before the start
    rolls into the next morning (00:30 after 23:00 is 24:30)."""
    try:
        start = _hhmm_min(start_hhmm)
        end = _hhmm_min(end_hhmm)
    except (TypeError, ValueError):
        return None
    if end <= start:
        end += MIDNIGHT_MIN
    return start, end


def _overlap_minutes(a0: int, a1: int, b0: int, b1: int) -> int:
    return max(0, min(a1, b1) - max(a0, b0))


def policy_sort_key(start_min: int, end_min: int) -> Tuple[int, int, int, int]:
    """Lower is better.

    Walk overlap and Drive overlap are primary, so a clean slot beats any
    overlap no matter how close the overlap sits to 21:00. Distance from
    21:00, plus a lateness penalty for ending after midnight, breaks ties.
    The last component prefers the later start when the score matches.
    """
    walk = _overlap_minutes(start_min, end_min, WALK_START_MIN, WALK_END_MIN)
    drive = _overlap_minutes(start_min, end_min, DRIVE_START_MIN, DRIVE_END_MIN)
    late = max(0, end_min - MIDNIGHT_MIN)
    dist = abs(start_min - PREF_START_MIN)
    return (
        1 if walk else 0,
        1 if drive else 0,
        dist + LATE_PENALTY_PER_MIN * late + walk + drive,
        -start_min,
    )


def in_evening_window(window: "QuietWindow") -> bool:
    """True when the window starts at/after 20:30 and ends by 01:15.

    Membership in the band is not an exclusion. Walk overlap and a finish
    after midnight still return True; scoring penalizes them.
    """
    span = _span_minutes(window.start_hhmm, window.end_hhmm)
    if span is None:
        return False
    start, end = span
    if start < EVENING_START_MIN or start >= MIDNIGHT_MIN:
        return False
    return end <= SLEEP_END_MIN


def in_evening_interval(start: datetime, end: datetime) -> bool:
    """in_evening_window for a concrete ET interval (end may be after midnight)."""
    s = start.astimezone(gym_tz())
    e = end.astimezone(gym_tz())
    if e - s > timedelta(hours=24) or e <= s:
        return False
    return in_evening_window(QuietWindow(s.strftime("%H:%M"), e.strftime("%H:%M"), 0))


@dataclass
class GymDay:
    day: str
    is_rest: bool = False
    session_type: str = ""
    workout_logged: bool = False
    session_closed: bool = False
    block_create: bool = False


@dataclass
class ChosenSlot:
    start: datetime
    end: datetime
    occupancy_pct: int
    window: QuietWindow
    club_id: str = CLUB_HOME
    location: str = ""
    drive_minutes: int = 0


def gym_tz() -> ZoneInfo:
    return ZoneInfo(GYM_TZ_NAME)


def weekday_key(day: str) -> str:
    dt = datetime.strptime(str(day)[:10], "%Y-%m-%d")
    return _WEEKDAYS[dt.weekday()]


def gym_desc_tag(day: str) -> str:
    return f"[fitdash-gym:{str(day)[:10]}]"


def parse_dt(raw: str) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=gym_tz())
    return dt


def slot_starts_quiet_hours(start: datetime) -> bool:
    """True when a local start sits in 00:00–03:59 ET. 04:00 may book (#951)."""
    local = start.astimezone(gym_tz()) if start.tzinfo else start.replace(tzinfo=gym_tz())
    return local.hour < 4


def clock_label(dt: datetime) -> str:
    """Gym clock in America/New_York, matching nutrition eat_at_label (h:mm AM/PM)."""
    local = dt.astimezone(gym_tz()) if dt.tzinfo else dt.replace(tzinfo=gym_tz())
    h24 = local.hour
    h = h24 % 12 or 12
    return f"{h}:{local.minute:02d} {'AM' if h24 < 12 else 'PM'}"


def gym_clock_label_from_event(ev: dict) -> str:
    dt = parse_dt(event_start_iso(ev))
    if dt is None:
        return ""
    return clock_label(dt)


def same_instant(a: str, b: str) -> bool:
    da, db = parse_dt(a), parse_dt(b)
    if da is None or db is None:
        return str(a or "").strip() == str(b or "").strip()
    return da.astimezone(timezone.utc) == db.astimezone(timezone.utc)


def _busyness_candidates() -> List[Path]:
    here = Path(__file__).resolve()
    rel = Path(BUSYNESS_REL)
    ordered: List[Path] = []
    if len(here.parents) >= 3:
        ordered.append(here.parents[2] / rel)
    if len(here.parents) >= 2:
        ordered.append(here.parents[1] / rel)
    cwd = Path.cwd().resolve()
    ordered.append(cwd / rel)
    seen = set()
    out: List[Path] = []
    for cand in ordered:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


_BUSYNESS_CACHE: Optional[dict] = None


def load_busyness() -> dict:
    global _BUSYNESS_CACHE
    if _BUSYNESS_CACHE is not None:
        return _BUSYNESS_CACHE
    for path in _busyness_candidates():
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("ranked_windows"):
            _BUSYNESS_CACHE = data
            return data
    _BUSYNESS_CACHE = {}
    return _BUSYNESS_CACHE


def reset_busyness_cache() -> None:
    global _BUSYNESS_CACHE
    _BUSYNESS_CACHE = None


def _club_blob(club_id: str) -> dict:
    data = load_busyness()
    if club_id in (None, "", CLUB_HOME):
        return data if isinstance(data, dict) else {}
    clubs = data.get("clubs") if isinstance(data.get("clubs"), dict) else {}
    blob = clubs.get(club_id)
    return blob if isinstance(blob, dict) else {}


def occupancy_threshold() -> int:
    data = load_busyness()
    try:
        return int(round(float(data.get("home_occupancy_threshold_pct", HOME_OCCUPANCY_THRESHOLD_PCT))))
    except (TypeError, ValueError):
        return HOME_OCCUPANCY_THRESHOLD_PCT


def drive_penalty_per_minute() -> float:
    data = load_busyness()
    try:
        return float(data.get("drive_penalty_per_minute", DRIVE_PENALTY_PER_MINUTE))
    except (TypeError, ValueError):
        return DRIVE_PENALTY_PER_MINUTE


def drive_minutes_for(club_id: str) -> int:
    data = load_busyness()
    raw = data.get("drive_minutes") if isinstance(data.get("drive_minutes"), dict) else {}
    if club_id in raw:
        try:
            return int(round(float(raw[club_id])))
        except (TypeError, ValueError):
            pass
    blob = _club_blob(club_id)
    if blob.get("drive_minutes") is not None:
        try:
            return int(round(float(blob["drive_minutes"])))
        except (TypeError, ValueError):
            pass
    return int(DEFAULT_DRIVE_MINUTES.get(club_id, 0))


def club_address(club_id: str) -> str:
    data = load_busyness()
    club = data.get("club") if isinstance(data.get("club"), dict) else {}
    blob = _club_blob(club_id)
    if blob.get("address"):
        return str(blob["address"])
    if club_id == CLUB_ALT:
        return str(club.get("alternate") or ALT_LOCATION)
    if club_id == CLUB_SECOND:
        return str(club.get("second_alternate") or SECOND_ALT_LOCATION)
    return str(club.get("home") or HOME_LOCATION)


def _occupancy_table(club_id: str) -> dict:
    if club_id in (None, "", CLUB_HOME):
        data = load_busyness()
        raw = data.get("occupancy")
        return raw if isinstance(raw, dict) else {}
    blob = _club_blob(club_id)
    raw = blob.get("occupancy")
    return raw if isinstance(raw, dict) else {}


def club_has_occupancy(club_id: str) -> bool:
    return bool(_occupancy_table(club_id))


def _ranked_table(club_id: str) -> dict:
    if club_id in (None, "", CLUB_HOME):
        data = load_busyness()
        raw = data.get("ranked_windows")
        return raw if isinstance(raw, dict) else {}
    blob = _club_blob(club_id)
    raw = blob.get("ranked_windows")
    return raw if isinstance(raw, dict) else {}


def _published_windows(day: str, club_id: str = CLUB_HOME) -> List[QuietWindow]:
    """Captured shortlist for one weekday, with the home fallback when JSON is empty."""
    key = weekday_key(day)
    raw = _ranked_table(club_id).get(key) or []
    windows: List[QuietWindow] = []
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            start = str(row.get("start") or "").strip()
            end = str(row.get("end") or "").strip()
            if not start or not end:
                continue
            try:
                occ = int(round(float(row.get("occupancy_pct") or 0)))
            except (TypeError, ValueError):
                occ = 0
            windows.append(QuietWindow(start, end, occ))
    if not windows and club_id in (None, "", CLUB_HOME):
        windows = [
            QuietWindow(s, e, occ) for s, e, occ in _FALLBACK_RANKED.get(key, _FALLBACK_RANKED["mon"])
        ]
    return windows


def ranked_windows_for(day: str, club_id: str = CLUB_HOME) -> List[QuietWindow]:
    """Bookable windows on an empty calendar, best preference score first."""
    return _placement_windows(day, (), club_id=club_id)


def occupancy_map(day: str, club_id: str = CLUB_HOME) -> Dict[int, float]:
    key = weekday_key(day)
    raw = _occupancy_table(club_id).get(key) or {}
    out: Dict[int, float] = {}
    if isinstance(raw, dict):
        for hk, val in raw.items():
            try:
                out[int(hk)] = float(val)
            except (TypeError, ValueError):
                continue
    return out


def window_occupancy(occ: Dict[int, float], start_hour: float, duration_h: float = 1.5) -> float:
    total = 0.0
    covered = 0.0
    t = start_hour
    end = start_hour + duration_h
    while t < end - 1e-9:
        hour = int(t) % 24
        hour_end = float(int(t) + 1)
        slot = min(end - t, hour_end - t)
        if slot <= 0:
            break
        total += float(occ.get(hour, 100.0)) * slot
        covered += slot
        t += slot
    return total / covered if covered else 100.0


def _parse_hhmm(text: str) -> Tuple[int, int]:
    parts = str(text or "").strip().split(":")
    return int(parts[0]), int(parts[1]) if len(parts) > 1 else 0


def window_bounds(day: str, window: QuietWindow, *, tz: Optional[ZoneInfo] = None) -> Tuple[datetime, datetime]:
    zone = tz or gym_tz()
    y, m, d = (int(p) for p in str(day)[:10].split("-"))
    sh, sm = _parse_hhmm(window.start_hhmm)
    eh, em = _parse_hhmm(window.end_hhmm)
    start = datetime(y, m, d, sh, sm, tzinfo=zone)
    end = datetime(y, m, d, eh, em, tzinfo=zone)
    if end <= start:
        end = end + timedelta(days=1)
    return start, end


def _clock(now: Optional[datetime]) -> datetime:
    if now is None:
        from . import timeutil  # app clock (patchable in tests)

        return timeutil.local_now().astimezone(gym_tz())
    if now.tzinfo is None:
        return now.replace(tzinfo=gym_tz())
    return now


def _hhmm_from_minutes(minutes: int) -> str:
    hour, minute = divmod(minutes % MIDNIGHT_MIN, 60)
    return f"{hour:02d}:{minute:02d}"


def _origin(day: str) -> datetime:
    y, m, d = (int(p) for p in str(day)[:10].split("-"))
    return datetime(y, m, d, tzinfo=gym_tz())


def _as_gym(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=gym_tz())
    return dt.astimezone(gym_tz())


def _minutes_from_origin(origin: datetime, dt: datetime) -> int:
    return int(round((_as_gym(dt) - origin).total_seconds() / 60.0))


def _clock_minutes(start: datetime, end: datetime) -> Tuple[int, int]:
    s = _as_gym(start)
    e = _as_gym(end)
    origin = s.replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        _minutes_from_origin(origin, s),
        _minutes_from_origin(origin, e),
    )


def slot_policy_key(slot: "ChosenSlot") -> Tuple[int, int, int, int]:
    return policy_sort_key(*_clock_minutes(slot.start, slot.end))


# Kinks of the piecewise-linear score, plus the bookable edges.
_POLICY_ANCHORS = (
    BOOKABLE_START_MIN,
    DRIVE_START_MIN - DURATION_MIN,
    DRIVE_START_MIN,
    DRIVE_END_MIN - DURATION_MIN,
    EVENING_START_MIN,
    PREF_START_MIN,
    WALK_START_MIN - DURATION_MIN,
    WALK_START_MIN,
    WALK_END_MIN,
    SLEEP_END_MIN - DURATION_MIN,
)


def _can_synthesize(club_id: str) -> bool:
    """Home always gets a full search. Other clubs only when occupancy was captured."""
    if club_id in (None, "", CLUB_HOME):
        return True
    return club_has_occupancy(club_id)


def _free_start_minutes(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    not_before: Optional[datetime] = None,
    extra_starts: Sequence[int] = (),
) -> List[int]:
    """Starts of 90-minute slots that fit a free gap inside 04:00–01:15."""
    origin = _origin(day)
    horizon0 = BOOKABLE_START_MIN
    horizon1 = SLEEP_END_MIN
    if not_before is not None:
        horizon0 = max(horizon0, _minutes_from_origin(origin, _cutoff(not_before)))
    latest_possible = horizon1 - DURATION_MIN
    if horizon0 > latest_possible:
        return []
    blocks: List[Tuple[int, int]] = []
    for b0, b1 in busy:
        start = _minutes_from_origin(origin, b0)
        end = _minutes_from_origin(origin, b1)
        if end <= horizon0 or start >= horizon1:
            continue
        blocks.append((max(start, horizon0), min(end, horizon1)))
    blocks.sort()
    merged: List[List[int]] = []
    for start, end in blocks:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    gaps: List[Tuple[int, int]] = []
    cursor = horizon0
    for start, end in merged:
        if start > cursor:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < horizon1:
        gaps.append((cursor, horizon1))
    found = set()
    for gap_start, gap_end in gaps:
        if gap_end - gap_start < DURATION_MIN:
            continue
        earliest = gap_start
        latest = min(gap_end - DURATION_MIN, latest_possible)
        if earliest > latest:
            continue
        candidates = {earliest, latest}
        for anchor in _POLICY_ANCHORS:
            if earliest <= anchor <= latest:
                candidates.add(anchor)
        for start in extra_starts:
            if earliest <= start <= latest:
                candidates.add(start)
        for start in candidates:
            end = start + DURATION_MIN
            if horizon0 <= start and end <= horizon1:
                found.add(start)
    return sorted(found)


def _occupancy_for(
    day: str,
    club_id: str,
    start_min: int,
    end_min: int,
    published: Sequence[QuietWindow],
) -> int:
    start_hhmm = _hhmm_from_minutes(start_min)
    end_hhmm = _hhmm_from_minutes(end_min)
    for window in published:
        if window.start_hhmm == start_hhmm and window.end_hhmm == end_hhmm:
            return window.occupancy_pct
    occ = occupancy_map(day, club_id)
    if not occ:
        return 0
    hours = (end_min - start_min) / 60.0
    return int(round(window_occupancy(occ, start_min / 60.0, hours)))


def _placement_windows(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    club_id: str = CLUB_HOME,
    not_before: Optional[datetime] = None,
) -> List[QuietWindow]:
    """Free 90-minute windows ordered by ``policy_sort_key`` (best first)."""
    published = _published_windows(day, club_id)
    published_starts: List[int] = []
    for window in published:
        span = _span_minutes(window.start_hhmm, window.end_hhmm)
        if span is None:
            continue
        start, end = span
        if end - start == DURATION_MIN:
            published_starts.append(start)
    if _can_synthesize(club_id):
        starts = _free_start_minutes(
            day, busy, not_before=not_before, extra_starts=published_starts
        )
    elif published_starts:
        allowed = set(published_starts)
        starts = [
            start
            for start in _free_start_minutes(
                day, busy, not_before=not_before, extra_starts=published_starts
            )
            if start in allowed
        ]
    else:
        return []
    windows: List[QuietWindow] = []
    seen = set()
    for start in starts:
        end = start + DURATION_MIN
        if (start, end) in seen:
            continue
        seen.add((start, end))
        windows.append(
            QuietWindow(
                _hhmm_from_minutes(start),
                _hhmm_from_minutes(end),
                _occupancy_for(day, club_id, start, end, published),
            )
        )
    def _key(window: QuietWindow) -> Tuple[int, int, int, int]:
        span = _span_minutes(window.start_hhmm, window.end_hhmm)
        if span is None:
            return (1, 1, 10**9, 0)
        return policy_sort_key(*span)

    windows.sort(key=_key)
    return windows


def extra_windows_for(day: str, club_id: str = CLUB_HOME) -> List[QuietWindow]:
    """Retained for callers. Gap edges are already inside ``ranked_windows_for``."""
    del day, club_id
    return []


def candidate_windows(day: str, club_id: str = CLUB_HOME) -> List[QuietWindow]:
    return ranked_windows_for(day, club_id)


def intervals_overlap(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> bool:
    return a0 < b1 and b0 < a1


def event_interval(ev: dict, *, tz: Optional[ZoneInfo] = None) -> Optional[Tuple[datetime, datetime]]:
    zone = tz or gym_tz()
    start_block = (ev or {}).get("start") or {}
    end_block = (ev or {}).get("end") or {}
    if start_block.get("dateTime"):
        start = parse_dt(str(start_block["dateTime"]))
        end = parse_dt(str(end_block.get("dateTime") or ""))
        if start is None:
            return None
        if end is None:
            end = start + DURATION
        return start, end
    if start_block.get("date"):
        try:
            day0 = datetime.strptime(str(start_block["date"])[:10], "%Y-%m-%d")
            day1 = datetime.strptime(str(end_block.get("date") or start_block["date"])[:10], "%Y-%m-%d")
        except ValueError:
            return None
        start = datetime(day0.year, day0.month, day0.day, tzinfo=zone)
        end = datetime(day1.year, day1.month, day1.day, tzinfo=zone)
        if end <= start:
            end = start + timedelta(days=1)
        return start, end
    return None


def _private(ev: dict) -> dict:
    props = (ev or {}).get("extendedProperties") or {}
    private = props.get("private") if isinstance(props, dict) else {}
    return private if isinstance(private, dict) else {}


def event_gym_date(ev: dict) -> str:
    private = _private(ev)
    day = str(private.get(PROP_DATE) or "").strip()[:10]
    if day:
        return day
    match = DESC_TAG_RE.search(str((ev or {}).get("description") or ""))
    return match.group(1) if match else ""


def event_planned_start(ev: dict) -> str:
    return str(_private(ev).get(PROP_PLANNED_START) or "").strip()


def event_start_iso(ev: dict) -> str:
    start = ((ev or {}).get("start") or {}).get("dateTime") or ""
    return str(start).strip()


def is_user_locked(ev: dict) -> bool:
    """True when the user moved the event off fitdashGymPlannedStart."""
    planned = event_planned_start(ev)
    current = event_start_iso(ev)
    if not planned or not current:
        return False
    return not same_instant(planned, current)


def _created_rank(ev: dict) -> Tuple[int, float]:
    """Earliest Google ``created`` first. Unstamped events sort last."""
    stamp = parse_dt(str((ev or {}).get("created") or ""))
    if stamp is None:
        return (1, 0.0)
    return (0, stamp.timestamp())


def partition_gym_events(
    events: Sequence[dict],
) -> Tuple[Optional[dict], List[dict], List[dict]]:
    """Return ``(keep, deletable, locked_extras)``.

    ``events.list`` with a time window is ordered by start time, so a
    later writer's earlier clock sorts first. The survivor is the earliest
    Google ``created``. Events with no ``created`` keep their incoming
    order and lose to any stamped event. A user-locked extra is not
    deleted. If an extra is locked and the current keep is not, that
    locked event becomes the keep.
    """
    ranked = sorted(
        [ev for ev in events if isinstance(ev, dict) and ev.get("id")],
        key=_created_rank,
    )
    if not ranked:
        return None, [], []
    keep = ranked[0]
    rest = list(ranked[1:])
    if not is_user_locked(keep):
        for ev in rest:
            if is_user_locked(ev):
                rest = [other for other in ranked if other is not ev]
                keep = ev
                break
    deletable: List[dict] = []
    locked_extras: List[dict] = []
    for ev in rest:
        if is_user_locked(ev):
            locked_extras.append(ev)
        else:
            deletable.append(ev)
    return keep, deletable, locked_extras


def is_gym_event(ev: dict, day: Optional[str] = None) -> bool:
    private = _private(ev)
    if str(private.get(PROP_GYM) or "") != "1" and not DESC_TAG_RE.search(
        str((ev or {}).get("description") or "")
    ):
        return False
    if day and event_gym_date(ev) != str(day)[:10]:
        return False
    return True


def home_closed_bounds() -> Tuple[datetime, datetime]:
    data = load_busyness()
    closed = data.get("home_closed") if isinstance(data.get("home_closed"), dict) else {}
    start = parse_dt(str(closed.get("start") or HOME_CLOSED_START)) or parse_dt(HOME_CLOSED_START)
    end = parse_dt(str(closed.get("end") or HOME_CLOSED_END)) or parse_dt(HOME_CLOSED_END)
    assert start is not None and end is not None
    if start.tzinfo is None:
        start = start.replace(tzinfo=gym_tz())
    if end.tzinfo is None:
        end = end.replace(tzinfo=gym_tz())
    return start, end


def location_for(start: datetime, end: datetime) -> Tuple[str, bool]:
    """Return (location, using_alternate). Alternate during home-club closure."""
    data = load_busyness()
    club = data.get("club") if isinstance(data.get("club"), dict) else {}
    home = str(club.get("home") or HOME_LOCATION)
    alt = str(club.get("alternate") or ALT_LOCATION)
    closed0, closed1 = home_closed_bounds()
    if intervals_overlap(start, end, closed0, closed1):
        return alt, True
    return home, False


def session_blurb(session_type: str) -> str:
    letter = str(session_type or "").strip().lower()
    if letter in ("push", "pull", "legs"):
        return f"{letter.capitalize()} day per FitDash"
    if letter and letter != "rest":
        return f"{letter.capitalize()} session per FitDash"
    return "Training day per FitDash"


def event_summary(session_type: str = "") -> str:
    """Calendar chip title. Letter when known so the chip matches session_type (#914)."""
    letter = str(session_type or "").strip().lower()
    if letter in ("push", "pull", "legs"):
        return f"{EVENT_TITLE} · {letter.capitalize()}"
    return EVENT_TITLE


def event_body(day: str, slot: ChosenSlot, *, session_type: str = "") -> dict[str, Any]:
    if slot.location:
        loc = slot.location
        alt = slot.club_id != CLUB_HOME
        packed = alt and not home_closed_for(slot.start, slot.end)
    else:
        loc, alt = location_for(slot.start, slot.end)
        packed = False
    tag = gym_desc_tag(day)
    lines = [
        session_blurb(session_type),
        (
            f"Time placed in a least-busy window "
            f"(~{slot.occupancy_pct}% typical occupancy)."
        ),
    ]
    if packed:
        lines.append(
            f"Home club packed; using {loc} "
            f"(~{drive_minutes_for(slot.club_id)} min drive)."
        )
    elif alt:
        data = load_busyness()
        club = data.get("club") if isinstance(data.get("club"), dict) else {}
        second = str(club.get("second_alternate") or SECOND_ALT_LOCATION)
        reason = "equipment install"
        closed = data.get("home_closed") if isinstance(data.get("home_closed"), dict) else {}
        if closed.get("reason"):
            reason = str(closed["reason"])
        lines.append(
            f"Home club closed for {reason}; using {loc}. Second alternate: {second}."
        )
    lines.append(tag)
    start_iso = slot.start.isoformat(timespec="seconds")
    return {
        "summary": event_summary(session_type),
        "location": loc,
        "description": "\n".join(lines),
        "start": {"dateTime": start_iso, "timeZone": GYM_TZ_NAME},
        "end": {
            "dateTime": slot.end.isoformat(timespec="seconds"),
            "timeZone": GYM_TZ_NAME,
        },
        "reminders": {
            "useDefault": False,
            "overrides": [{"method": "popup", "minutes": POPUP_REMINDER_MINUTES}],
        },
        "extendedProperties": {
            "private": {
                PROP_GYM: "1",
                PROP_DATE: str(day)[:10],
                PROP_PLANNED_START: start_iso,
            }
        },
        "status": "confirmed",
    }


def slot_overlaps_busy(slot: ChosenSlot, busy: Sequence[Tuple[datetime, datetime]]) -> bool:
    return any(intervals_overlap(slot.start, slot.end, b0, b1) for b0, b1 in busy)


def _prefer_candidate(
    day: str,
    prefer: Optional[Tuple[datetime, datetime]],
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    not_before: Optional[datetime] = None,
) -> Optional[ChosenSlot]:
    """A free existing window, when it still sits inside the bookable day."""
    if prefer is None:
        return None
    start, end = _as_gym(prefer[0]), _as_gym(prefer[1])
    if end - start < timedelta(minutes=80):
        return None
    cutoff = _cutoff(not_before)
    if cutoff is not None and start < cutoff:
        return None
    start_min, end_min = _clock_minutes(start, end)
    if start_min < BOOKABLE_START_MIN or end_min > SLEEP_END_MIN:
        return None
    if any(intervals_overlap(start, end, b0, b1) for b0, b1 in busy):
        return None
    published = _published_windows(day)
    occ = _occupancy_for(day, CLUB_HOME, start_min, end_min, published)
    return ChosenSlot(
        start,
        end,
        occ,
        QuietWindow(start.strftime("%H:%M"), end.strftime("%H:%M"), occ),
    )


def pick_slot(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    prefer: Optional[Tuple[datetime, datetime]] = None,
    not_before: Optional[datetime] = None,
) -> Optional[ChosenSlot]:
    """Best free 90-minute slot. None only when no bookable gap exists.

    Clean slots (no walk overlap, no Drive-block overlap) beat every
    penalized slot. Among clean slots the nearest to 21:00 wins, with a
    penalty for ending after midnight so 23:00 beats 23:45. Walk or Drive
    overlap is booked only when every clean gap is busy. ``prefer`` is
    kept when it is free and scores as well as the best gap. ``not_before``
    drops starts earlier than that instant. A start in 00:00–03:59 is
    outside the bookable day (#951); 01:15 is the latest end.
    """
    slots: List[ChosenSlot] = []
    for window in _placement_windows(day, busy, not_before=not_before):
        start, end = window_bounds(day, window)
        slots.append(ChosenSlot(start, end, window.occupancy_pct, window))
    prefer_slot = _prefer_candidate(day, prefer, busy, not_before=not_before)
    if prefer_slot is not None:
        slots.append(prefer_slot)
    if not slots:
        return None
    by_span: Dict[Tuple[datetime, datetime], ChosenSlot] = {}
    for slot in slots:
        key = (slot.start, slot.end)
        prev = by_span.get(key)
        if prev is None or slot.occupancy_pct > prev.occupancy_pct:
            by_span[key] = slot
    return min(by_span.values(), key=slot_policy_key)


def home_closed_for(start: datetime, end: datetime) -> bool:
    closed0, closed1 = home_closed_bounds()
    return intervals_overlap(start, end, closed0, closed1)


def club_open(club_id: str, start: datetime, end: datetime) -> bool:
    """True when the slot sits inside captured club hours. Missing hours = 24h."""
    blob = _club_blob(club_id)
    hours = blob.get("hours") if isinstance(blob.get("hours"), dict) else None
    if not hours:
        return True
    key = _WEEKDAYS[start.astimezone(gym_tz()).weekday()]
    raw = hours.get(key) or []
    if not isinstance(raw, list) or not raw:
        return True
    zone = gym_tz()
    local_start = start.astimezone(zone)
    local_end = end.astimezone(zone)
    y, m, d = local_start.year, local_start.month, local_start.day
    for row in raw:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        sh, sm = _parse_hhmm(str(row[0]))
        end_text = str(row[1]).strip()
        open0 = datetime(y, m, d, sh, sm, tzinfo=zone)
        if end_text in ("24:00", "24:00:00"):
            open1 = datetime(y, m, d, tzinfo=zone) + timedelta(days=1)
        else:
            eh, em = _parse_hhmm(end_text)
            open1 = datetime(y, m, d, eh, em, tzinfo=zone)
            if open1 <= open0:
                open1 = open1 + timedelta(days=1)
        if open0 <= local_start and local_end <= open1:
            return True
    return False


def slot_score(slot: ChosenSlot) -> float:
    return float(slot.occupancy_pct) + drive_penalty_per_minute() * float(slot.drive_minutes)


def _cutoff(not_before: Optional[datetime]) -> Optional[datetime]:
    if not_before is None:
        return None
    raw = not_before if not_before.tzinfo else not_before.replace(tzinfo=gym_tz())
    return raw.astimezone(gym_tz())


def ranked_window_fits(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    not_before: Optional[datetime] = None,
    club_id: str = CLUB_HOME,
) -> bool:
    """True when the preferred 21:00-22:30 window itself is free at this club.

    A worse gap still books, but a missed preferred window is what sends
    ``pick_placement`` looking at the other clubs.
    """
    cutoff = _cutoff(not_before)
    window = QuietWindow(PREFERRED_WINDOW[0], PREFERRED_WINDOW[1], 0)
    start, end = window_bounds(day, window)
    if cutoff is not None and start < cutoff:
        return False
    if not club_open(club_id, start, end):
        return False
    if club_id == CLUB_HOME and home_closed_for(start, end):
        return False
    slot = ChosenSlot(start, end, window.occupancy_pct, window)
    return not slot_overlaps_busy(slot, busy)


def _with_club(slot: ChosenSlot, club_id: str) -> ChosenSlot:
    loc = club_address(club_id)
    return ChosenSlot(
        start=slot.start,
        end=slot.end,
        occupancy_pct=slot.occupancy_pct,
        window=slot.window,
        club_id=club_id,
        location="" if club_id == CLUB_HOME else loc,
        drive_minutes=drive_minutes_for(club_id),
    )


def feasible_slots(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    club_id: str = CLUB_HOME,
    not_before: Optional[datetime] = None,
) -> List[ChosenSlot]:
    cutoff = _cutoff(not_before)
    out: List[ChosenSlot] = []
    for window in _placement_windows(
        day, busy, club_id=club_id, not_before=not_before
    ):
        start, end = window_bounds(day, window)
        if cutoff is not None and start < cutoff:
            continue
        if not club_open(club_id, start, end):
            continue
        if club_id == CLUB_HOME and home_closed_for(start, end):
            continue
        slot = ChosenSlot(start, end, window.occupancy_pct, window)
        if slot_overlaps_busy(slot, busy):
            continue
        out.append(_with_club(slot, club_id))
    return out


def pick_placement(
    day: str,
    busy: Sequence[Tuple[datetime, datetime]],
    *,
    prefer: Optional[Tuple[datetime, datetime]] = None,
    not_before: Optional[datetime] = None,
) -> Optional[ChosenSlot]:
    """Two-phase hybrid (#813): home club first, then cross-club fallback.

    Phase 1 is today's ``pick_slot`` at the home club. Fallback runs only when
    the preferred 21:00-22:30 window does not fit, home occupancy is above
    the threshold, home is closed, or no home slot exists. Alt clubs without
    captured occupancy are skipped. Time preference outranks occupancy, so a
    free 21:00 at another club beats a later home gap. If no (slot, club)
    pair is feasible, keep the Phase 1 pick.
    """
    home_slot = pick_slot(day, busy, prefer=prefer, not_before=not_before)
    ranked_ok = ranked_window_fits(day, busy, not_before=not_before)
    closed = bool(home_slot and home_closed_for(home_slot.start, home_slot.end))
    packed = bool(
        home_slot is not None and home_slot.occupancy_pct > occupancy_threshold()
    )
    need_fallback = home_slot is None or packed or closed or not ranked_ok
    if not need_fallback:
        return home_slot
    pairs: List[ChosenSlot] = []
    for club_id in CLUB_IDS:
        if club_id != CLUB_HOME and not club_has_occupancy(club_id):
            continue
        pairs.extend(
            feasible_slots(day, busy, club_id=club_id, not_before=not_before)
        )
    alt_pairs = [slot for slot in pairs if slot.club_id != CLUB_HOME]
    if not alt_pairs:
        return home_slot
    pairs.sort(
        key=lambda slot: (
            slot_policy_key(slot),
            slot_score(slot),
            slot.occupancy_pct,
            slot.drive_minutes,
            slot.start,
        )
    )
    return pairs[0]


def _normalize_chip_days(raw: Any) -> set[str]:
    if isinstance(raw, str):
        day = raw[:10]
        return {day} if len(day) == 10 else set()
    if isinstance(raw, list):
        return {str(item)[:10] for item in raw if len(str(item)[:10]) == 10}
    if isinstance(raw, dict):
        return {
            str(key)[:10]
            for key, value in raw.items()
            if value and len(str(key)[:10]) == 10
        }
    return set()


def chip_created_days(plan: Optional[dict]) -> set[str]:
    """Civil days whose ``[fitdash-gym:D]`` chip was already created (#1064)."""
    if not isinstance(plan, dict):
        return set()
    ctx = plan.get("context") if isinstance(plan.get("context"), dict) else {}
    raw = ctx.get("gym_chip_created")
    if raw is None:
        raw = plan.get("gym_chip_created")
    return _normalize_chip_days(raw)


def remember_gym_chip(plan: dict, day: str) -> None:
    """Record that coach created or still holds the chip for ``day``."""
    civil = str(day or "")[:10]
    if not civil or not isinstance(plan, dict):
        return
    ctx = dict(plan.get("context") or {})
    days = chip_created_days(plan)
    days.add(civil)
    ctx["gym_chip_created"] = sorted(days)
    plan["context"] = ctx


def _process_chip_has(user_id: Optional[str], day: str) -> bool:
    if not user_id:
        return False
    return (str(user_id), str(day)[:10]) in _PROCESS_CHIPS


def _process_chip_add(user_id: Optional[str], day: str) -> None:
    if user_id:
        _PROCESS_CHIPS.add((str(user_id), str(day)[:10]))


def _session_letter(session: Any) -> str:
    if isinstance(session, dict):
        return str(session.get("session_type") or session.get("type") or "").lower()
    return str(getattr(session, "session_type", "") or "").lower()


def _session_date(session: Any) -> str:
    if isinstance(session, dict):
        return str(session.get("date") or "")[:10]
    return str(getattr(session, "date", "") or "")[:10]


def session_close_civil_day(session: Any) -> str:
    """America/New_York date of a persisted close. Empty when there is none.

    Ignores ``last_wake_at``. A quest-seed-only row is not a close (#999).
    """
    from .training_day import (
        session_close_dt,
        session_has_close_stamp,
        session_is_quest_seed_only,
    )

    if not session_has_close_stamp(session) or session_is_quest_seed_only(session):
        return ""
    closed = session_close_dt(session, tz_name=GYM_TZ_NAME)
    if closed is None:
        return ""
    return closed.astimezone(gym_tz()).strftime("%Y-%m-%d")


def civil_closed_letter(
    sessions: Optional[Sequence[Any]],
    day: str,
    *,
    training_objective: Any = None,
) -> Optional[str]:
    """PPL letter whose close falls on civil ``day``, ignoring last_wake (#1064).

    A frozen plan that still has sets or volume left does not count (#1109).
    An empty frozen plan does not count. No frozen plan keeps the persist close.
    """
    target = str(day or "")[:10]
    if not target:
        return None
    explicit_at = None
    explicit: Optional[str] = None
    legacy_at = None
    legacy: Optional[str] = None
    from .training_day import frozen_plan_remainder, session_close_dt

    from .session_work import effective_status

    day_sessions = []
    for session in sessions or []:
        letter = _session_letter(session)
        if letter not in ("push", "pull", "legs"):
            continue
        if _session_date(session) == target:
            day_sessions.append(session)
        status = effective_status(session, tz_name=GYM_TZ_NAME)
        closed = session_close_dt(session, tz_name=GYM_TZ_NAME)
        on_day = session_close_civil_day(session) == target or _session_date(session) == target
        if status in ("complete", "partial") and on_day:
            if explicit_at is None or (closed is not None and closed >= explicit_at):
                explicit_at = closed
                explicit = letter
            continue
        if status != "legacy" or session_close_civil_day(session) != target:
            continue
        if legacy_at is None or (closed is not None and closed >= legacy_at):
            legacy_at = closed
            legacy = letter
    if explicit:
        return explicit
    if isinstance(training_objective, dict):
        remainder = frozen_plan_remainder(training_objective, day_sessions)
        if remainder is None or not remainder["done"]:
            return None
    return legacy


def civil_partial_letter(sessions: Optional[Sequence[Any]], day: str) -> Optional[str]:
    """PPL letter logged on civil ``day`` with no close stamp.

    A partial log keeps an existing chip and must not grow a new one.
    """
    from .training_day import session_has_close_stamp, session_is_quest_seed_only

    target = str(day or "")[:10]
    if not target:
        return None
    for session in sessions or []:
        if _session_date(session) != target:
            continue
        letter = _session_letter(session)
        if letter not in ("push", "pull", "legs"):
            continue
        from .session_work import effective_status

        status = effective_status(session, tz_name=GYM_TZ_NAME)
        if status not in ("in_progress", "open_legacy"):
            continue
        if status == "open_legacy" and session_has_close_stamp(session):
            continue
        if session_is_quest_seed_only(session):
            continue
        return letter
    return None


def apply_civil_booking_flags(
    workout: dict, sessions: Optional[Sequence[Any]], day: str
) -> dict:
    """Stamp booking flags from civil-day logs. Does not roll the next letter."""
    if not isinstance(workout, dict):
        return workout
    ctx = workout.get("context") if isinstance(workout.get("context"), dict) else {}
    objective = workout.get("training_objective") or ctx.get("training_objective")
    if civil_closed_letter(sessions, day, training_objective=objective):
        workout["session_closed_today"] = True
        return workout
    partial = civil_partial_letter(sessions, day)
    if partial and not workout.get("ppl_logged_today"):
        ctx = workout.get("context") if isinstance(workout.get("context"), dict) else {}
        if not ctx.get("ppl_logged_today"):
            workout["ppl_logged_today"] = partial
    return workout


def _explicit_rearm(plan: Optional[dict], rearm: bool) -> bool:
    if rearm:
        return True
    if not isinstance(plan, dict):
        return False
    ctx = plan.get("context") if isinstance(plan.get("context"), dict) else {}
    return bool(plan.get("gym_chip_rearm") or ctx.get("gym_chip_rearm"))


def _merge_saved_chip_stamp(plan: dict, user_id: str, day: str) -> None:
    from .workout_plan_store import load_last_good_workout_plan

    saved = load_last_good_workout_plan(user_id, day)
    extra = chip_created_days(saved)
    if not extra:
        return
    ctx = dict(plan.get("context") or {})
    days = chip_created_days(plan) | extra
    ctx["gym_chip_created"] = sorted(days)
    plan["context"] = ctx


def persist_gym_chip_stamp(user_id: str, day: str, plan: dict) -> None:
    """Copy ``gym_chip_created`` onto the saved plan when one already exists."""
    from .workout_plan_store import (
        is_good_workout_plan,
        load_last_good_workout_plan,
        save_last_good_workout_plan,
    )

    days = chip_created_days(plan)
    if not user_id or not days:
        return
    saved = load_last_good_workout_plan(user_id, day)
    if not isinstance(saved, dict) or not is_good_workout_plan(saved):
        return
    ctx = dict(saved.get("context") or {})
    existing = _normalize_chip_days(ctx.get("gym_chip_created"))
    merged = existing | days
    if merged == existing:
        return
    ctx["gym_chip_created"] = sorted(merged)
    updated = dict(saved)
    updated["context"] = ctx
    save_last_good_workout_plan(user_id, day, updated)


def workout_logged_today(
    workout: Optional[dict],
    *,
    day: str,
    now: Optional[datetime] = None,
) -> bool:
    """True when a PPL session is already logged for planning today (#811).

    Prefers ``training_day.ppl_logged_for_planning`` when a session list is
    on the workout dict. Dashboard boards stamp that result as
    ``ppl_logged_today`` (and ``already_trained_today`` once the day is
    complete) — those stamps count when sessions are not attached.
    """
    plan = workout if isinstance(workout, dict) else {}
    sessions = plan.get("sessions")
    ctx = plan.get("context") if isinstance(plan.get("context"), dict) else {}
    wake = plan.get("last_wake_at") or ctx.get("last_wake_at")
    if isinstance(sessions, list):
        from .training_day import ppl_logged_for_planning

        return bool(
            ppl_logged_for_planning(
                sessions,
                as_of=str(day)[:10],
                last_wake_at=wake,
                now=now,
            )
        )
    pin = plan.get("ppl_logged_today") or ctx.get("ppl_logged_today")
    if str(pin or "").strip().lower() in ("push", "pull", "legs"):
        return True
    return bool(plan.get("already_trained_today") or ctx.get("already_trained_today"))


def gym_day_from_workout(
    workout: Optional[dict],
    day: str,
    *,
    now: Optional[datetime] = None,
) -> Optional[GymDay]:
    """Training or rest from a real plan. Empty/unknown boards do not create or delete."""
    plan = workout if isinstance(workout, dict) else {}
    letter = str(plan.get("session_type") or "").strip().lower()
    rest = bool(plan.get("is_rest_day")) or letter == "rest"
    logged = workout_logged_today(plan, day=day, now=now)
    ctx = plan.get("context") if isinstance(plan.get("context"), dict) else {}
    closed = bool(
        plan.get("session_closed_today")
        or ctx.get("session_closed_today")
        or plan.get("already_trained_today")
        or ctx.get("already_trained_today")
    )
    objective = plan.get("training_objective") or ctx.get("training_objective")
    if not closed and isinstance(plan.get("sessions"), list):
        from .training_day import closed_ppl_for_planning

        wake = plan.get("last_wake_at") or ctx.get("last_wake_at")
        closed = bool(
            closed_ppl_for_planning(
                plan.get("sessions") or [],
                as_of=str(day)[:10],
                last_wake_at=wake,
                now=now,
                training_objective=objective,
            )
        )
    if isinstance(plan.get("sessions"), list):
        # Close instant on civil D counts even when last_wake is stale (#1064).
        sessions = plan.get("sessions") or []
        if civil_closed_letter(
            sessions, str(day)[:10], training_objective=objective
        ):
            closed = True
            logged = True
        elif not logged and civil_partial_letter(sessions, str(day)[:10]):
            logged = True
    if rest:
        return GymDay(
            day=str(day)[:10],
            is_rest=True,
            session_type="",
            workout_logged=logged,
            session_closed=closed,
        )
    has_lifts = bool(plan.get("exercises"))
    trained = bool(plan.get("already_trained_today") or ctx.get("already_trained_today"))
    if letter in ("push", "pull", "legs") or has_lifts or trained or closed:
        return GymDay(
            day=str(day)[:10],
            is_rest=False,
            session_type=letter,
            workout_logged=logged,
            session_closed=closed,
        )
    return None


def list_day_gym_events(calendar_id: str, day: str) -> List[dict]:
    """Events for ``day``, keyed by the description marker.

    A morning event that only carries ``[fitdash-gym:YYYY-MM-DD]`` is the
    same event as one that also has ``fitdashGymDate``. The civil-day
    agenda is the primary scan. Google returns that window ordered by
    start time. Extended-property hits are unioned so a tagged event
    whose start sits outside that window is still found. Which id
    survives a pair is ``partition_gym_events``, not this order.
    """
    civil = str(day or "")[:10]
    if not civil or not calendar_id:
        return []
    start, end = civil_day_bounds(civil)
    ordered: List[dict] = []
    seen = set()

    def _take(ev: dict) -> None:
        if not isinstance(ev, dict) or not is_gym_event(ev, civil):
            return
        eid = str(ev.get("id") or "")
        if not eid or eid in seen:
            return
        seen.add(eid)
        ordered.append(ev)

    for ev in gcal.list_events(
        calendar_id,
        time_min=start.isoformat(timespec="seconds"),
        time_max=end.isoformat(timespec="seconds"),
    ):
        _take(ev)
    for ev in gcal.list_events(
        calendar_id,
        private_props={PROP_GYM: "1", PROP_DATE: civil},
    ):
        _take(ev)
    return ordered


def lookup_gym_clock_label(day: str) -> str:
    """Start clock of today's tagged gym event. Empty when none / no Calendar."""
    civil = str(day or "")[:10]
    if not civil:
        return ""
    try:
        status = gcal.credentials_status()
        if not status.get("ok"):
            return ""
        cal_id = gcal.resolve_calendar_id()
        events = list_day_gym_events(cal_id, civil)
    except Exception:  # noqa: BLE001 — display-only; never fail the quest payload
        return ""
    clocks: List[Tuple[datetime, str]] = []
    for ev in events:
        if not is_gym_event(ev, civil):
            continue
        label = gym_clock_label_from_event(ev)
        dt = parse_dt(event_start_iso(ev))
        if not label or dt is None:
            continue
        clocks.append((dt, label))
    if not clocks:
        return ""
    clocks.sort(key=lambda row: row[0])
    return clocks[0][1]


def gym_quest_label_for_day(day: str) -> str:
    """Blue quest header text, e.g. ``Gym · 5:00 AM``. Silent skip when no event."""
    clock = lookup_gym_clock_label(day)
    if not clock:
        return ""
    return f"{EVENT_TITLE} · {clock}"


def civil_day_bounds(day: str) -> Tuple[datetime, datetime]:
    zone = gym_tz()
    y, m, d = (int(p) for p in str(day)[:10].split("-"))
    start = datetime(y, m, d, tzinfo=zone)
    return start, start + timedelta(days=1)


def busy_intervals(
    calendar_id: str,
    day: str,
    *,
    ignore_ids: Optional[Iterable[str]] = None,
) -> List[Tuple[datetime, datetime]]:
    start, end = civil_day_bounds(day)
    ignore = {str(i) for i in (ignore_ids or []) if i}
    events = gcal.list_events(
        calendar_id,
        time_min=start.isoformat(timespec="seconds"),
        time_max=end.isoformat(timespec="seconds"),
    )
    out: List[Tuple[datetime, datetime]] = []
    for ev in events:
        eid = str(ev.get("id") or "")
        if eid and eid in ignore:
            continue
        if str(ev.get("transparency") or "").lower() == "transparent":
            continue
        if is_gym_event(ev, day):
            continue
        interval = event_interval(ev)
        if interval is None:
            continue
        out.append(interval)
    return out


def event_started(ev: Optional[dict], clock: datetime) -> bool:
    """True when the event has already started (in progress) or ended.

    Started/ended gym events are history: never moved or deleted.
    """
    if not ev:
        return False
    interval = event_interval(ev)
    return interval is not None and interval[0] <= clock


def _delete_quiet(calendar_id: str, event_id: str) -> bool:
    try:
        result = gcal.delete_event(calendar_id, event_id)
        return bool(result.get("ok") or result.get("deleted") or True)
    except Exception:
        return False


def _scope_skip(status: dict) -> dict[str, Any]:
    return {
        "ok": False,
        "skipped": True,
        "error": status.get("error") or gcal.MISSING_CALENDAR_SCOPE,
        "error_code": status.get("error_code") or "missing_calendar_scope",
        "upserted": 0,
        "created": 0,
        "updated": 0,
        "deleted": 0,
        "locked": 0,
        "moves": [],
        "no_slot": [],
        "protected": 0,
    }


def sync_gym_sessions(
    days: Sequence[GymDay],
    *,
    now: Optional[datetime] = None,
    role: str = "coach",
) -> Dict[str, Any]:
    """Upsert tagged gym events for training days; delete rest leftovers.

    ``role="coach"`` is the single writer (morning / plan generation). It
    creates when the day has no tagged event, and that create stamps the
    description marker plus private extended properties. ``role="monitor"``
    only updates the existing event or deletes extras — a missing event
    stays missing. Either role may move on overlap, must not move a
    user-locked event, and reports ``moves``. Overnight starts are kept
    when they are the selected slot
    (#818). On dashboard load, an elapsed unlocked window with no logged
    workout is moved to a remaining quiet slot (never tomorrow).
    Exception (2026-11-02): a gym event that has started or ended is never
    moved or deleted; it is counted in ``protected``.
    """
    status = gcal.credentials_status()
    if not status.get("ok"):
        return _scope_skip(status)
    try:
        cal_id = gcal.resolve_calendar_id()
        created = 0
        updated = 0
        deleted = 0
        locked = 0
        protected = 0
        moves: List[dict] = []
        no_slot: List[dict] = []
        for gym_day in days:
            day = str(gym_day.day or "")[:10]
            if not day:
                continue
            existing = list_day_gym_events(cal_id, day)
            keep, extras, locked_extras = partition_gym_events(existing)
            clock = _clock(now)
            for ev in extras:
                if event_started(ev, clock):
                    protected += 1
                    continue
                if ev.get("id") and _delete_quiet(cal_id, str(ev["id"])):
                    deleted += 1
            locked += len(locked_extras)
            if gym_day.is_rest or gym_day.session_closed:
                # Rest, or the day's session already closed (#951): drop the
                # unlocked chip. Do not create a replacement.
                if keep and is_user_locked(keep):
                    locked += 1
                elif event_started(keep, clock):
                    protected += 1
                elif keep and keep.get("id") and _delete_quiet(cal_id, str(keep["id"])):
                    deleted += 1
                continue
            # Reconcile never creates. The morning/coach path is the only
            # writer (#901). A day the morning writer skipped stays empty.
            if keep is None and role == "monitor":
                continue
            ignore = [str(keep["id"])] if keep and keep.get("id") else []
            busy = busy_intervals(cal_id, day, ignore_ids=ignore)
            prefer = None
            elapsed_unlogged = False
            clock = _clock(now)
            if keep and is_user_locked(keep):
                locked += 1
                continue
            if event_started(keep, clock):
                # In progress or ended: never move it (only future events relocate).
                protected += 1
                continue
            if keep:
                interval = event_interval(keep)
                if interval is not None:
                    clock_day = clock.astimezone(gym_tz()).strftime("%Y-%m-%d")
                    if (
                        interval[1] <= clock
                        and clock_day == day
                        and not gym_day.workout_logged
                    ):
                        # Full window elapsed, no log: remaining civil day only.
                        elapsed_unlogged = True
                    else:
                        prefer = interval
            slot = pick_placement(
                day,
                busy,
                prefer=prefer,
                not_before=clock if elapsed_unlogged else None,
            )
            if slot is None:
                no_slot.append({"day": day, "reason": NO_SLOT_REASON, "role": role})
                _LOG.warning("gym: no slot for %s (%s); booking nothing", day, NO_SLOT_REASON)
                continue
            body = event_body(day, slot, session_type=gym_day.session_type)
            if keep and keep.get("id"):
                prev = event_start_iso(keep)
                gcal.update_event(cal_id, str(keep["id"]), body)
                updated += 1
                new_start = body["start"]["dateTime"]
                if prev and not same_instant(prev, new_start):
                    if elapsed_unlogged:
                        reason = "elapsed"
                    else:
                        reason = "overlap"
                    moves.append(
                        {
                            "day": day,
                            "event_id": str(keep["id"]),
                            "from": prev,
                            "to": new_start,
                            "reason": reason,
                            "role": role,
                        }
                    )
            else:
                # Logged day, or a chip we already created and then lost:
                # do not insert another (#1064). Partial logs with a chip
                # take the update branch above and stay.
                if gym_day.workout_logged or gym_day.block_create:
                    continue
                if slot_starts_quiet_hours(slot.start):
                    continue
                gcal.create_event(cal_id, body)
                created += 1
        return {
            "ok": True,
            "skipped": False,
            "error": None,
            "error_code": None,
            "calendar_id": cal_id,
            "role": role,
            "upserted": created + updated,
            "created": created,
            "updated": updated,
            "deleted": deleted,
            "locked": locked,
            "moves": moves,
            "no_slot": no_slot,
            "protected": protected,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "skipped": True,
            "error": str(exc),
            "error_code": "calendar_error",
            "upserted": 0,
            "created": 0,
            "updated": 0,
            "deleted": 0,
            "locked": 0,
            "moves": [],
        }


def reconcile_gym_sessions(
    days: Sequence[GymDay],
    *,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Update or delete the day's gym event. Never creates (#901)."""
    return sync_gym_sessions(days, now=now, role="monitor")


def sync_gym_from_workout(
    workout: Optional[dict],
    *,
    day: str,
    role: str = "coach",
    now: Optional[datetime] = None,
    rearm: bool = False,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    plan = workout if isinstance(workout, dict) else None
    civil = str(day)[:10]
    from .training_day import current_plan_day, last_wake_from

    plan_ctx = plan.get("context") if plan is not None and isinstance(plan.get("context"), dict) else {}
    wake = last_wake_from(last_wake_at=(plan or {}).get("last_wake_at") or plan_ctx.get("last_wake_at"))
    plan_day = current_plan_day(now=now, last_wake_at=wake)
    rearmed = _explicit_rearm(plan, rearm)
    if plan is not None and user_id and not rearmed:
        _merge_saved_chip_stamp(plan, user_id, plan_day)
    gym = gym_day_from_workout(workout, day, now=now)
    if gym is None:
        return {
            "ok": True,
            "skipped": True,
            "error": None,
            "error_code": "no_workout",
            "upserted": 0,
            "created": 0,
            "updated": 0,
            "deleted": 0,
            "locked": 0,
            "moves": [],
        }
    if (
        plan is not None
        and role == "coach"
        and not rearmed
        and (civil in chip_created_days(plan) or _process_chip_has(user_id, civil))
    ):
        gym.block_create = True
    result = sync_gym_sessions([gym], role=role, now=now)
    if plan is not None and role == "coach" and (
        result.get("created") or result.get("updated")
    ):
        remember_gym_chip(plan, civil)
        _process_chip_add(user_id, civil)
        if user_id:
            persist_gym_chip_stamp(user_id, plan_day, plan)
    return result


def cancel_gym_for_day(day: str) -> Dict[str, Any]:
    """Delete the tagged gym event for a day that became rest."""
    return sync_gym_sessions([GymDay(day=str(day)[:10], is_rest=True)], role="coach")
