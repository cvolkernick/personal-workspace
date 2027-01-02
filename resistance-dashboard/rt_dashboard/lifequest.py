"""FitDash Life Quest pilot: The $150 Road + Iron Body.

Results-based XP derived from read-only sources. No self-report, no mark-done.
Production inputs come from MCP servers (FitDash MCP). The gig inbox reader
stays in this module but is unused unless ``LIFEQUEST_GIG_INBOX_ENABLED`` is
set. Gig quests stay locked when no gig earnings MCP exists.

Launch (first scored day): 2027-01-04. Earlier ramp rows are display-only.
"""

from __future__ import annotations

import csv
import json
import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .lifequest_store import (
    ledger_total,
    load_badges,
    load_ledger,
    replace_ledger,
    unlock_badges,
)
from .timeutil import local_today_iso

LAUNCH_DATE = date(2027, 1, 4)
CAMPAIGN_WEIGHT = 1.5
SLEEP_DAILY_HOURS = 7.5
SLEEP_WEEKLY_AVG = 8.0
PROTEIN_DAILY_G = 170.0
DAILY_XP = 10
WEEKLY_XP = 50
BOSS_XP = 250
ENDURANCE_XP = 500
LEVEL_STEP = 300

LOCK_DRIVE = "needs source: actual drive start time"
LOCK_INSTACART = "needs source: daily Instacart column"
LOCK_LABS = "needs source: lab results/calendar"
NEEDS_DATA = "needs data"

# Display-only ramp before launch, then live ramp from 2027-01-04.
RAMP_WEEKS: Tuple[Tuple[date, float], ...] = (
    (date(2026, 12, 7), 110.0),
    (date(2026, 12, 14), 110.0),
    (date(2026, 12, 21), 135.0),
    (date(2026, 12, 28), 142.0),
    (date(2027, 1, 4), 150.0),
)

BOSSES_ROAD = (
    {
        "id": "road_miniboss_0118",
        "title": "Mini-boss: 28-day at or above $144",
        "date": "2027-01-18",
        "kind": "boss",
        "threshold": 144.0,
    },
    {
        "id": "road_official_0201",
        "title": "Official hit: 28-day for 1/4–1/31 at or above $150",
        "date": "2027-02-01",
        "kind": "boss",
        "threshold": 150.0,
    },
    {
        "id": "road_endurance_0322",
        "title": "Endurance: 8 straight Mondays at or above $150 through 3/22/27",
        "date": "2027-03-22",
        "kind": "endurance",
        "threshold": 150.0,
    },
)

BOSSES_IRON = (
    {
        "id": "iron_retest_booked",
        "title": "Lab retest booked",
        "date": "2027-01-08",
        "kind": "boss",
    },
    {
        "id": "iron_labs_drawn",
        "title": "Labs drawn",
        "date": "2027-01-28",
        "kind": "boss",
    },
    {
        "id": "iron_labs_improved",
        "title": "Labs improved vs baseline",
        "date": "2027-01-28",
        "kind": "boss",
    },
)

BADGE_DEFS = (
    {"id": "first_150_day", "title": "First $150 Day", "campaign": "road"},
    {"id": "first_1050_week", "title": "First $1,050 Week", "campaign": "road"},
    {"id": "road_warrior", "title": "Road Warrior", "campaign": "road"},
    {"id": "iron_road", "title": "Iron Road", "campaign": "road"},
    {"id": "seven_good_nights", "title": "Seven Good Nights", "campaign": "iron"},
    {"id": "protein_streak_14", "title": "Protein Streak 14", "campaign": "iron"},
    {"id": "blood_drawn", "title": "Blood Drawn", "campaign": "iron", "locked": True, "lock_reason": LOCK_LABS, "date": "2027-01-28"},
    {"id": "labs_leveled", "title": "Labs Leveled", "campaign": "iron", "locked": True, "lock_reason": LOCK_LABS, "date": "2027-01-28"},
    {"id": "level_5", "title": "Level 5", "campaign": "level"},
    {"id": "level_10", "title": "Level 10", "campaign": "level"},
    {"id": "level_25", "title": "Level 25", "campaign": "level"},
)

ENDURANCE_MONDAYS = (
    date(2027, 2, 1),
    date(2027, 2, 8),
    date(2027, 2, 15),
    date(2027, 2, 22),
    date(2027, 3, 1),
    date(2027, 3, 8),
    date(2027, 3, 15),
    date(2027, 3, 22),
)


def parse_iso(value: Any) -> Optional[date]:
    text = str(value or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def daily_ramp_for(day: date) -> float:
    monday = week_monday(day)
    chosen = RAMP_WEEKS[0][1]
    for start, ramp in RAMP_WEEKS:
        if monday >= start:
            chosen = ramp
        else:
            break
    if monday >= date(2027, 1, 4):
        return 150.0
    return float(chosen)


def weekly_gate_for(week_start: date) -> float:
    return round(7.0 * daily_ramp_for(week_start), 2)


def score_weekly_gate(week_start: Any, actual_total: float) -> dict:
    """Pure weekly-gate score. Used by acceptance check 3, including pre-launch weeks."""
    start = week_start if isinstance(week_start, date) else parse_iso(week_start)
    if start is None:
        raise ValueError("week_start required")
    start = week_monday(start)
    guide = daily_ramp_for(start)
    gate = weekly_gate_for(start)
    total = float(actual_total)
    return {
        "week_start": start.isoformat(),
        "week_end": (start + timedelta(days=6)).isoformat(),
        "guide": guide,
        "gate": gate,
        "actual": total,
        "met": total + 1e-9 >= gate,
        "scored": start >= LAUNCH_DATE,
    }


def sleep_daily_hit(hours: Any) -> bool:
    try:
        return float(hours) + 1e-9 >= SLEEP_DAILY_HOURS
    except (TypeError, ValueError):
        return False


def protein_daily_hit(grams: Any) -> bool:
    try:
        return float(grams) + 1e-9 >= PROTEIN_DAILY_G
    except (TypeError, ValueError):
        return False


def weighted_xp(base: float) -> float:
    return round(float(base) * CAMPAIGN_WEIGHT, 4)


def xp_to_reach(level: int) -> int:
    if level <= 1:
        return 0
    n = int(level)
    return LEVEL_STEP * (n - 1) * n // 2


def level_from_xp(xp: float) -> dict:
    total = max(0.0, float(xp or 0))
    level = 1
    while xp_to_reach(level + 1) <= total + 1e-9:
        level += 1
        if level > 200:
            break
    floor = xp_to_reach(level)
    nxt = xp_to_reach(level + 1)
    span = max(1, nxt - floor)
    into = total - floor
    return {
        "level": level,
        "xp": round(total, 4),
        "level_floor": floor,
        "next_level_xp": nxt,
        "xp_into_level": round(into, 4),
        "xp_for_next": span,
        "progress": round(min(1.0, max(0.0, into / span)), 4),
    }


def default_config_dir() -> Path:
    cfg = (os.environ.get("RESISTANCE_DASHBOARD_CONFIG_DIR") or "").strip()
    if cfg:
        return Path(cfg).expanduser()
    return Path.home() / ".config" / "resistance-dashboard"


def gig_inbox_dir() -> Path:
    override = (os.environ.get("LIFEQUEST_GIG_INBOX") or "").strip()
    if override:
        return Path(override).expanduser()
    return default_config_dir() / "lifequest" / "gig-inbox"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None


def _as_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _pick_number(payload: dict, keys: Sequence[str]) -> Optional[float]:
    for key in keys:
        if key in payload:
            num = _as_float(payload.get(key))
            if num is not None:
                return num
    return None


def load_gig_inbox(inbox: Optional[Path] = None) -> dict:
    """Read-only snapshot of gig files. Missing/empty inbox is honest, never a crash."""
    root = Path(inbox) if inbox is not None else gig_inbox_dir()
    result = {
        "path": str(root),
        "present": False,
        "empty": True,
        "avg": None,
        "daily": [],
        "csv_header": [],
        "has_instacart_column": False,
        "weekly": [],
        "files": [],
    }
    if not root.is_dir():
        return result
    result["present"] = True
    files = sorted(p for p in root.iterdir() if p.is_file())
    result["files"] = [p.name for p in files]
    if not files:
        return result

    avg_path = root / "gig_daily_avg.json"
    if avg_path.is_file():
        payload = _read_json(avg_path)
        if isinstance(payload, dict):
            avg_28 = _pick_number(
                payload,
                (
                    "avg_28d",
                    "rolling_28d",
                    "avg28",
                    "twenty_eight_day",
                    "avg_28",
                    "payout_28d",
                    "daily_avg_28",
                ),
            )
            avg_7 = _pick_number(
                payload,
                ("avg_7d", "rolling_7d", "avg7", "seven_day", "avg_7", "payout_7d"),
            )
            as_of = str(payload.get("as_of") or payload.get("date") or payload.get("asof") or "")[:10]
            result["avg"] = {
                "avg_28d": avg_28,
                "avg_7d": avg_7,
                "as_of": as_of,
                "source_file": avg_path.name,
                "raw_keys": sorted(payload.keys()),
            }

    csv_path = root / "gig_earnings_daily.csv"
    if csv_path.is_file():
        try:
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                header = [h.strip() for h in (reader.fieldnames or []) if h]
                result["csv_header"] = header
                result["has_instacart_column"] = any(h.lower() == "instacart" for h in header)
                rows = []
                for raw in reader:
                    day = parse_iso(raw.get("date"))
                    if day is None:
                        continue
                    row = {
                        "date": day.isoformat(),
                        "total": _as_float(raw.get("total")),
                        "lyft": _as_float(raw.get("lyft")),
                        "grubhub": _as_float(raw.get("grubhub")),
                        "sum_7d": _as_float(raw.get("sum_7d")),
                        "source_file": csv_path.name,
                    }
                    if result["has_instacart_column"]:
                        insta_key = next(h for h in header if h.lower() == "instacart")
                        row["instacart"] = _as_float(raw.get(insta_key))
                    rows.append(row)
                result["daily"] = rows
        except (OSError, csv.Error, UnicodeError):
            result["daily"] = []

    weekly = []
    for path in files:
        name = path.name
        if not (name.startswith("weekly_gig_actuals_") and name.endswith(".json")):
            continue
        payload = _read_json(path)
        weekly.extend(_weekly_rows_from_payload(payload, name))
    result["weekly"] = weekly
    result["empty"] = not (result["avg"] or result["daily"] or result["weekly"])
    return result


def _weekly_rows_from_payload(payload: Any, filename: str) -> List[dict]:
    rows: List[dict] = []
    if payload is None:
        return rows
    items: List[Any]
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and isinstance(payload.get("weeks"), list):
        items = payload["weeks"]
    elif isinstance(payload, dict):
        items = [payload]
    else:
        return rows
    file_week = None
    stem = filename[len("weekly_gig_actuals_") : -len(".json")]
    file_week = parse_iso(stem)
    for item in items:
        if not isinstance(item, dict):
            continue
        start = (
            parse_iso(item.get("week_start"))
            or parse_iso(item.get("start"))
            or parse_iso(item.get("week_of"))
            or parse_iso(item.get("monday"))
            or file_week
        )
        total = _pick_number(
            item,
            ("total", "actual", "actuals", "payout", "earnings", "week_total", "amount"),
        )
        if start is None or total is None:
            continue
        start = week_monday(start)
        rows.append(
            {
                "week_start": start.isoformat(),
                "week_end": (start + timedelta(days=6)).isoformat(),
                "total": float(total),
                "source_file": filename,
            }
        )
    return rows


def _index_daily(rows: Sequence[dict]) -> Dict[str, dict]:
    return {str(r.get("date")): r for r in rows if r.get("date")}


def _index_weekly(rows: Sequence[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for row in rows:
        key = str(row.get("week_start") or "")
        if key:
            out[key] = row
    return out


def _grant(
    *,
    campaign: str,
    quest_id: str,
    period_key: str,
    base_xp: float,
    source_kind: str,
    source_ref: str,
    source_date: Optional[str],
) -> dict:
    return {
        "grant_id": f"{quest_id}:{period_key}",
        "campaign": campaign,
        "quest_id": quest_id,
        "period_key": period_key,
        "base_xp": float(base_xp),
        "weight": CAMPAIGN_WEIGHT,
        "xp": weighted_xp(base_xp),
        "source_kind": source_kind,
        "source_ref": source_ref,
        "source_date": source_date,
    }


def _daterange(start: date, end: date) -> Iterable[date]:
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


def _sleep_by_date(rows: Sequence[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for row in rows or []:
        day = str(row.get("date") or "")[:10]
        if not day:
            continue
        hours = _as_float(row.get("sleep_hours"))
        if hours is None:
            continue
        prev = out.get(day)
        if prev is None or hours > float(prev.get("sleep_hours") or 0):
            out[day] = {"date": day, "sleep_hours": hours, "record_id": row.get("record_id") or f"sleep:{day}"}
    return out


def _protein_by_date(nutrition: Sequence[dict], food_logs: Sequence[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for row in nutrition or []:
        day = str(row.get("date") or "")[:10]
        grams = _as_float(row.get("protein_g"))
        if not day or grams is None:
            continue
        out[day] = {
            "date": day,
            "protein_g": grams,
            "record_id": row.get("record_id") or f"nutrition:{day}",
        }
    food_sum: Dict[str, float] = {}
    food_ids: Dict[str, str] = {}
    for row in food_logs or []:
        day = str(row.get("date") or "")[:10]
        grams = _as_float(row.get("protein_g"))
        if not day or grams is None:
            continue
        food_sum[day] = food_sum.get(day, 0.0) + grams
        rid = row.get("log_id") or row.get("record_id")
        if rid and day not in food_ids:
            food_ids[day] = str(rid)
    for day, grams in food_sum.items():
        if day not in out:
            out[day] = {
                "date": day,
                "protein_g": grams,
                "record_id": food_ids.get(day) or f"food_logs:{day}",
            }
    return out


def _sessions_by_date(sessions: Sequence[dict]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for row in sessions or []:
        day = str(row.get("date") or "")[:10]
        if not day:
            continue
        status = str(row.get("status") or "").strip().lower()
        if status in ("missed", "in_progress"):
            continue
        exercises = row.get("exercises") or []
        if not exercises and status not in ("complete", "partial", ""):
            continue
        if not exercises and not row.get("session_type"):
            continue
        out.setdefault(day, []).append(row)
    return out


def _plan_for(plans: Dict[str, dict], day: str) -> Optional[dict]:
    plan = plans.get(day) if isinstance(plans, dict) else None
    return plan if isinstance(plan, dict) else None


def _plan_is_training(plan: Optional[dict]) -> bool:
    if not isinstance(plan, dict):
        return False
    if plan.get("is_rest_day"):
        return False
    exercises = plan.get("exercises") or plan.get("plan_exercises") or []
    return bool(exercises)


def _session_record_id(session: dict) -> str:
    for key in ("submission_id", "id", "record_id"):
        val = session.get(key)
        if val:
            return f"session:{val}"
    return f"session:{session.get('date')}:{session.get('session_type') or 'logged'}"


def score_sources(sources: dict, *, today: Optional[str] = None) -> dict:
    """Score quests from in-memory sources. Does not write."""
    today_d = parse_iso(today) or parse_iso(local_today_iso()) or date.today()
    today_s = today_d.isoformat()
    gig = sources.get("gig") if isinstance(sources.get("gig"), dict) else locked_gig_payload()
    gig_lock = str(gig.get("lock_reason") or "")
    sleep_map = _sleep_by_date(sources.get("sleep") or [])
    protein_map = _protein_by_date(sources.get("nutrition") or [], sources.get("food_logs") or [])
    sessions_map = _sessions_by_date(sources.get("sessions") or [])
    plans = sources.get("plans") if isinstance(sources.get("plans"), dict) else {}
    mcp_missing = sources.get("mcp_missing") if isinstance(sources.get("mcp_missing"), list) else []

    gig_missing = (not gig.get("present")) or bool(gig.get("empty"))
    daily_ix = _index_daily(gig.get("daily") or [])
    weekly_ix = _index_weekly(gig.get("weekly") or [])
    avg = gig.get("avg") if isinstance(gig.get("avg"), dict) else None
    has_instacart = bool(gig.get("has_instacart_column"))

    grants: List[dict] = []
    history_start = date(2026, 12, 7)
    score_end = today_d

    # Daily gig payout + optional Instacart, scored only on/after launch.
    for day in _daterange(history_start, score_end):
        day_s = day.isoformat()
        ramp = daily_ramp_for(day)
        row = daily_ix.get(day_s)
        if day >= LAUNCH_DATE and row and row.get("total") is not None:
            if float(row["total"]) + 1e-9 >= ramp:
                grants.append(
                    _grant(
                        campaign="road",
                        quest_id="road_day_payout",
                        period_key=day_s,
                        base_xp=DAILY_XP,
                        source_kind="file",
                        source_ref=f"{row.get('source_file') or 'gig_earnings_daily.csv'}:{day_s}",
                        source_date=day_s,
                    )
                )
        if day >= LAUNCH_DATE and has_instacart and row and row.get("instacart") is not None:
            if float(row["instacart"]) > 0:
                grants.append(
                    _grant(
                        campaign="road",
                        quest_id="road_instacart",
                        period_key=day_s,
                        base_xp=DAILY_XP,
                        source_kind="file",
                        source_ref=f"{row.get('source_file') or 'gig_earnings_daily.csv'}:{day_s}:instacart",
                        source_date=day_s,
                    )
                )

        if day >= LAUNCH_DATE:
            sleep_row = sleep_map.get(day_s)
            if sleep_row and sleep_daily_hit(sleep_row["sleep_hours"]):
                grants.append(
                    _grant(
                        campaign="iron",
                        quest_id="iron_sleep",
                        period_key=day_s,
                        base_xp=DAILY_XP,
                        source_kind="fitdash",
                        source_ref=str(sleep_row["record_id"]),
                        source_date=day_s,
                    )
                )
            protein_row = protein_map.get(day_s)
            if protein_row and protein_daily_hit(protein_row["protein_g"]):
                grants.append(
                    _grant(
                        campaign="iron",
                        quest_id="iron_protein",
                        period_key=day_s,
                        base_xp=DAILY_XP,
                        source_kind="fitdash",
                        source_ref=str(protein_row["record_id"]),
                        source_date=day_s,
                    )
                )
            plan = _plan_for(plans, day_s)
            if _plan_is_training(plan) and sessions_map.get(day_s):
                sess = sessions_map[day_s][0]
                grants.append(
                    _grant(
                        campaign="iron",
                        quest_id="iron_training",
                        period_key=day_s,
                        base_xp=DAILY_XP,
                        source_kind="fitdash",
                        source_ref=_session_record_id(sess),
                        source_date=day_s,
                    )
                )

    # Weekly gates: Mondays. Official actuals for gig. Iron Body from FitDash.
    monday = week_monday(history_start)
    last_monday = week_monday(today_d)
    while monday <= last_monday:
        week_end = monday + timedelta(days=6)
        week_s = monday.isoformat()
        weekly_row = weekly_ix.get(week_s)
        if weekly_row is not None:
            scored = score_weekly_gate(monday, float(weekly_row["total"]))
            if monday >= LAUNCH_DATE and scored["met"] and week_end <= today_d:
                grants.append(
                    _grant(
                        campaign="road",
                        quest_id="road_weekly_gate",
                        period_key=week_s,
                        base_xp=WEEKLY_XP,
                        source_kind="file",
                        source_ref=f"{weekly_row.get('source_file')}:{week_s}",
                        source_date=week_s,
                    )
                )
        if monday >= LAUNCH_DATE and week_end <= today_d:
            nights = []
            missing_sleep = False
            for d in _daterange(monday, week_end):
                row = sleep_map.get(d.isoformat())
                if not row:
                    missing_sleep = True
                    break
                nights.append(float(row["sleep_hours"]))
            if not missing_sleep and nights and (sum(nights) / len(nights)) + 1e-9 >= SLEEP_WEEKLY_AVG:
                grants.append(
                    _grant(
                        campaign="iron",
                        quest_id="iron_weekly_sleep",
                        period_key=week_s,
                        base_xp=WEEKLY_XP,
                        source_kind="fitdash",
                        source_ref=f"sleep:{week_s}:{(week_end).isoformat()}",
                        source_date=week_end.isoformat(),
                    )
                )
            planned_days = []
            missed_plan = False
            for d in _daterange(monday, week_end):
                ds = d.isoformat()
                if _plan_is_training(_plan_for(plans, ds)):
                    planned_days.append(ds)
                    if not sessions_map.get(ds):
                        missed_plan = True
            if planned_days and not missed_plan:
                grants.append(
                    _grant(
                        campaign="iron",
                        quest_id="iron_weekly_training",
                        period_key=week_s,
                        base_xp=WEEKLY_XP,
                        source_kind="fitdash",
                        source_ref=f"workout_plan:{week_s}",
                        source_date=week_end.isoformat(),
                    )
                )
        monday += timedelta(days=7)

    avg_28 = None if not avg else avg.get("avg_28d")
    avg_file = (avg or {}).get("source_file") or "gig_daily_avg.json"
    avg_date = (avg or {}).get("as_of") or today_s

    if today_d >= date(2027, 1, 18) and avg_28 is not None and float(avg_28) + 1e-9 >= 144.0:
        grants.append(
            _grant(
                campaign="road",
                quest_id="road_miniboss_0118",
                period_key="2027-01-18",
                base_xp=BOSS_XP,
                source_kind="file",
                source_ref=f"{avg_file}:{avg_date}",
                source_date=str(avg_date),
            )
        )
    if today_d >= date(2027, 2, 1) and avg_28 is not None and float(avg_28) + 1e-9 >= 150.0:
        grants.append(
            _grant(
                campaign="road",
                quest_id="road_official_0201",
                period_key="2027-02-01",
                base_xp=BOSS_XP,
                source_kind="file",
                source_ref=f"{avg_file}:{avg_date}",
                source_date=str(avg_date),
            )
        )

    monday_hits = []
    for mon in ENDURANCE_MONDAYS:
        week_end = mon + timedelta(days=6)
        row = weekly_ix.get(mon.isoformat())
        hit = bool(row) and float(row["total"]) + 1e-9 >= weekly_gate_for(mon) and week_end <= today_d
        # Endurance is Mondays at or above $150/day → weekly gate $1,050.
        monday_hits.append(hit)
    if today_d >= date(2027, 3, 22) and all(monday_hits):
        last = weekly_ix.get("2027-03-22") or {}
        grants.append(
            _grant(
                campaign="road",
                quest_id="road_endurance_0322",
                period_key="2027-03-22",
                base_xp=ENDURANCE_XP,
                source_kind="file",
                source_ref=f"{last.get('source_file') or 'weekly_gig_actuals'}:2027-03-22",
                source_date="2027-03-22",
            )
        )

    # Deduplicate grant ids (recompute safety).
    uniq: Dict[str, dict] = {}
    for g in grants:
        uniq[g["grant_id"]] = g
    grants = [uniq[k] for k in sorted(uniq)]

    total_xp = round(sum(g["xp"] for g in grants), 4)
    level = level_from_xp(total_xp)

    badges_earned = _badges_from_grants(grants, sleep_map, protein_map, today_d, level["level"])

    view = _build_view(
        today=today_d,
        gig=gig,
        gig_lock=gig_lock,
        gig_missing=gig_missing,
        daily_ix=daily_ix,
        weekly_ix=weekly_ix,
        avg=avg,
        has_instacart=has_instacart,
        sleep_map=sleep_map,
        protein_map=protein_map,
        sessions_map=sessions_map,
        plans=plans,
        mcp_missing=mcp_missing,
        grants=grants,
        badges_earned=badges_earned,
        level=level,
    )
    view["grants"] = grants
    view["badge_unlocks"] = badges_earned
    return view


def _badges_from_grants(
    grants: Sequence[dict],
    sleep_map: Dict[str, dict],
    protein_map: Dict[str, dict],
    today: date,
    level: int,
) -> List[dict]:
    ids = {g["quest_id"] for g in grants}
    earned: List[dict] = []

    def add(badge_id: str, campaign: str, source_ref: str) -> None:
        earned.append({"badge_id": badge_id, "campaign": campaign, "source_ref": source_ref})

    day_hits = [g for g in grants if g["quest_id"] == "road_day_payout"]
    # First $150 Day: a scored day whose ramp is $150 (launch onward).
    for g in day_hits:
        day = parse_iso(g["period_key"])
        if day and daily_ramp_for(day) >= 150.0:
            add("first_150_day", "road", g["source_ref"])
            break
    week_hits = [g for g in grants if g["quest_id"] == "road_weekly_gate"]
    for g in week_hits:
        start = parse_iso(g["period_key"])
        if start and weekly_gate_for(start) + 1e-9 >= 1050.0:
            add("first_1050_week", "road", g["source_ref"])
            break
    if "road_official_0201" in ids:
        g = next(x for x in grants if x["quest_id"] == "road_official_0201")
        add("road_warrior", "road", g["source_ref"])
    if "road_endurance_0322" in ids:
        g = next(x for x in grants if x["quest_id"] == "road_endurance_0322")
        add("iron_road", "road", g["source_ref"])

    # Seven Good Nights: any launch-or-later 7-night window averaging >= 8.0.
    if today >= LAUNCH_DATE:
        start = LAUNCH_DATE
        while start + timedelta(days=6) <= today:
            window = [start + timedelta(days=i) for i in range(7)]
            hours = []
            ok = True
            for d in window:
                row = sleep_map.get(d.isoformat())
                if not row:
                    ok = False
                    break
                hours.append(float(row["sleep_hours"]))
            if ok and (sum(hours) / 7.0) + 1e-9 >= SLEEP_WEEKLY_AVG:
                add("seven_good_nights", "iron", f"sleep:{start.isoformat()}")
                break
            start += timedelta(days=1)

        # Protein Streak 14: 14 consecutive scored days at or above 170 g.
        streak = 0
        for d in _daterange(LAUNCH_DATE, today):
            row = protein_map.get(d.isoformat())
            if row and protein_daily_hit(row["protein_g"]):
                streak += 1
                if streak >= 14:
                    add("protein_streak_14", "iron", str(row["record_id"]))
                    break
            else:
                streak = 0

    if level >= 5:
        add("level_5", "level", f"level:{level}")
    if level >= 10:
        add("level_10", "level", f"level:{level}")
    if level >= 25:
        add("level_25", "level", f"level:{level}")
    return earned


def _quest_card(
    *,
    quest_id: str,
    title: str,
    campaign: str,
    status: str,
    detail: str = "",
    lock_reason: str = "",
    xp: float = 0,
    date_s: str = "",
) -> dict:
    card = {
        "id": quest_id,
        "title": title,
        "campaign": campaign,
        "status": status,
        "detail": detail,
        "xp": xp,
        "date": date_s,
    }
    if lock_reason:
        card["lock_reason"] = lock_reason
        card["status"] = "locked"
    return card


def _build_view(**kw) -> dict:
    today: date = kw["today"]
    today_s = today.isoformat()
    gig = kw["gig"]
    gig_lock = str(kw.get("gig_lock") or gig.get("lock_reason") or "")
    gig_missing = kw["gig_missing"]
    daily_ix = kw["daily_ix"]
    weekly_ix = kw["weekly_ix"]
    avg = kw["avg"]
    has_instacart = kw["has_instacart"]
    sleep_map = kw["sleep_map"]
    protein_map = kw["protein_map"]
    sessions_map = kw["sessions_map"]
    plans = kw["plans"]
    mcp_missing = kw.get("mcp_missing") or []
    grants = kw["grants"]
    badges_earned = kw["badges_earned"]
    level = kw["level"]
    grant_ids = {g["grant_id"] for g in grants}

    ramp = daily_ramp_for(today)
    today_row = daily_ix.get(today_s)
    sleep_row = sleep_map.get(today_s)
    protein_row = protein_map.get(today_s)
    plan = _plan_for(plans, today_s)

    today_quests: List[dict] = []

    today_quests.append(
        _quest_card(
            quest_id="road_drive_block",
            title="Drive block starts on time",
            campaign="road",
            status="locked",
            lock_reason=LOCK_DRIVE,
            date_s=today_s,
        )
    )
    if gig_lock:
        today_quests.append(
            _quest_card(
                quest_id="road_day_payout",
                title=f"Day payout at or above ${ramp:.0f}",
                campaign="road",
                status="locked",
                lock_reason=gig_lock,
                date_s=today_s,
            )
        )
    elif gig_missing:
        today_quests.append(
            _quest_card(
                quest_id="road_day_payout",
                title=f"Day payout at or above ${ramp:.0f}",
                campaign="road",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=today_s,
            )
        )
    else:
        total = None if not today_row else today_row.get("total")
        done = f"road_day_payout:{today_s}" in grant_ids
        detail = NEEDS_DATA if total is None else f"${float(total):.2f} vs ${ramp:.0f} ramp"
        today_quests.append(
            _quest_card(
                quest_id="road_day_payout",
                title=f"Day payout at or above ${ramp:.0f}",
                campaign="road",
                status="done" if done else ("needs_data" if total is None else "open"),
                detail=detail,
                xp=weighted_xp(DAILY_XP) if done else 0,
                date_s=today_s,
            )
        )

    if gig_lock:
        today_quests.append(
            _quest_card(
                quest_id="road_instacart",
                title="Instacart payout today",
                campaign="road",
                status="locked",
                lock_reason=gig_lock,
                date_s=today_s,
            )
        )
    elif not has_instacart:
        today_quests.append(
            _quest_card(
                quest_id="road_instacart",
                title="Instacart payout today",
                campaign="road",
                status="locked",
                lock_reason=LOCK_INSTACART,
                date_s=today_s,
            )
        )
    elif gig_missing:
        today_quests.append(
            _quest_card(
                quest_id="road_instacart",
                title="Instacart payout today",
                campaign="road",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=today_s,
            )
        )
    else:
        insta = None if not today_row else today_row.get("instacart")
        done = f"road_instacart:{today_s}" in grant_ids
        today_quests.append(
            _quest_card(
                quest_id="road_instacart",
                title="Instacart payout today",
                campaign="road",
                status="done" if done else ("needs_data" if insta is None else "open"),
                detail=NEEDS_DATA if insta is None else f"${float(insta):.2f}",
                xp=weighted_xp(DAILY_XP) if done else 0,
                date_s=today_s,
            )
        )

    if sleep_row:
        done = f"iron_sleep:{today_s}" in grant_ids
        today_quests.append(
            _quest_card(
                quest_id="iron_sleep",
                title="Sleep at least 7.5 h",
                campaign="iron",
                status="done" if done else "open",
                detail=f"{float(sleep_row['sleep_hours']):.2f} h",
                xp=weighted_xp(DAILY_XP) if done else 0,
                date_s=today_s,
            )
        )
    else:
        today_quests.append(
            _quest_card(
                quest_id="iron_sleep",
                title="Sleep at least 7.5 h",
                campaign="iron",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=today_s,
            )
        )

    if protein_row:
        done = f"iron_protein:{today_s}" in grant_ids
        today_quests.append(
            _quest_card(
                quest_id="iron_protein",
                title="Protein at least 170 g logged",
                campaign="iron",
                status="done" if done else "open",
                detail=f"{float(protein_row['protein_g']):.0f} g",
                xp=weighted_xp(DAILY_XP) if done else 0,
                date_s=today_s,
            )
        )
    else:
        today_quests.append(
            _quest_card(
                quest_id="iron_protein",
                title="Protein at least 170 g logged",
                campaign="iron",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=today_s,
            )
        )

    training_unavailable = any(
        item in mcp_missing
        for item in (
            "needs data: get_workout_plans unavailable",
            "needs data: fitdash_logs unavailable",
            "needs source: fitdash-mcp get_workout_plans",
            "needs source: fitdash-mcp get_recent_workouts",
            "needs source: fitdash-mcp fitdash_logs",
            "needs data: fitdash-mcp unavailable",
        )
    )
    if training_unavailable and not _plan_is_training(plan):
        detail = "needs data: get_workout_plans unavailable"
        if "needs data: fitdash_logs unavailable" in mcp_missing and "needs data: get_workout_plans unavailable" not in mcp_missing:
            detail = "needs data: fitdash_logs unavailable"
        today_quests.append(
            _quest_card(
                quest_id="iron_training",
                title="Planned training session logged",
                campaign="iron",
                status="needs_data",
                detail=detail,
                date_s=today_s,
            )
        )
    elif _plan_is_training(plan):
        done = f"iron_training:{today_s}" in grant_ids
        today_quests.append(
            _quest_card(
                quest_id="iron_training",
                title="Planned training session logged",
                campaign="iron",
                status="done" if done else "open",
                detail="logged" if sessions_map.get(today_s) else "planned, not logged yet",
                xp=weighted_xp(DAILY_XP) if done else 0,
                date_s=today_s,
            )
        )
    else:
        today_quests.append(
            _quest_card(
                quest_id="iron_training",
                title="Planned training session logged",
                campaign="iron",
                status="open",
                detail="no planned training session",
                date_s=today_s,
            )
        )

    week_start = week_monday(today)
    week_s = week_start.isoformat()
    weekly_quests: List[dict] = []
    gate = weekly_gate_for(week_start)
    weekly_row = weekly_ix.get(week_s)
    if gig_lock:
        weekly_quests.append(
            _quest_card(
                quest_id="road_weekly_gate",
                title=f"Week at or above ${gate:.0f}",
                campaign="road",
                status="locked",
                lock_reason=gig_lock,
                date_s=week_s,
            )
        )
    elif gig_missing:
        weekly_quests.append(
            _quest_card(
                quest_id="road_weekly_gate",
                title=f"Week at or above ${gate:.0f}",
                campaign="road",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=week_s,
            )
        )
    elif weekly_row is None:
        weekly_quests.append(
            _quest_card(
                quest_id="road_weekly_gate",
                title=f"Week at or above ${gate:.0f}",
                campaign="road",
                status="needs_data",
                detail=NEEDS_DATA,
                date_s=week_s,
            )
        )
    else:
        scored = score_weekly_gate(week_start, float(weekly_row["total"]))
        done = f"road_weekly_gate:{week_s}" in grant_ids
        weekly_quests.append(
            _quest_card(
                quest_id="road_weekly_gate",
                title=f"Week at or above ${gate:.0f}",
                campaign="road",
                status="done" if done else ("open" if week_start >= LAUNCH_DATE else "display"),
                detail=f"${float(weekly_row['total']):.2f} vs ${gate:.0f} gate"
                + ("" if scored["scored"] else " · display only, not scored"),
                xp=weighted_xp(WEEKLY_XP) if done else 0,
                date_s=week_s,
            )
        )

    weekly_quests.append(
        _quest_card(
            quest_id="iron_weekly_sleep",
            title="7-night sleep average at least 8.0 h",
            campaign="iron",
            status="done" if f"iron_weekly_sleep:{week_s}" in grant_ids else "open",
            detail=_week_sleep_detail(sleep_map, week_start, today),
            xp=weighted_xp(WEEKLY_XP) if f"iron_weekly_sleep:{week_s}" in grant_ids else 0,
            date_s=week_s,
        )
    )
    weekly_quests.append(
        _quest_card(
            quest_id="iron_weekly_training",
            title="All planned sessions done",
            campaign="iron",
            status="done" if f"iron_weekly_training:{week_s}" in grant_ids else "open",
            detail="from FitDash planner + logged sessions",
            xp=weighted_xp(WEEKLY_XP) if f"iron_weekly_training:{week_s}" in grant_ids else 0,
            date_s=week_s,
        )
    )

    bosses: List[dict] = []
    avg_28 = None if not avg else avg.get("avg_28d")
    for boss in BOSSES_ROAD:
        due = parse_iso(boss["date"])
        status = "upcoming"
        detail = ""
        if gig_lock:
            status = "locked"
            detail = gig_lock
        elif gig_missing or avg_28 is None:
            status = "needs_data"
            detail = NEEDS_DATA
        elif due and today >= due:
            done = f"{boss['id']}:{boss['date']}" in grant_ids
            status = "done" if done else "open"
            detail = f"28-day ${float(avg_28):.2f}"
        else:
            detail = f"due {boss['date']}"
        card = {
            "id": boss["id"],
            "title": boss["title"],
            "campaign": "road",
            "date": boss["date"],
            "status": status,
            "detail": detail,
            "kind": boss["kind"],
        }
        if gig_lock:
            card["lock_reason"] = gig_lock
        bosses.append(card)
    for boss in BOSSES_IRON:
        bosses.append(
            {
                "id": boss["id"],
                "title": boss["title"],
                "campaign": "iron",
                "date": boss["date"],
                "status": "locked",
                "lock_reason": LOCK_LABS,
                "detail": boss["date"],
                "kind": boss["kind"],
            }
        )

    earned_ids = {b["badge_id"] for b in badges_earned}
    badges = []
    for spec in BADGE_DEFS:
        locked = bool(spec.get("locked"))
        unlocked = (not locked) and spec["id"] in earned_ids
        card = {
            "id": spec["id"],
            "title": spec["title"],
            "campaign": spec["campaign"],
            "unlocked": unlocked,
            "status": "locked" if locked else ("unlocked" if unlocked else "locked_progress"),
        }
        if spec.get("date"):
            card["date"] = spec["date"]
        if locked:
            card["lock_reason"] = spec.get("lock_reason") or LOCK_LABS
            card["status"] = "locked"
        badges.append(card)

    ramp_rows = []
    for start, daily in RAMP_WEEKS:
        ramp_rows.append(
            {
                "week_start": start.isoformat(),
                "daily": daily,
                "weekly_gate": round(7.0 * daily, 2),
                "scored": start >= LAUNCH_DATE,
            }
        )
    # Live ramp continues after the last listed week.
    if week_monday(today) > RAMP_WEEKS[-1][0]:
        live_monday = week_monday(today)
        if not any(r["week_start"] == live_monday.isoformat() for r in ramp_rows):
            ramp_rows.append(
                {
                    "week_start": live_monday.isoformat(),
                    "daily": 150.0,
                    "weekly_gate": 1050.0,
                    "scored": True,
                }
            )

    display_weeks = []
    for start, _daily in RAMP_WEEKS:
        if start >= LAUNCH_DATE:
            continue
        row = weekly_ix.get(start.isoformat())
        if row:
            display_weeks.append(score_weekly_gate(start, float(row["total"])))

    return {
        "ok": True,
        "today": today_s,
        "launch": LAUNCH_DATE.isoformat(),
        "campaigns": [
            {"id": "road", "title": "The $150 Road"},
            {"id": "iron", "title": "Iron Body"},
        ],
        "xp": level["xp"],
        "level": level["level"],
        "progress": level,
        "gig": {
            "inbox": gig.get("path"),
            "needs_data": gig_missing,
            "avg_28d": None if not avg else avg.get("avg_28d"),
            "avg_7d": None if not avg else avg.get("avg_7d"),
            "avg_as_of": None if not avg else avg.get("as_of"),
            "avg_source": gig_lock or (None if not avg else avg.get("source_file")),
            "has_instacart_column": has_instacart,
        },
        "today_quests": today_quests,
        "weekly_quests": weekly_quests,
        "bosses": bosses,
        "badges": badges,
        "ramp": ramp_rows,
        "display_weeks": display_weeks,
        "weight": CAMPAIGN_WEIGHT,
    }


def _week_sleep_detail(sleep_map: Dict[str, dict], week_start: date, today: date) -> str:
    hours = []
    end = min(today, week_start + timedelta(days=6))
    for d in _daterange(week_start, end):
        row = sleep_map.get(d.isoformat())
        if row:
            hours.append(float(row["sleep_hours"]))
    if not hours:
        return NEEDS_DATA
    avg = sum(hours) / len(hours)
    return f"{avg:.2f} h avg over {len(hours)} night(s)"


def locked_gig_payload() -> dict:
    from .lifequest_mcp import locked_gig

    return locked_gig()


def load_fitdash_sources(user_id: str = "") -> dict:
    """Load scoring inputs through MCP. Does not read FitDash stores directly."""
    from .lifequest_mcp import load_sources_via_mcp

    return load_sources_via_mcp(user_id)


def recompute(user_id: str = "", *, sources: Optional[dict] = None, today: Optional[str] = None) -> dict:
    """Recompute XP from sources, persist ledger + badges, return the view."""
    payload = sources if sources is not None else load_fitdash_sources(user_id)
    view = score_sources(payload, today=today)
    replace_ledger(user_id, view.get("grants") or [])
    unlock_badges(user_id, view.get("badge_unlocks") or [])
    stored_badges = {b["badge_id"]: b for b in load_badges(user_id)}
    for card in view.get("badges") or []:
        if card.get("status") == "locked" and card.get("lock_reason"):
            continue
        if card["id"] in stored_badges:
            card["unlocked"] = True
            card["status"] = "unlocked"
            card["unlocked_at"] = stored_badges[card["id"]].get("unlocked_at")
    view["ledger"] = load_ledger(user_id)
    view["xp"] = ledger_total(user_id)
    view["progress"] = level_from_xp(view["xp"])
    view["level"] = view["progress"]["level"]
    view["badge_rows"] = load_badges(user_id)
    return view


def build_lifequest_view(user_id: str = "", *, today: Optional[str] = None) -> dict:
    return recompute(user_id, today=today)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="FitDash Life Quest recompute")
    parser.add_argument("command", nargs="?", default="recompute", choices=("recompute", "show"))
    parser.add_argument("--user", default=os.environ.get("FITDASH_USER_ID") or "local")
    parser.add_argument("--today", default="")
    args = parser.parse_args(list(argv) if argv is not None else None)
    view = recompute(args.user, today=args.today or None)
    slim = {
        "ok": True,
        "today": view.get("today"),
        "xp": view.get("xp"),
        "level": view.get("level"),
        "grants": len(view.get("ledger") or []),
        "badges": [b.get("badge_id") for b in (view.get("badge_rows") or [])],
        "inbox": (view.get("gig") or {}).get("inbox"),
        "avg_28d": (view.get("gig") or {}).get("avg_28d"),
    }
    print(json.dumps(slim, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
