"""Exercise catalog + daily workout plan generation (mirror of meal planner).

Volume framework (Dean Turner / DeanTTraining — balanced hypertrophy):
  - You do **not** need 10–20 working sets per muscle per week.
  - Aim roughly **4–8 hard sets per major muscle group per week**, counting
    compound **overlap** (e.g. RDL credits hams + glutes).
  - Heavy priority on 1–2 muscles is fine; others drop toward a maintenance dose
    only on the legacy focus path.
  - The equal ramp sends every major muscle toward ~10 on the same rate limit.
    It does not use a focus list or the maintenance drop.
  - Productive work is capped per session and per microcycle — high per-muscle
    volume crowds out the rest of the body.
  Source framing: https://x.com/DeanTTraining/status/2081501543510028437
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .assisted_load import (
    _reduce_assistance,
    assisted_plan_fields,
    catalog_is_assisted,
)
from .models import ExerciseEntry, Session, SetEntry
from .rx_format import format_rx

CATALOG_PATH = "fitness/exercises/catalog.json"
GOALS_PATH = "fitness/exercises/goals.json"
EQUIPMENT_PATH = "fitness/exercises/equipment.json"

# Implements that carry a load (DB max/hand, bar + plates, cable/machine stack).
LOAD_EQUIPMENT_TAGS = frozenset(
    {
        "dumbbells",
        "barbell",
        "cable",
        "machine",
        "smith_machine",
        "leg_press",
        "lat_pulldown",
        "assisted_pullup",
        "fitbench",
    }
)

# Double progression (#954). Class band beats the catalog rep_range.
# Hitting the top of the band adds one step and resets to the bottom.
COMPOUND_REP_BAND = (5, 9)
ISOLATION_REP_BAND = (8, 15)

# Used when an inventory row for that tag has no max_weight_lbs.
LIBRARY_LOAD_CAPS = {
    "dumbbells": 50.0,
    "fitbench": 30.0,
}

# Never-logged LLM loads (#1062). Empty bar, one light pin, or a light DB.
# A model guess above this ceiling is capped. History uses prescribe() instead.
NEW_LIFT_LOAD_CAP_LBS = {
    "db": 15.0,
    "pin": 45.0,
    "bar": 45.0,
    "unknown": 45.0,
}

LOWER_BODY_MUSCLES = frozenset(
    {"quads", "hamstrings", "glutes", "calves", "adductors", "abductors", "hip_flexors"}
)
PIN_LOAD_TAGS = frozenset(
    {"cable", "machine", "lat_pulldown", "leg_press", "assisted_pullup"}
)
BAR_LOAD_TAGS = frozenset({"barbell", "smith_machine"})
DB_LOAD_TAGS = frozenset({"dumbbells", "fitbench"})

# One scoreboard for the planner, the Trends tile, and the body map.
# Front / side / rear delts and lower back stay separate. Nothing here
# aliases those tags into a lumped delts or mid-back bucket.
MAJOR_MUSCLES: Tuple[str, ...] = (
    "chest",
    "front_delts",
    "side_delts",
    "rear_delts",
    "lats",
    "mid_upper_back",
    "traps",
    "biceps",
    "triceps",
    "quads",
    "hamstrings",
    "glutes",
    "calves",
    "abs",
    "lower_back",
    "adductors",
    "abductors",
)
# Groups that get a 1-set slot when the week is still at 0 and the
# 14-set cap has room. Compounds stay. The cap is not raised for them.
ZERO_COVERAGE_GROUPS: Tuple[str, ...] = (
    "abs",
    "side_delts",
    "rear_delts",
    "adductors",
    "abductors",
    "lats",
    "lower_back",
)

# Catalog / log muscle tags → major group
MUSCLE_ALIASES: Dict[str, str] = {
    "chest": "chest",
    "pecs": "chest",
    "pectorals": "chest",
    "back": "mid_upper_back",
    "mid_upper_back": "mid_upper_back",
    "upper_back": "mid_upper_back",
    "mid_back": "mid_upper_back",
    "rhomboids": "mid_upper_back",
    "lats": "lats",
    "lat": "lats",
    "latissimus": "lats",
    "delts": "front_delts",
    "delt": "front_delts",
    "shoulders": "front_delts",
    "shoulder": "front_delts",
    "rear_delts": "rear_delts",
    "rear_delt": "rear_delts",
    "side_delts": "side_delts",
    "side_delt": "side_delts",
    "lateral_delts": "side_delts",
    "front_delts": "front_delts",
    "front_delt": "front_delts",
    "biceps": "biceps",
    "bis": "biceps",
    "bicep": "biceps",
    "triceps": "triceps",
    "tris": "triceps",
    "tricep": "triceps",
    "quads": "quads",
    "quad": "quads",
    "quadriceps": "quads",
    "hamstrings": "hamstrings",
    "hams": "hamstrings",
    "ham": "hamstrings",
    "calves": "calves",
    "calf": "calves",
    "glutes": "glutes",
    "glute": "glutes",
    "adductors": "adductors",
    "adductor": "adductors",
    "abductors": "abductors",
    "abductor": "abductors",
    "glute_med": "glutes",
    "hip_flexors": "hip_flexors",
    "hip_flexor": "hip_flexors",
    "abs": "abs",
    "core": "abs",
    "traps": "traps",
    "trapezius": "traps",
    "lower_back": "lower_back",
    "erectors": "lower_back",
    "forearms": "biceps",  # small carry; not its own weekly target
}

VOLUME_FRAMEWORK = {
    "id": "dean_t_balanced_4_8",
    "label": "Balanced volume (≈4–8 sets/muscle/week)",
    "source": "https://x.com/DeanTTraining/status/2081501543510028437",
    "summary": (
        "Hard sets ~4–8 per major muscle per week with compound overlap counted; "
        "10–20+/muscle is usually unnecessary and exceeds productive weekly capacity. "
        "Prioritize 1–2 muscles only by putting others at maintenance."
    ),
}

# Primary majors shown for a PPL session day (UI filter; weekly credits still
# accumulate for the full body). Catalog session_types map into these buckets.
SESSION_MUSCLES: Dict[str, Tuple[str, ...]] = {
    "push": ("chest", "front_delts", "side_delts", "triceps", "traps"),
    "pull": ("mid_upper_back", "lats", "rear_delts", "biceps", "traps", "lower_back"),
    "legs": (
        "quads",
        "hamstrings",
        "glutes",
        "calves",
        "adductors",
        "abductors",
        "abs",
        "lower_back",
    ),
}

# Hip flexion stays a hand log. Adduction and abduction are programmed
# isolations on a legs day when that group is under target and the cap
# has room.
HAND_ONLY_PATTERNS = frozenset({"hip_flexion"})


def _hand_only_pattern(ex: dict) -> bool:
    return str(ex.get("movement_pattern") or "").strip().lower() in HAND_ONLY_PATTERNS

DEFAULT_GOALS = {
    "split": "ppl",
    "rotation": ["push", "pull", "legs"],
    "goal": "strength_hypertrophy",
    "sessions_per_week_target": 5,
    "exercises_per_session": 5,
    "prefer_compounds_first": True,
    "progression": "double_progression",
    "notes": "",
    "focus_muscles": [],
    # When true (default), each plan gen picks lagging muscles from logs and
    # applies them as focus for volume bands + exercise selection — no Ask needed.
    # Set false + explicit focus_muscles for a manual pin.
    "auto_focus_muscles": True,
    "rest_if_recovery_below": 40,
    # DeanT volume framework
    "volume_framework": VOLUME_FRAMEWORK["id"],
    "sets_per_muscle_week_min": 4,
    "sets_per_muscle_week_max": 8,
    "sets_per_muscle_week_priority_max": 10,
    "maintenance_sets_per_muscle_week": 3,
    # Equal ~10 ramp. Off until goals.json turns it on for a Monday.
    "volume_sets_target": 10,
    "volume_ramp_increment": 2,
    "volume_ramp_started_on": "",
    "volume_ramp_equal": False,
    "session_working_set_cap": 14,
    "secondary_set_fraction": 0.5,
    "default_hard_sets": 2,  # preferred hard sets when history is thin
    # Lifts that open a session type, in order (#1316). Loads and reps still
    # come from SOP progression off the last log; only the slot is pinned.
    "pinned_lifts": {"pull": ["assisted-pullups"]},
    "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
}

DEFAULT_CATALOG = {"exercises": [], "updated_at": "", "notes": ""}

# Map messy log names → catalog ids (lowercase keys)
NAME_ALIASES = {
    "db flat press": "db-flat-press",
    "db incline press": "db-incline-press",
    "db shoulder press": "db-shoulder-press",
    "lateral raises": "lateral-raises",
    "lateral raise": "lateral-raises",
    "side lateral raise": "lateral-raises",
    "side delt raise": "lateral-raises",
    "side laterals": "lateral-raises",
    "db lateral raise": "lateral-raises",
    "dumbbell lateral raise": "lateral-raises",
    "tricep pushdowns": "tricep-pushdowns",
    "tricep pushdown": "tricep-pushdowns",
    "smith barbell row": "smith-row",
    "smith-barbell-row": "smith-row",
    "smith barbell rows": "smith-row",
    "barbell flat bench press": "barbell-flat-bench",
    "barbell flat bench": "barbell-flat-bench",
    "barbell shrugs": "barbell-shrugs",
    "barbell shrug": "barbell-shrugs",
    "hack squat": "hack-squat",
    "hack squats": "hack-squat",
    "tricep pushdowns (rope)": "tricep-pushdowns-rope",
    "tricep pushdowns (t-bar)": "tricep-pushdowns-t-bar",
    "tricep pushdowns (t bar)": "tricep-pushdowns-t-bar",
    "tricep pulldowns rope": "tricep-pushdowns-rope",
    "tricep pulldowns (rope)": "tricep-pushdowns-rope",
    "tricep pulldown rope": "tricep-pushdowns-rope",
    "tricep pulldowns t bar": "tricep-pushdowns-t-bar",
    "tricep pulldowns (t-bar)": "tricep-pushdowns-t-bar",
    "tricep pulldowns (t bar)": "tricep-pushdowns-t-bar",
    "tricep pulldown t bar": "tricep-pushdowns-t-bar",
    "tricep pulldown t-bar": "tricep-pushdowns-t-bar",
    "seated cable row": "seated-cable-row",
    "pulldowns": "pulldowns",
    "pull downs": "pulldowns",
    "assisted pullups": "assisted-pullups",
    "assisted pull-ups": "assisted-pullups",
    "machine row": "machine-row",
    "face pulls": "face-pulls",
    "db curls": "db-curls",
    "hammer curls": "hammer-curls",
    "preacher curl machine": "preacher-curl-machine",
    "preacher curl": "preacher-curl-machine",
    "machine preacher curl": "preacher-curl-machine",
    "leg press": "leg-press",
    "rdl": "rdl",
    "rdls": "rdl",
    "seated leg curls": "seated-leg-curls",
    "seated leg curl": "seated-leg-curls",
    "lying leg curl": "lying-leg-curls",
    "lying leg curls": "lying-leg-curls",
    "laying leg curl": "lying-leg-curls",
    "laying leg curls": "lying-leg-curls",
    "prone leg curl": "lying-leg-curls",
    "prone leg curls": "lying-leg-curls",
    "calf raises": "calf-raises",
    "calf raise": "calf-raises",
    "calf extensions": "calf-raises",
    "calf extension": "calf-raises",
    "machine calf raise": "calf-raises",
    "machine calf raises": "calf-raises",
    "seated calf raise": "calf-raises",
    "seated calf raises": "calf-raises",
    "db calf raises": "db-calf-raises",
    "db calf raise": "db-calf-raises",
    "dumbbell calf raises": "db-calf-raises",
    "dumbbell calf raise": "db-calf-raises",
    "standing calf raises": "db-calf-raises",
    "standing calf raise": "db-calf-raises",
    "back extension machine": "back-extension",
    "45-degree back extension": "back-extension-45",
    "45 degree back extension": "back-extension-45",
    "back extension (free weight)": "back-extension-45",
    "free weight back extension": "back-extension-45",
    "free-weight back extension": "back-extension-45",
    "back extension freeweight": "back-extension-45",
    "45-degree hyperextension": "back-extension-45",
    "45 degree hyperextension": "back-extension-45",
    "hyperextension": "back-extension-45",
    "hyperextension bench": "back-extension-45",
    "leg extension": "leg-extension",
    "leg extensions": "leg-extension",
    "leg extension machine": "leg-extension",
    "ab crunch": "ab-crunch-machine",
    "ab crunch machine": "ab-crunch-machine",
    "machine crunch": "ab-crunch-machine",
    "cable crunch": "ab-crunch-machine",
    "cable crunches": "ab-crunch-machine",
    "roman chair leg raise": "roman-chair-raise",
    "captain's chair leg raise": "roman-chair-raise",
    "captains chair leg raise": "roman-chair-raise",
    "smith bench": "smith-flat-bench",
    "smith flat bench": "smith-flat-bench",
    "smith incline bench": "smith-incline-bench",
    "smith shrugs": "smith-shrugs",
    "dumbbell shrugs": "db-shrugs",
    "dumbbell shrug": "db-shrugs",
    "db shrugs": "db-shrugs",
    "db shrug": "db-shrugs",
    "neutral shrug": "db-shrugs",
    "neutral db shrugs": "db-shrugs",
    "db floor press": "db-floor-press",
    "dumbbell floor press": "db-floor-press",
    "floor press": "db-floor-press",
    "db row": "db-row",
    "dumbbell row": "db-row",
    "one arm row": "db-row",
    "goblet squat": "goblet-squat",
    "db goblet squat": "goblet-squat",
}

# Same motion, different implement = one slot per session.
# Incline is the angle change (allowed with one horizontal). OHP is vertical.
HORIZONTAL_PRESS_FAMILY = "horizontal_press"
INCLINE_PRESS_FAMILY = "incline_press"
VERTICAL_PRESS_FAMILY = "vertical_press"
VERTICAL_PULL_FAMILY = "vertical_pull"
HORIZONTAL_ROW_FAMILY = "horizontal_row"
KNEE_DOMINANT_FAMILY = "knee_dominant"
DEADLIFT_FAMILY = "deadlift"
HAMSTRING_CURL_FAMILY = "hamstring_curl"
CALF_FAMILY = "calf"
SHRUG_FAMILY = "shrug"
CURL_FAMILY = "curl"
TRICEP_PUSHDOWN_FAMILY = "tricep_pushdown"
TRICEP_PUSHDOWN_GROUP = "tricep-pushdowns"

# Catalog ids that share one trend/PR line. The group id is the historical
# bare name, not a picker row (#1134).
TREND_GROUP_BY_ID: Dict[str, str] = {
    "tricep-pushdowns": TRICEP_PUSHDOWN_GROUP,
    "tricep-pushdowns-rope": TRICEP_PUSHDOWN_GROUP,
    "tricep-pushdowns-t-bar": TRICEP_PUSHDOWN_GROUP,
}

PATTERN_FAMILY_BY_ID: Dict[str, str] = {
    "db-flat-press": HORIZONTAL_PRESS_FAMILY,
    "smith-flat-bench": HORIZONTAL_PRESS_FAMILY,
    "db-floor-press": HORIZONTAL_PRESS_FAMILY,
    "db-incline-press": INCLINE_PRESS_FAMILY,
    "smith-incline-bench": INCLINE_PRESS_FAMILY,
    "db-shoulder-press": VERTICAL_PRESS_FAMILY,
    "pulldowns": VERTICAL_PULL_FAMILY,
    "assisted-pullups": VERTICAL_PULL_FAMILY,
    "seated-cable-row": HORIZONTAL_ROW_FAMILY,
    "machine-row": HORIZONTAL_ROW_FAMILY,
    "db-row": HORIZONTAL_ROW_FAMILY,
    "barbell-row": HORIZONTAL_ROW_FAMILY,
    "smith-row": HORIZONTAL_ROW_FAMILY,
    "leg-press": KNEE_DOMINANT_FAMILY,
    "hack-squat": KNEE_DOMINANT_FAMILY,
    "goblet-squat": KNEE_DOMINANT_FAMILY,
    "barbell-deadlift": DEADLIFT_FAMILY,
    "trap-bar-deadlift": DEADLIFT_FAMILY,
    "seated-leg-curls": HAMSTRING_CURL_FAMILY,
    "lying-leg-curls": HAMSTRING_CURL_FAMILY,
    "calf-raises": CALF_FAMILY,
    "db-calf-raises": CALF_FAMILY,
    "tricep-pushdowns-rope": TRICEP_PUSHDOWN_FAMILY,
    "tricep-pushdowns-t-bar": TRICEP_PUSHDOWN_FAMILY,
    "barbell-shrugs": SHRUG_FAMILY,
    "smith-shrugs": SHRUG_FAMILY,
    "db-shrugs": SHRUG_FAMILY,
    "trap-bar-shrugs": SHRUG_FAMILY,
    "machine-shrugs": SHRUG_FAMILY,
    "db-curls": CURL_FAMILY,
    "hammer-curls": CURL_FAMILY,
    "preacher-curl-machine": CURL_FAMILY,
    "fat-grip-curl": CURL_FAMILY,
}

PATTERN_FAMILY_SESSION_CAP = 1


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "exercise"


def load_json_file(path: Path, default: dict) -> dict:
    if not path.is_file():
        return deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return deepcopy(default)


def save_json_file(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _bundled_path(rel: str) -> Path:
    """Repo-root file first, then the app-bundled copy (#1304).

    In the monorepo ``parents[2]`` is the repo root. A standalone overlay
    (prism ``~/apps/fitdash``) has no repo root, so ``parents[2]`` is
    ``~/apps`` and the catalog silently loaded 0 exercises. The app ships
    its own copy under ``parents[1]``.
    """
    here = Path(__file__).resolve()
    root = here.parents[2] / rel
    if root.is_file():
        return root
    bundled = here.parents[1] / rel
    if bundled.is_file():
        return bundled
    return root


def default_catalog_path() -> Path:
    return _bundled_path(CATALOG_PATH)


def default_goals_path() -> Path:
    return _bundled_path(GOALS_PATH)


def default_catalog() -> dict:
    p = default_catalog_path()
    if p.is_file():
        return load_json_file(p, DEFAULT_CATALOG)
    return deepcopy(DEFAULT_CATALOG)


def default_goals() -> dict:
    p = default_goals_path()
    if p.is_file():
        return normalize_goals(load_json_file(p, DEFAULT_GOALS))
    return normalize_goals(DEFAULT_GOALS)


def normalize_goals(raw: Optional[dict]) -> dict:
    g = deepcopy(DEFAULT_GOALS)
    if not raw:
        return g
    if raw.get("split"):
        g["split"] = str(raw["split"])
    if isinstance(raw.get("rotation"), list) and raw["rotation"]:
        g["rotation"] = [str(x).lower() for x in raw["rotation"]]
    if raw.get("goal"):
        g["goal"] = str(raw["goal"])
    for k in (
        "sessions_per_week_target",
        "exercises_per_session",
        "rest_if_recovery_below",
        "sets_per_muscle_week_min",
        "sets_per_muscle_week_max",
        "sets_per_muscle_week_priority_max",
        "maintenance_sets_per_muscle_week",
        "session_working_set_cap",
        "default_hard_sets",
    ):
        if raw.get(k) is not None:
            try:
                g[k] = int(raw[k])
            except (TypeError, ValueError):
                pass
    if raw.get("secondary_set_fraction") is not None:
        try:
            g["secondary_set_fraction"] = float(raw["secondary_set_fraction"])
        except (TypeError, ValueError):
            pass
    if raw.get("volume_sets_target") is not None:
        try:
            g["volume_sets_target"] = int(raw["volume_sets_target"])
        except (TypeError, ValueError):
            pass
    if raw.get("volume_ramp_increment") is not None:
        try:
            step = int(raw["volume_ramp_increment"])
            g["volume_ramp_increment"] = 1 if step <= 1 else 2
        except (TypeError, ValueError):
            pass
    if raw.get("volume_ramp_started_on"):
        g["volume_ramp_started_on"] = str(raw["volume_ramp_started_on"])[:10]
    if "volume_ramp_equal" in raw:
        flag = raw.get("volume_ramp_equal")
        if isinstance(flag, str):
            g["volume_ramp_equal"] = flag.strip().lower() in ("1", "true", "yes", "on")
        else:
            g["volume_ramp_equal"] = bool(flag)
    # The sequenced priority list is not part of the equal ramp.
    g.pop("priority_muscles_ordered", None)
    g.pop("priority_sets_target", None)
    g.pop("priority_ramp_increment", None)
    g.pop("priority_ramp_started_on", None)
    g.pop("priority_keep_others_in_band", None)
    if raw.get("volume_framework"):
        g["volume_framework"] = str(raw["volume_framework"])
    if "prefer_compounds_first" in raw:
        g["prefer_compounds_first"] = bool(raw["prefer_compounds_first"])
    if isinstance(raw.get("pinned_lifts"), dict):
        pins: Dict[str, List[str]] = {}
        for letter, ids in raw["pinned_lifts"].items():
            key = str(letter or "").strip().lower()
            if key not in ("push", "pull", "legs") or not isinstance(ids, list):
                continue
            pins[key] = [str(i).strip() for i in ids if str(i or "").strip()]
        g["pinned_lifts"] = pins
    if raw.get("progression"):
        g["progression"] = str(raw["progression"])
    if raw.get("notes") is not None:
        g["notes"] = str(raw["notes"])
    if isinstance(raw.get("focus_muscles"), list):
        g["focus_muscles"] = [normalize_muscle(str(x)) for x in raw["focus_muscles"]]
    if "auto_focus_muscles" in raw:
        g["auto_focus_muscles"] = bool(raw["auto_focus_muscles"])
    if raw.get("updated_at"):
        g["updated_at"] = str(raw["updated_at"])
    # Manual weekly proper-set cap (#1193). Stays absent unless it is a finite
    # number from 1 to MAX_CAP_OVERRIDE (1000 proper sets), so the rolling cap
    # runs by default and a bad hand-edited value never breaks goals loading.
    from .muscle_sets import clean_cap_override

    override = clean_cap_override(raw.get("muscle_set_cap_override"))
    if override is not None:
        g["muscle_set_cap_override"] = override
    # Trends menu only. Does not change planner progression (#1024).
    if isinstance(raw.get("main_lifts"), list):
        lifts: List[str] = []
        seen = set()
        for item in raw["main_lifts"]:
            name = re.sub(r"\s+", " ", str(item or "").strip())
            key = name.lower()
            if not name or key in seen:
                continue
            seen.add(key)
            lifts.append(name)
        g["main_lifts"] = lifts
    if isinstance(raw.get("lift_aliases"), dict):
        aliases: Dict[str, str] = {}
        for key, val in raw["lift_aliases"].items():
            src = re.sub(r"\s+", " ", str(key or "").strip())
            dst = re.sub(r"\s+", " ", str(val or "").strip())
            if src and dst:
                aliases[src] = dst
        g["lift_aliases"] = aliases
    return g


def normalize_muscle(name: str) -> str:
    key = re.sub(r"[\s\-]+", "_", str(name or "").strip().lower())
    return MUSCLE_ALIASES.get(key, key)


def _focus_muscle_targets(goals: dict) -> Dict[str, Dict[str, float]]:
    """Legacy focus bands. A set focus muscle raises its max and drops the rest to maintenance."""
    lo = float(goals.get("sets_per_muscle_week_min") or 4)
    hi = float(goals.get("sets_per_muscle_week_max") or 8)
    pri_hi = float(goals.get("sets_per_muscle_week_priority_max") or 10)
    maint = float(goals.get("maintenance_sets_per_muscle_week") or 3)
    focus = {normalize_muscle(m) for m in (goals.get("focus_muscles") or [])}
    out: Dict[str, Dict[str, float]] = {}
    for m in MAJOR_MUSCLES:
        if m in focus:
            out[m] = {"min": lo, "max": pri_hi, "priority": True}
        elif focus:
            # Non-focus while prioritizing others → maintenance band
            out[m] = {"min": max(2.0, maint - 1), "max": maint, "priority": False}
        else:
            out[m] = {"min": lo, "max": hi, "priority": False}
    return out


def muscle_targets(
    goals: dict,
    *,
    as_of: Optional[str] = None,
    prior_credits: Optional[Dict[str, float]] = None,
    lifts_status: Optional[str] = None,
    prior_lifts_status: Optional[str] = None,
    restore_flag: bool = False,
    prior_restore_flag: bool = False,
    phase: Optional[str] = None,
) -> Dict[str, Dict[str, float]]:
    """Per-muscle weekly set min/max.

    When the priority ramp is live, the active muscle uses a staged ceiling
    (min = max(4, target - 2), max = target) and every other major stays on
    the 4–8 band. Focus muscles do not maintenance-drop the rest on that path.
    """
    raw = dict(goals or {})
    balanced_only = bool(raw.get("_balanced_bands_only"))
    normalized = normalize_goals(raw)
    if not balanced_only:
        from .priority_ramp import resolve_priority_ramp

        ramp = resolve_priority_ramp(
            raw,
            as_of=as_of,
            prior_credits=prior_credits,
            lifts_status=lifts_status,
            prior_lifts_status=prior_lifts_status,
            restore_flag=restore_flag,
            prior_restore_flag=prior_restore_flag,
            phase=phase,
        )
        if ramp.get("live") and ramp.get("targets"):
            return ramp["targets"]
    return _focus_muscle_targets(normalized)


def _working_sets_from_entry(ex: Any) -> int:
    """Hard/working sets from a logged ExerciseEntry or dict."""
    if hasattr(ex, "sets"):
        rows = ex.sets or []
        total = 0
        for st in rows:
            total += int(getattr(st, "sets", 0) or 0)
        return max(0, total)
    if isinstance(ex, dict):
        sets_field = ex.get("sets")
        if isinstance(sets_field, list):
            total = 0
            for st in sets_field:
                if isinstance(st, dict):
                    total += int(st.get("sets") or 0)
                else:
                    total += int(getattr(st, "sets", 0) or 0)
            return max(0, total)
        if sets_field is not None:
            try:
                return max(0, int(sets_field))
            except (TypeError, ValueError):
                return 0
    return 0


# A pre-split catalog tag. Ramp credit expands it, then splits the set
# across the two groups. The tile keeps the unsplit reading.
LEGACY_MUSCLE_EXPANSIONS: Dict[str, Tuple[str, ...]] = {
    "lats_upper_back": ("lats", "mid_upper_back"),
}


def expand_planner_muscles(names: Sequence[str]) -> List[str]:
    """Normalize muscle tags. ``lats_upper_back`` becomes lats and upper back."""
    out: List[str] = []
    for raw in names or []:
        key = re.sub(r"[\s\-]+", "_", str(raw or "").strip().lower())
        expanded = LEGACY_MUSCLE_EXPANSIONS.get(key)
        if expanded:
            for muscle in expanded:
                if muscle not in out:
                    out.append(muscle)
            continue
        muscle = normalize_muscle(raw)
        if muscle and muscle not in out:
            out.append(muscle)
    return out


def credit_sets_for_exercise(
    primary: Sequence[str],
    secondary: Sequence[str],
    hard_sets: float,
    *,
    secondary_fraction: float = 0.5,
) -> Dict[str, float]:
    """Split hard sets across primaries. Secondary credit is fractional and split.

    The equal ramp that started 2026-11-09 still reads this split. The
    Trends tile and the body map use unsplit credit in ``muscle_sets``.
    """
    count = float(hard_sets or 0)
    if count <= 0:
        return {}
    credits: Dict[str, float] = {}
    prim_u = expand_planner_muscles(primary)
    sec_u = [m for m in expand_planner_muscles(secondary) if m not in prim_u]
    if prim_u:
        share = count / len(prim_u)
        for muscle in prim_u:
            credits[muscle] = credits.get(muscle, 0.0) + share
    if sec_u and secondary_fraction > 0:
        share = count * float(secondary_fraction) / len(sec_u)
        for muscle in sec_u:
            credits[muscle] = credits.get(muscle, 0.0) + share
    return credits


def weekly_set_tally(
    sessions: Sequence[Session],
    catalog: dict,
    *,
    as_of: Optional[str] = None,
    window_days: int = 7,
    secondary_fraction: float = 0.5,
) -> Dict[str, Any]:
    """Trailing-week hard-set credits by major muscle (with compound overlap)."""
    if as_of is None:
        from .timeutil import local_today_iso

        day = local_today_iso()
    else:
        day = as_of
    try:
        end = datetime.strptime(day, "%Y-%m-%d").date()
    except ValueError:
        end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=max(1, window_days) - 1)

    # Credit looks up available=false rows too. A logged smith row or
    # pushdown still counts. Auto-prescribe still uses available_exercises().
    library = catalog_exercises(catalog, available_only=False) if catalog else []
    by_id = {ex["id"]: ex for ex in library}
    by_name = {_norm_name(ex["name"]): ex for ex in library}

    totals: Dict[str, float] = {m: 0.0 for m in MAJOR_MUSCLES}
    logged_exercises = 0

    for s in sessions or []:
        try:
            sd = datetime.strptime(str(s.date)[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if sd < start or sd > end:
            continue
        for ex in s.exercises or []:
            hard = _working_sets_from_entry(ex)
            if hard <= 0:
                continue
            name = getattr(ex, "name", None) or (ex.get("name") if isinstance(ex, dict) else "")
            cat = None
            cid = match_catalog_id(str(name), by_id)
            if cid:
                cat = by_id.get(cid)
            if not cat:
                cat = by_name.get(_norm_name(str(name)))
            if cat:
                prim = cat.get("primary_muscles") or []
                sec = cat.get("secondary_muscles") or []
            else:
                prim, sec = [], []
            credits = credit_sets_for_exercise(
                prim, sec, hard, secondary_fraction=secondary_fraction
            )
            if not credits:
                # Unknown lift — skip rather than invent a muscle
                continue
            logged_exercises += 1
            for m, c in credits.items():
                if m in totals:
                    totals[m] += c
                else:
                    totals[m] = c

    rounded = {m: round(v, 2) for m, v in sorted(totals.items(), key=lambda x: x[0])}
    return {
        "window_days": window_days,
        "as_of": day,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "by_muscle": rounded,
        "total_set_credits": round(sum(rounded.values()), 2),
        "logged_exercise_entries": logged_exercises,
    }


def classify_volume_status(
    done: float, band: Dict[str, float]
) -> str:
    """under | ok | high | over relative to weekly band."""
    lo = float(band.get("min") or 4)
    hi = float(band.get("max") or 8)
    if done < lo * 0.75:
        return "under"
    if done < lo:
        return "low"
    if done <= hi:
        return "ok"
    if done <= hi * 1.25:
        return "high"
    return "over"


def suggest_focus_muscles(
    tally: Dict[str, Any],
    goals: Optional[dict] = None,
    *,
    max_focus: int = 2,
) -> Dict[str, Any]:
    """Pick 1–2 lagging major muscles for priority volume (DeanT style).

    Uses trailing-week hard-set credits vs the balanced 4–8 band. Prefers muscles
    that are furthest under the weekly min among core program groups.
    """
    goals = normalize_goals(goals or {})
    # Balanced 4–8 gaps only. The priority ramp must not rewrite focus picking.
    bands = muscle_targets({**goals, "focus_muscles": [], "_balanced_bands_only": True})
    by = dict(tally.get("by_muscle") or {})
    # Prefer big drivers when gaps are equal (DeanT: prioritize 1–2 groups, not calves/arms first)
    candidates = [
        # rank 0 = highest priority for focus selection
        ("chest", 0),
        ("lats", 0),
        ("mid_upper_back", 0),
        ("quads", 0),
        ("hamstrings", 0),
        ("glutes", 0),
        ("front_delts", 1),
        ("side_delts", 1),
        ("rear_delts", 1),
        ("lower_back", 1),
        ("abs", 1),
        ("triceps", 2),
        ("biceps", 2),
        ("traps", 3),
        ("calves", 3),
        ("adductors", 3),
        ("abductors", 3),
    ]
    scored: List[Tuple[float, int, str, float, float]] = []
    for m, rank in candidates:
        done = float(by.get(m) or 0)
        lo = float((bands.get(m) or {}).get("min") or 4)
        gap = lo - done
        if gap <= 0:
            continue
        scored.append((gap, rank, m, done, lo))
    # Largest gap first, then more important muscle groups
    scored.sort(key=lambda x: (-x[0], x[1], x[2]))
    picks = [m for _, _, m, _, _ in scored[: max(1, min(3, max_focus))]]
    reason_bits = []
    for gap, _rank, m, done, lo in scored[: len(picks)]:
        reason_bits.append(f"{m.replace('_', ' ')} {done:g}/{lo:g} sets")
    return {
        "muscles": picks,
        "reason": (
            "Lagging vs ≈4–8/week band: " + "; ".join(reason_bits)
            if reason_bits
            else "No clear lagging muscles in the last 7 days — balanced volume is fine."
        ),
        "candidates": [
            {"muscle": m, "done": d, "min": lo, "gap": round(g, 2)}
            for g, _r, m, d, lo in scored[:6]
        ],
    }


def resolve_focus_for_plan(
    goals: dict,
    tally: Dict[str, Any],
    *,
    max_focus: int = 2,
) -> Dict[str, Any]:
    """Decide effective focus muscles for this plan generation.

    Default: autonomous — derive lagging groups from weekly logs.
    Manual pin: ``auto_focus_muscles=false`` and non-empty ``focus_muscles``.
    """
    goals = normalize_goals(goals)
    suggested = suggest_focus_muscles(tally, goals, max_focus=max_focus)
    manual = [normalize_muscle(m) for m in (goals.get("focus_muscles") or [])]
    manual = [m for m in manual if m in MAJOR_MUSCLES]
    auto = bool(goals.get("auto_focus_muscles", True))

    if not auto and manual:
        return {
            "muscles": manual,
            "source": "manual",
            "auto": False,
            "suggested": suggested,
            "reason": "Pinned focus (auto focus off).",
        }
    if suggested.get("muscles"):
        return {
            "muscles": list(suggested["muscles"]),
            "source": "auto",
            "auto": True,
            "suggested": suggested,
            "reason": suggested.get("reason") or "Auto from weekly volume gaps.",
        }
    # Nothing lagging — keep empty (balanced) or fall back to manual if any
    if manual:
        return {
            "muscles": manual,
            "source": "manual_fallback",
            "auto": auto,
            "suggested": suggested,
            "reason": "No lagging gaps; keeping stored focus.",
        }
    return {
        "muscles": [],
        "source": "balanced",
        "auto": auto,
        "suggested": suggested,
        "reason": suggested.get("reason")
        or "Balanced volume — no priority muscles this week.",
    }


def volume_balance_report(
    tally: Dict[str, Any],
    goals: dict,
    *,
    planned_credits: Optional[Dict[str, float]] = None,
    bands: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """Compare weekly tally (+ optional planned session) to DeanT bands."""
    goals = normalize_goals(goals)
    bands = bands or muscle_targets(goals)
    by = dict(tally.get("by_muscle") or {})
    planned_credits = planned_credits or {}
    rows = []
    under, ok, high = [], [], []
    for m in MAJOR_MUSCLES:
        done = float(by.get(m) or 0)
        add = float(planned_credits.get(m) or 0)
        projected = done + add
        band = bands.get(m) or {"min": 4, "max": 8, "priority": False}
        status = classify_volume_status(projected if add else done, band)
        row = {
            "muscle": m,
            "done": round(done, 2),
            "planned": round(add, 2),
            "projected": round(projected, 2),
            "min": band["min"],
            "max": band["max"],
            "priority": bool(band.get("priority")),
            "status": status,
        }
        rows.append(row)
        if status in ("under", "low"):
            under.append(m)
        elif status == "ok":
            ok.append(m)
        else:
            high.append(m)
    return {
        "framework": VOLUME_FRAMEWORK,
        "bands": {
            m: {"min": bands[m]["min"], "max": bands[m]["max"], "priority": bands[m]["priority"]}
            for m in MAJOR_MUSCLES
        },
        "muscles": rows,
        "under_target": under,
        "in_range": ok,
        "high_or_over": high,
        "window": {
            "days": tally.get("window_days"),
            "start": tally.get("start"),
            "end": tally.get("end"),
            "as_of": tally.get("as_of"),
        },
        "total_set_credits": tally.get("total_set_credits"),
    }


def _score_exercise_for_volume(
    ex: dict,
    done: Dict[str, float],
    bands: Dict[str, Dict[str, float]],
    *,
    focus: set,
) -> float:
    """Higher = more useful for filling under-target muscles without overshooting."""
    score = 0.0
    prim = [normalize_muscle(m) for m in (ex.get("primary_muscles") or [])]
    sec = [normalize_muscle(m) for m in (ex.get("secondary_muscles") or [])]
    for m in prim:
        band = bands.get(m)
        if not band:
            continue
        d = float(done.get(m) or 0)
        if d < band["min"]:
            score += (band["min"] - d) * 3.0
        elif d > band["max"]:
            score -= (d - band["max"]) * 4.0
        else:
            score += 0.5
        if m in focus:
            score += 2.0
    for m in sec:
        band = bands.get(m)
        if not band:
            continue
        d = float(done.get(m) or 0)
        if d < band["min"]:
            score += (band["min"] - d) * 1.0
        elif d > band["max"]:
            score -= (d - band["max"]) * 1.5
    if ex.get("movement") == "compound":
        score += 1.5  # efficiency / multi-muscle stimulus
    score += float(ex.get("priority") or 0) * 0.05
    return score


def _cap_sets_for_muscles(
    hard_sets: int,
    primary: Sequence[str],
    secondary: Sequence[str],
    done: Dict[str, float],
    bands: Dict[str, Dict[str, float]],
    *,
    secondary_fraction: float,
) -> int:
    """Shrink hard sets so primaries stay near weekly max after this lift."""
    sets = max(1, int(hard_sets))
    while sets > 1:
        credits = credit_sets_for_exercise(
            primary, secondary, sets, secondary_fraction=secondary_fraction
        )
        over = False
        for m, c in credits.items():
            band = bands.get(m)
            if not band:
                continue
            # Only hard-cap on primary muscles
            if normalize_muscle(m) not in [normalize_muscle(x) for x in primary]:
                continue
            if float(done.get(m) or 0) + c > float(band["max"]) + 0.51:
                over = True
                break
        if not over:
            break
        sets -= 1
    return sets


def pattern_family(ex: Optional[dict]) -> Optional[str]:
    """Movement-pattern slot. None = no uniqueness cap (isolations, unique compounds)."""
    if not isinstance(ex, dict):
        return None
    explicit = str(ex.get("pattern_family") or "").strip().lower()
    if explicit:
        return explicit
    eid = str(ex.get("id") or "").strip()
    if eid in PATTERN_FAMILY_BY_ID:
        return PATTERN_FAMILY_BY_ID[eid]
    name = _norm_name(str(ex.get("name") or ""))
    eid_l = eid.lower()
    if "shrug" in name or "shrug" in eid_l:
        return SHRUG_FAMILY
    if str(ex.get("movement") or "").lower() != "compound":
        if _is_arm_curl(name, eid_l):
            return CURL_FAMILY
        return None
    name = _norm_name(str(ex.get("name") or ""))
    prim = {normalize_muscle(m) for m in (ex.get("primary_muscles") or [])}
    if "chest" in prim:
        if "incline" in name:
            return INCLINE_PRESS_FAMILY
        if any(tok in name for tok in ("press", "bench")):
            if "shoulder" in name or "overhead" in name:
                return VERTICAL_PRESS_FAMILY
            return HORIZONTAL_PRESS_FAMILY
    if prim & {"delts", "front_delts"} and any(
        tok in name for tok in ("press", "ohp", "overhead")
    ):
        return VERTICAL_PRESS_FAMILY
    # Pull: one vertical pull, one horizontal row. Face pulls are isolation.
    if "row" in name and "face" not in name:
        return HORIZONTAL_ROW_FAMILY
    if any(tok in name for tok in ("pulldown", "pullup", "pull-up", "chin-up", "chinup")):
        return VERTICAL_PULL_FAMILY
    # Legs: one knee-dominant compound. Barbell and trap-bar deadlifts share
    # this family. RDL is the preferred hinge and is kept out of this map;
    # primary_hinge_key still allows only one of RDL / deadlift / trap-bar.
    if "deadlift" in name:
        return DEADLIFT_FAMILY
    if "quads" in prim and any(tok in name for tok in ("squat", "leg press", "lunge")):
        return KNEE_DOMINANT_FAMILY
    return None


def last_pattern_family_ids(
    sessions: Sequence[Any],
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> Dict[str, str]:
    """Most recently logged catalog id for each pattern family."""
    catalog_by_id = catalog_by_id or {}
    found: Dict[str, str] = {}
    ordered = sorted(list(sessions), key=session_date_of, reverse=True)
    for s in ordered:
        for name in _session_exercise_names(s):
            cid = _canonical_exercise_id(name, catalog_by_id)
            if not cid:
                cid = NAME_ALIASES.get(_norm_name(name)) or _slug(name)
            cat = catalog_by_id.get(cid) if cid else None
            fam = pattern_family(cat) if cat else PATTERN_FAMILY_BY_ID.get(cid or "")
            if fam and fam not in found and cid:
                found[fam] = cid
    return found


def _session_exercise_names(session: Any) -> List[str]:
    exercises = getattr(session, "exercises", None)
    if exercises is None and isinstance(session, dict):
        exercises = session.get("exercises") or []
    names: List[str] = []
    for raw in exercises or []:
        if isinstance(raw, dict):
            name = str(raw.get("name") or "")
        else:
            name = str(getattr(raw, "name", "") or "")
        if name:
            names.append(name)
    return names


def prescribed_log_matches(
    morning_rows: Sequence[dict],
    today_sessions: Sequence[Any],
    catalog: Optional[dict],
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> List[dict]:
    """Planned lifts a /log row covers. One log covers one slot.

    Exact name or catalog id, then a recorded substitution, then a catalog-guard
    swap (same primary muscle and movement). Off-plan extras match nothing.
    """
    by_id = catalog_by_id or {}
    logs: List[Tuple[str, str, str]] = []
    substitutions: List[str] = []
    for session in today_sessions or []:
        raw_subs = getattr(session, "substitutions", None)
        if raw_subs is None and isinstance(session, dict):
            raw_subs = session.get("substitutions")
        for sub in raw_subs or []:
            if not isinstance(sub, dict):
                continue
            planned = _norm_name(str(sub.get("planned_name") or ""))
            if planned:
                substitutions.append(planned)
        for name in _session_exercise_names(session):
            norm = _norm_name(name)
            if not norm:
                continue
            cid = _canonical_exercise_id(name, by_id) or NAME_ALIASES.get(norm) or ""
            logs.append((norm, str(cid or ""), name))
    used_logs: Set[int] = set()
    used_subs: Set[int] = set()
    matched: List[dict] = []
    from .session_work import _same_slot

    for ex in morning_rows or []:
        if not isinstance(ex, dict):
            continue
        ename = _norm_name(str(ex.get("name") or ""))
        eid = str(ex.get("id") or "")
        hit: Optional[int] = None
        for i, (norm, cid, _raw) in enumerate(logs):
            if i in used_logs:
                continue
            if (ename and norm == ename) or (eid and cid and cid == eid):
                hit = i
                break
        if hit is None and ename:
            for i, planned in enumerate(substitutions):
                if i in used_subs:
                    continue
                if planned == ename:
                    used_subs.add(i)
                    hit = -1
                    break
        if hit is None:
            for i, (_norm, _cid, raw) in enumerate(logs):
                if i in used_logs:
                    continue
                if _same_slot(str(ex.get("name") or ""), raw, catalog):
                    hit = i
                    break
        if hit is None:
            continue
        if hit >= 0:
            used_logs.add(hit)
        matched.append(ex)
    return matched


def _logged_catalog_ids(
    sessions: Sequence[Any],
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> Set[str]:
    catalog_by_id = catalog_by_id or {}
    found: Set[str] = set()
    for s in sessions or []:
        for name in _session_exercise_names(s):
            cid = _canonical_exercise_id(name, catalog_by_id)
            if not cid:
                cid = NAME_ALIASES.get(_norm_name(name)) or _slug(name)
            if cid:
                found.add(cid)
    return found


# One hinge per session. Deadlift, RDL, and back extension share that
# slot, so a deadlift and a back extension are never programmed together.
# Accessories rotate by recency. Nothing here is a fixed session template.
HINGE_LOW_BELOW = 2
ROTATION_WINDOW = 3
PRIMARY_HINGE_PREFERENCE = ("rdl", "trap-bar-deadlift", "barbell-deadlift")
QUAD_COMPOUND_PREFERENCE = ("hack-squat", "leg-press")
QUAD_ISOLATION_PREFERENCE = ("leg-extension",)
HAMSTRING_CURL_PREFERENCE = ("seated-leg-curls", "lying-leg-curls")
CALF_PREFERENCE = ("calf-raises", "db-calf-raises")
ADDUCTOR_PREFERENCE = ("machine-adduction", "cable-hip-adduction")
ABDUCTOR_PREFERENCE = ("machine-abduction", "cable-hip-abduction")
# Cable Crunch is retired. The machine is the only programmed crunch.
# Roman chair is the fallback only when the machine is not selectable.
ABS_PREFERENCE = ("ab-crunch-machine", "roman-chair-raise")
BACK_EXTENSION_PREFERENCE = ("back-extension", "back-extension-45")
# Two letters, once each per Mon–Sun week. Legs plus push.
ABS_LETTERS = ("legs", "push")
ABS_SETS = 2
HIP_SETS = 1
# A normal session stays at least this full. Deload and low recovery are exempt.
# The 14-set cap still wins when it is lower than the floor.
SESSION_SET_FLOOR = 10
# Every push, pull, and legs day lists at least this many exercises when
# the rotation pool can supply them.
SESSION_EXERCISE_FLOOR = 5
ACCESSORY_SET_CAP = 3
MAIN_COMPOUND_SET_CAP = 4
BTN_PRESS_ID = "smith-btn-press"
BTN_LOOKBACK_DAYS = 60
LOW_RECOVERY_BELOW = 50
# Legs accessories that rotate with the rest of the day. The first id
# in each group is the one we want; the rest are fallbacks when it is
# not in the available pool. Abs rotates on its own schedule.
LEGS_ROTATION_GROUPS = (
    ("leg-extension",),
    ("machine-adduction", "cable-hip-adduction"),
    ("machine-abduction", "cable-hip-abduction"),
    ("back-extension-45", "back-extension"),
)


def primary_hinge_key(ex: Optional[dict]) -> Optional[str]:
    """Deadlift, RDL, or a back extension. Other hinges are None."""
    if not isinstance(ex, dict):
        return None
    if _is_back_extension_row(ex):
        return "back-extension"
    eid = str(ex.get("id") or "").strip()
    if eid in PRIMARY_HINGE_PREFERENCE:
        return eid
    name = _norm_name(str(ex.get("name") or ""))
    if not name:
        return None
    if name in ("rdl", "rdls") or "romanian" in name:
        return "rdl"
    if "deadlift" not in name:
        return None
    if "trap" in name:
        return "trap-bar-deadlift"
    if "stiff" in name:
        return "rdl"
    return "barbell-deadlift"


def _is_back_extension_row(ex: Optional[dict]) -> bool:
    if not isinstance(ex, dict):
        return False
    if str(ex.get("id") or "") in BACK_EXTENSION_PREFERENCE:
        return True
    name = _norm_name(str(ex.get("name") or ""))
    return "back extension" in name or name == "hyperextension"


def _blocked_on_push(st: str, ex: Optional[dict]) -> bool:
    """Shrugs and pull patterns stay off push. Traps are a pull muscle."""
    if str(st or "") != "push" or not isinstance(ex, dict):
        return False
    name = _norm_name(str(ex.get("name") or ""))
    if "shrug" in name:
        return True
    prim = [normalize_muscle(m) for m in (ex.get("primary_muscles") or [])]
    if prim and all(m == "traps" for m in prim):
        return True
    fam = pattern_family(ex)
    return fam in (HORIZONTAL_ROW_FAMILY, VERTICAL_PULL_FAMILY)


def _is_abs_row(ex: Optional[dict]) -> bool:
    if not isinstance(ex, dict):
        return False
    if str(ex.get("id") or "") in ABS_PREFERENCE:
        return True
    prim = [normalize_muscle(m) for m in (ex.get("primary_muscles") or [])]
    return bool(prim) and all(m == "abs" for m in prim)


def _is_arm_curl(name: str, eid: str = "") -> bool:
    """Biceps curls share one family. Leg and hamstring curls do not."""
    blob = f"{name} {eid}".strip()
    if "curl" not in blob:
        return False
    if any(tok in blob for tok in ("leg curl", "leg-curl", "hamstring", "lying-leg", "seated-leg")):
        return False
    return True


def _family_slot_taken(
    ex: dict,
    chosen: Sequence[dict],
    *,
    allow_second_curl: bool = False,
) -> bool:
    if primary_hinge_key(ex) and any(primary_hinge_key(c) for c in chosen):
        return True
    if _is_back_extension_row(ex) and any(_is_back_extension_row(c) for c in chosen):
        return True
    fam = pattern_family(ex)
    if not fam:
        return False
    n = sum(1 for c in chosen if pattern_family(c) == fam)
    if fam == CURL_FAMILY and allow_second_curl:
        cap = 2
    else:
        # Shrugs, hinges, and every other family stay at one per session.
        cap = PATTERN_FAMILY_SESSION_CAP
    return n >= cap


GUARD_PASSTHROUGH_KEYS = (
    "aliases",
    "load_step_lbs",
    "bar_weight_lbs",
    "load_convention",
    "movement_pattern",
    "related_lifts",
    "legacy_id",
    "copied_from",
    "injected_by_guard",
    "starting_load",
    "rep_band_locked",
)


def normalize_exercise(raw: dict) -> dict:
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("exercise name required")
    eid = str(raw.get("id") or _slug(name)).strip()
    session_types = raw.get("session_types") or []
    if isinstance(session_types, str):
        session_types = [session_types]
    primary = raw.get("primary_muscles") or []
    secondary = raw.get("secondary_muscles") or []
    if isinstance(primary, str):
        primary = [primary]
    if isinstance(secondary, str):
        secondary = [secondary]
    rep_range = raw.get("rep_range") or [8, 12]
    if not isinstance(rep_range, list) or len(rep_range) < 2:
        rep_range = [8, 12]
    out = {
        "id": eid,
        "name": name,
        "session_types": [str(s).lower() for s in session_types] or ["other"],
        "primary_muscles": [str(m).lower() for m in primary],
        "secondary_muscles": [str(m).lower() for m in secondary],
        "movement": str(raw.get("movement") or "compound").lower(),
        "equipment": [str(t).lower() for t in (raw.get("equipment") or [])],
        "equipment_any": [str(t).lower() for t in (raw.get("equipment_any") or [])],
        "default_sets": int(raw.get("default_sets") or 3),
        "default_reps": int(raw.get("default_reps") or 10),
        "rep_range": [int(rep_range[0]), int(rep_range[1])],
        "priority": int(raw.get("priority") or 5),
        "available": bool(raw.get("available", True)),
        "notes": str(raw.get("notes") or ""),
    }
    if raw.get("retired") is True or raw.get("selectable") is False:
        out["retired"] = True
        out["selectable"] = False
        out["available"] = False
    elif raw.get("selectable") is True:
        out["selectable"] = True
    if raw.get("replaced_by"):
        out["replaced_by"] = str(raw.get("replaced_by")).strip()
    if isinstance(raw.get("volume_primary"), list):
        out["volume_primary"] = [str(m).lower() for m in raw["volume_primary"]]
    if isinstance(raw.get("volume_secondary"), list):
        out["volume_secondary"] = [str(m).lower() for m in raw["volume_secondary"]]
    # Catalog-guard data (aliases, load fields, related lifts) rides along.
    for key in GUARD_PASSTHROUGH_KEYS:
        if raw.get(key) is not None:
            out[key] = deepcopy(raw[key])
    return out


def exercise_is_retired(ex: Optional[dict]) -> bool:
    """True when a row must not be planned, quested, swapped, or substituted.

    History and volume still see the row. ``retired`` or ``selectable`` false
    wins even if a library overlay set ``available`` back to true.
    """
    if not isinstance(ex, dict):
        return False
    if ex.get("retired") is True or ex.get("selectable") is False:
        return True
    return False


def catalog_exercises(catalog: dict, *, available_only: bool = True) -> List[dict]:
    """Normalized catalog rows. Credit passes ``available_only=False``.

    Selection (``available_only=True``) drops unavailable and retired rows.
    Credit keeps retired rows so a logged Cable Crunch still resolves.
    """
    out = []
    for raw in (catalog or {}).get("exercises") or []:
        if not isinstance(raw, dict):
            continue
        try:
            ex = normalize_exercise(raw)
        except ValueError:
            continue
        if available_only and (not ex["available"] or exercise_is_retired(ex)):
            continue
        out.append(ex)
    return out


def available_exercises(catalog: dict) -> List[dict]:
    return catalog_exercises(catalog, available_only=True)


def programmed_groups(catalog: dict) -> Set[str]:
    """Groups an available=true row can credit. Empty means the map stays gray.

    Uses the same name-aware groups as the tile. A lateral raise tagged only
    ``shoulders`` still programs side delts, so the body map is not grey
    after that lift is logged.
    """
    from .muscle_sets import volume_groups

    found: Set[str] = set()
    for ex in available_exercises(catalog or {}):
        primary, secondary = volume_groups(ex)
        for group in list(primary) + list(secondary):
            if group in MAJOR_MUSCLES:
                found.add(group)
    return found


def _norm_equipment_tag(tag: str) -> str:
    from .equipment_store import normalize_equipment_tag

    return normalize_equipment_tag(tag)


def movement_required_tags(ex: dict) -> List[str]:
    return [_norm_equipment_tag(t) for t in (ex.get("equipment") or []) if t]


def movement_any_tags(ex: dict) -> List[str]:
    return [_norm_equipment_tag(t) for t in (ex.get("equipment_any") or []) if t]


def movement_feasible(ex: dict, equipment: Optional[dict]) -> bool:
    """Allow a library movement only when every required tag is accessible.

    ``equipment_any`` is OR (barbell *or* dumbbells). Missing gear → skip.
    Safety net — not how movements enter the programmed library.
    """
    required = movement_required_tags(ex)
    any_tags = movement_any_tags(ex)
    if not required and not any_tags:
        return True
    from .equipment_store import owned_equipment_tags

    owned = owned_equipment_tags(equipment)
    if any(t not in owned for t in required):
        return False
    if any_tags and not any(t in owned for t in any_tags):
        return False
    return True


def available_load_lbs(ex: dict, equipment: Optional[dict]) -> Optional[float]:
    """Max load this movement can actually load from owned implements."""
    from .equipment_store import owned_equipment_items

    by_tag = {i["tag"]: i for i in owned_equipment_items(equipment)}
    required = [t for t in movement_required_tags(ex) if t in LOAD_EQUIPMENT_TAGS]
    any_tags = [t for t in movement_any_tags(ex) if t in LOAD_EQUIPMENT_TAGS]
    required_caps: List[float] = []
    for t in required:
        item = by_tag.get(t)
        if item and item.get("max_weight_lbs") is not None:
            required_caps.append(float(item["max_weight_lbs"]))
    cap: Optional[float] = min(required_caps) if required_caps else None
    any_caps = [
        float(by_tag[t]["max_weight_lbs"])
        for t in any_tags
        if t in by_tag and by_tag[t].get("max_weight_lbs") is not None
    ]
    if any_caps:
        any_cap = max(any_caps)
        cap = min(cap, any_cap) if cap is not None else any_cap
    return cap


def filter_catalog_by_equipment(catalog: dict, equipment: Optional[dict]) -> dict:
    """Library (available=true) minus movements current access cannot load."""
    out = deepcopy(catalog) if isinstance(catalog, dict) else {"exercises": []}
    kept = []
    for raw in out.get("exercises") or []:
        if not isinstance(raw, dict):
            continue
        try:
            ex = normalize_exercise(raw)
        except ValueError:
            continue
        if ex["available"] and not exercise_is_retired(ex) and movement_feasible(ex, equipment):
            kept.append(raw)
    out["exercises"] = kept
    return out


def cap_weight_to_inventory(
    weight: Optional[float],
    catalog_ex: dict,
    equipment: Optional[dict],
) -> Tuple[Optional[float], Optional[float], bool]:
    """Hold double-progression at the load he can actually load."""
    cap = available_load_lbs(catalog_ex, equipment)
    if weight is None or cap is None:
        return weight, cap, False
    if float(weight) > float(cap):
        return float(cap), cap, True
    return float(weight), cap, False


def clamp_workout_to_equipment(
    workout: dict,
    catalog: dict,
    equipment: Optional[dict],
) -> dict:
    """Drop invented / unequipped SuperGrok lifts; cap prescribed loads."""
    workout = dict(workout or {})
    available = available_exercises(filter_catalog_by_equipment(catalog, equipment))
    by_id = {ex["id"]: ex for ex in available}
    by_name = {_norm_name(ex["name"]): ex for ex in available}
    kept: List[dict] = []
    for raw in workout.get("exercises") or []:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "")
        cid = match_catalog_id(name, by_id) if name else None
        cat = by_id.get(cid) if cid else None
        if not cat:
            cat = by_name.get(_norm_name(name))
        if not cat:
            continue
        if not movement_feasible(cat, equipment):
            continue
        row = dict(raw)
        row["name"] = cat["name"]
        row["id"] = cat.get("id") or row.get("id")
        row["equipment"] = cat.get("equipment") or []
        rx = dict(row.get("prescription") or {})
        w = rx.get("weight_lbs")
        try:
            w_f = float(w) if w is not None and w != "" else None
        except (TypeError, ValueError):
            w_f = None
        capped, _cap, was_capped = cap_weight_to_inventory(w_f, cat, equipment)
        if was_capped:
            rx["weight_lbs"] = capped
            note = f"Load capped at {capped:g} lb (inventory max)."
            rationale = str(row.get("rationale") or "")
            row["rationale"] = f"{rationale} {note}".strip()
        elif capped is not None:
            rx["weight_lbs"] = capped
        row["prescription"] = rx
        kept.append(row)
    workout["exercises"] = kept
    if (
        not kept
        and not workout.get("is_rest_day")
        and isinstance(equipment, dict)
    ):
        st = str(workout.get("session_type") or "").upper() or "this"
        workout["empty"] = True
        msg = str(workout.get("message") or "")
        if "invent" not in msg.lower() and "equipment" not in msg.lower():
            workout["message"] = (
                f"No accessible equipment can load a {st} lift from the library. "
                "Fix the equipment inventory — the planner will not invent lifts."
            )
    return workout


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


# Main lifts never drop below this many hard sets unless a deload (#1316).
MAIN_LIFT_MIN_SETS = 2


def pinned_lift_ids(goals: Optional[dict], letter: Optional[str]) -> List[str]:
    """Catalog ids pinned to open ``letter``, in order (#1316)."""
    pins = (goals or {}).get("pinned_lifts")
    if not isinstance(pins, dict):
        return []
    ids = pins.get(str(letter or "").strip().lower()) or []
    return [str(i) for i in ids if str(i or "").strip()]


def lift_key(item: Any, catalog_by_id: Optional[Dict[str, dict]] = None) -> str:
    """Stable id for a plan row, log row or name (id, else alias, else slug)."""
    if isinstance(item, dict):
        eid = str(item.get("id") or "").strip()
        if eid == "smith-barbell-row" and (not catalog_by_id or "smith-row" in catalog_by_id):
            return "smith-row"
        if eid:
            return eid
        item = item.get("name") or ""
    name = str(item or "")
    return (
        _canonical_exercise_id(name, catalog_by_id)
        or NAME_ALIASES.get(_norm_name(name))
        or _slug(name)
    )


def required_pinned_lifts(
    goals: Optional[dict],
    letter: Optional[str],
    catalog: Optional[dict],
    equipment: Optional[dict] = None,
) -> List[str]:
    """Pinned ids the library can actually program for ``letter`` today.

    A pin whose gear is missing or that is not in the library is not
    required, so a plan without it is not rejected forever.
    """
    pins = pinned_lift_ids(goals, letter)
    if not pins or not isinstance(catalog, dict):
        return []
    feasible = (
        filter_catalog_by_equipment(catalog, equipment)
        if isinstance(equipment, dict)
        else catalog
    )
    want = str(letter or "").strip().lower()
    ok = set()
    for ex in feasible.get("exercises") or []:
        if not isinstance(ex, dict) or ex.get("available") is False or exercise_is_retired(ex):
            continue
        types = ex.get("session_types") or []
        if isinstance(types, str):
            types = [types]
        if want in [str(t).lower() for t in types]:
            ok.add(str(ex.get("id") or _slug(str(ex.get("name") or ""))))
    return [p for p in pins if p in ok]


def missing_required_lifts(
    plan: Optional[dict], required: Sequence[str], *, ordered: bool = False
) -> List[str]:
    """Required ids absent from ``plan`` (or ["order"] when out of order)."""
    if not required:
        return []
    rows = [e for e in ((plan or {}).get("exercises") or []) if isinstance(e, dict)]
    keys = [lift_key(e) for e in rows]
    missing = [r for r in required if r not in keys]
    if missing:
        return missing
    if ordered:
        pos = [keys.index(r) for r in required]
        if pos != sorted(pos):
            return ["order"]
    return []


def _canonical_exercise_id(
    exercise_name: str,
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> Optional[str]:
    """Catalog id from exact name, row alias, slug, then NAME_ALIASES.

    Exact name wins over NAME_ALIASES so a retired row (Cable Crunch) still
    resolves for history after its selection alias points at the replacement.
    Never substring (Calf Raises ⊄ DB Calf Raises).
    """
    key = _norm_name(exercise_name)
    if not key:
        return None
    # #1444: the stored custom row must not shadow the catalog's Smith Row.
    if key in ("smith-barbell-row", "smith barbell row", "smith barbell rows"):
        if not catalog_by_id or "smith-row" in catalog_by_id:
            return "smith-row"
    if catalog_by_id:
        for eid, ex in catalog_by_id.items():
            if _norm_name(ex.get("name") or "") == key:
                return eid
        for eid, ex in catalog_by_id.items():
            for alias_name in ex.get("aliases") or []:
                if _norm_name(str(alias_name)) == key:
                    return eid
        slug = _slug(exercise_name)
        if slug in catalog_by_id:
            return slug
    alias = NAME_ALIASES.get(key)
    if alias and (not catalog_by_id or alias in catalog_by_id):
        return alias
    return None


def match_catalog_id(exercise_name: str, catalog_by_id: Dict[str, dict]) -> Optional[str]:
    return _canonical_exercise_id(exercise_name, catalog_by_id)


def _logged_catalog_id(
    exercise_name: str,
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> Optional[str]:
    """Catalog id, including an alias whose target is off the picker."""
    cid = _canonical_exercise_id(exercise_name, catalog_by_id)
    if cid:
        return cid
    return NAME_ALIASES.get(_norm_name(exercise_name))


def _performance_row(session: Session, ex: Any) -> dict:
    best_w = max(st.weight_lbs for st in ex.sets)
    # Judge progression on the first working set. Later sets that
    # fall off do not change the load (#954).
    from .session_work import working_sets

    judged = working_sets(ex)
    if not judged:
        return None
    first = judged[0]
    top = max(judged, key=lambda st: (st.weight_lbs, st.reps, st.sets))
    total_sets = sum(st.sets for st in ex.sets)
    return {
        "date": session.date,
        "session_type": session.session_type,
        "weight_lbs": float(first.weight_lbs),
        "sets": int(total_sets) if total_sets else int(first.sets),
        "reps": int(first.reps),
        "first_weight_lbs": float(first.weight_lbs),
        "first_reps": int(first.reps),
        "best_working_weight": float(best_w),
        "top_weight_lbs": float(top.weight_lbs),
        "top_reps": int(top.reps),
        "volume": float(ex.volume),
        "is_pr": bool(ex.is_pr),
    }


def last_performance(
    sessions: Sequence[Session],
    exercise_name: str,
    catalog_by_id: Optional[Dict[str, dict]] = None,
) -> Optional[dict]:
    """Most recent logged sets for an exercise (catalog id, exact name, or alias).

    A variant with no logs of its own seeds from the shared trend-group
    anchor (historical ``Tricep Pushdowns``). A sibling variant does not.
    """
    from .session_work import session_counts_for_progression

    target = _norm_name(exercise_name)
    target_id = _logged_catalog_id(exercise_name, catalog_by_id)
    ordered = sorted(
        (s for s in sessions if session_counts_for_progression(s)),
        key=lambda s: s.date,
        reverse=True,
    )

    def _scan(match) -> Optional[dict]:
        for session in ordered:
            for ex in session.exercises:
                logged = _norm_name(ex.name)
                if not logged or not ex.sets:
                    continue
                logged_id = _logged_catalog_id(ex.name, catalog_by_id)
                if not match(logged, logged_id):
                    continue
                row = _performance_row(session, ex)
                if row:
                    return row
        return None

    own = _scan(
        lambda logged, logged_id: logged == target
        or bool(target_id and logged_id and logged_id == target_id)
    )
    if own:
        return own
    group = TREND_GROUP_BY_ID.get(target_id or "")
    if not group or group == target_id:
        return None
    return _scan(lambda _logged, logged_id: logged_id == group)


def session_type_of(session: Any) -> str:
    """Session.session_type or brief dict session_type/type."""
    if isinstance(session, dict):
        return str(session.get("session_type") or session.get("type") or "").lower()
    return str(getattr(session, "session_type", "") or "").lower()


def session_date_of(session: Any) -> str:
    """Session.date or brief dict date (YYYY-MM-DD)."""
    if isinstance(session, dict):
        return str(session.get("date") or "")[:10]
    return str(getattr(session, "date", "") or "")[:10]


def _rotation_key(session: Any) -> Tuple[str, str]:
    """Training day (after-midnight cutoff, #1304), then close stamp."""
    from .training_day import session_close_dt, session_training_day

    closed = session_close_dt(session)
    stamp = closed.astimezone(timezone.utc).isoformat() if closed else ""
    return (session_training_day(session) or session_date_of(session), stamp)


def last_session_type(sessions: Sequence[Any]) -> Optional[str]:
    from .session_work import session_advances_rotation

    ordered = sorted(
        [
            s
            for s in sessions
            if session_type_of(s) in ("push", "pull", "legs")
            and session_advances_rotation(s)
        ],
        key=_rotation_key,
        reverse=True,
    )
    if not ordered:
        return None
    return session_type_of(ordered[0])


def ppl_logged_on_day(sessions: Sequence[Any], day: Optional[str]) -> Optional[str]:
    """PPL letter already logged on civil ``day``, if any.

    Charts and history still bucket by civil date. Planning / letter
    advancement uses ``training_day.ppl_logged_for_planning`` (wake window)
    when last_wake is known.
    """
    target = str(day or "")[:10]
    if not target:
        return None
    from .training_day import session_training_day

    for s in sessions or []:
        if session_training_day(s) != target:
            continue
        st = session_type_of(s)
        if st in ("push", "pull", "legs"):
            return st
    return None


def session_types_for_lift_name(
    name: str,
    catalog: Optional[dict] = None,
) -> Tuple[str, ...]:
    """Catalog PPL slots for a lift title. Empty if unknown — callers must not guess."""
    key = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not key:
        return ()
    data = catalog if isinstance(catalog, dict) else default_catalog()
    alias_id = NAME_ALIASES.get(key)
    for ex in data.get("exercises") or []:
        if not isinstance(ex, dict):
            continue
        n = re.sub(r"\s+", " ", str(ex.get("name") or "").strip().lower())
        eid = str(ex.get("id") or "").strip().lower()
        if key == n or key == eid or (alias_id and eid == alias_id):
            types = [str(t).lower() for t in (ex.get("session_types") or [])]
            return tuple(t for t in types if t in ("push", "pull", "legs"))
    return ()


def next_letter_after(letter: Optional[str], goals: dict) -> str:
    """PPL letter after ``letter``. Missing/unknown letter → rotation[0]."""
    rotation = goals.get("rotation") or ["push", "pull", "legs"]
    rotation = [str(r).lower() for r in rotation]
    last = str(letter or "").lower()
    if not last or last not in rotation:
        return rotation[0]
    idx = rotation.index(last)
    return rotation[(idx + 1) % len(rotation)]


def next_session_type(sessions: Sequence[Any], goals: dict) -> str:
    return next_letter_after(last_session_type(sessions), goals)


def days_since_last_session(sessions: Sequence[Any], as_of: Optional[str] = None) -> Optional[int]:
    from .session_work import session_counts_for_streak

    dated = [
        s
        for s in (sessions or [])
        if session_date_of(s) and session_counts_for_streak(s)
    ]
    if not dated:
        return None
    if as_of is None:
        from .timeutil import local_today_iso

        day = local_today_iso()
    else:
        day = as_of
    ordered = sorted(dated, key=session_date_of, reverse=True)
    try:
        last = datetime.strptime(session_date_of(ordered[0]), "%Y-%m-%d")
        today = datetime.strptime(str(day)[:10], "%Y-%m-%d")
        return max(0, (today - last).days)
    except ValueError:
        return None


# Continuity phases after training silence (not the same as in-cycle weekly volume gaps).
# Long-term target stays ≈4–8 hard sets/muscle/week; these scales only control
# how fast we approach that band after a layoff (load + volume ramp).
_CONTINUITY_PHASES: Tuple[Tuple[Optional[int], str, str, float, float, float, bool], ...] = (
    # max_days (inclusive), id, label, load_mult, volume_band_scale, session_cap_scale, allow_progression
    (6, "normal", "Normal", 1.0, 1.0, 1.0, True),
    (13, "rusty", "Rusty", 0.925, 1.0, 0.95, False),
    (27, "return", "Return", 0.85, 0.78, 0.85, False),
    (59, "reentry", "Re-entry", 0.775, 0.60, 0.70, False),
    (None, "restart", "Restart", 0.70, 0.50, 0.65, False),
)


def training_continuity(
    days_since: Optional[int],
) -> Dict[str, Any]:
    """Map days since last real session → load/volume ramp for prescriptions.

    ``days_since is None`` (no logs) is treated as restart — starter-friendly
    volume, not a full 4–8 chase on day one.
    """
    if days_since is None:
        days_key: Optional[int] = None
        phase = _CONTINUITY_PHASES[-1]
    else:
        days_key = max(0, int(days_since))
        phase = _CONTINUITY_PHASES[-1]
        for max_d, pid, label, load_m, vol_s, cap_s, allow_prog in _CONTINUITY_PHASES:
            if max_d is None or days_key <= max_d:
                phase = (max_d, pid, label, load_m, vol_s, cap_s, allow_prog)
                break

    _max_d, pid, label, load_m, vol_s, cap_s, allow_prog = phase
    load_cut_pct = int(round((1.0 - float(load_m)) * 100))
    if pid == "normal":
        summary = "Continuity normal — full progression and volume band."
    elif days_key is None:
        summary = (
            "No recent lift logs — restart: conservative volume, "
            "build continuity before chasing prior loads."
        )
    else:
        summary = (
            f"{label} · {days_key}d since last log · loads −{load_cut_pct}% vs last "
            f"working weight · volume ramping (don’t chase old PRs this week)."
        )
    return {
        "phase": pid,
        "label": label,
        "days_since": days_key,
        "load_multiplier": float(load_m),
        "volume_band_scale": float(vol_s),
        "session_cap_scale": float(cap_s),
        "allow_load_progression": bool(allow_prog),
        "load_cut_pct": load_cut_pct,
        "summary": summary,
    }


def scale_muscle_targets_for_continuity(
    bands: Dict[str, Dict[str, float]],
    continuity: Dict[str, Any],
) -> Dict[str, Dict[str, float]]:
    """Shrink weekly min/max bands during return phases (don’t fill multi-week debt)."""
    scale = float(continuity.get("volume_band_scale") or 1.0)
    if scale >= 0.999:
        return bands
    out: Dict[str, Dict[str, float]] = {}
    for m, band in bands.items():
        lo = float(band.get("min") or 4)
        hi = float(band.get("max") or 8)
        # Keep a usable band; floor so zeros don’t collapse the model
        new_lo = max(1.0, round(lo * scale, 2))
        new_hi = max(new_lo + 1.0, round(hi * scale, 2))
        out[m] = {
            "min": new_lo,
            "max": new_hi,
            "priority": bool(band.get("priority")),
        }
    return out


def progression_band(catalog_ex: Optional[dict]) -> Tuple[int, int]:
    """Compound 5–9, isolation 8–15. Missing movement is a compound.

    A row with ``rep_band_locked`` keeps its own catalog band (the new
    selectorized machines are 10–15). Every other row stays on the class band.
    """
    raw = catalog_ex or {}
    if raw.get("rep_band_locked"):
        rr = raw.get("rep_range") or []
        try:
            lo, hi = int(rr[0]), int(rr[1])
        except (TypeError, ValueError, IndexError):
            lo, hi = 0, 0
        if hi > lo > 0:
            return lo, hi
    movement = str(raw.get("movement") or "compound").strip().lower()
    if movement == "isolation":
        return ISOLATION_REP_BAND
    return COMPOUND_REP_BAND


def rep_range_label(band: Tuple[int, int]) -> str:
    return f"{int(band[0])}-{int(band[1])}"


def _is_lower_body(catalog_ex: dict) -> bool:
    prim = {
        normalize_muscle(m) for m in (catalog_ex.get("primary_muscles") or [])
    }
    return bool(prim & LOWER_BODY_MUSCLES)


def _db_step_lbs(last_weight: Optional[float]) -> float:
    """+5 lb, or +2.5 lb when the logged load sits on a 2.5 lb grid."""
    if last_weight is None:
        return 5.0
    rem = round(float(last_weight) % 5.0, 1)
    if abs(rem - 2.5) < 0.05:
        return 2.5
    return 5.0


def _implement_kind(catalog_ex: dict, equipment: Optional[dict]) -> str:
    """db | pin | bar | unknown. Optional machine beats optional smith."""
    required = set(movement_required_tags(catalog_ex))
    any_tags = set(movement_any_tags(catalog_ex))
    if isinstance(equipment, dict):
        from .equipment_store import owned_equipment_tags

        owned = owned_equipment_tags(equipment)
        if owned:
            any_tags = {t for t in any_tags if t in owned}
    if required & DB_LOAD_TAGS:
        return "db"
    if required & PIN_LOAD_TAGS:
        return "pin"
    if required & BAR_LOAD_TAGS:
        return "bar"
    if any_tags & PIN_LOAD_TAGS:
        return "pin"
    if any_tags & BAR_LOAD_TAGS:
        return "bar"
    if any_tags & DB_LOAD_TAGS:
        return "db"
    return "unknown"


def load_step_lbs(
    catalog_ex: dict,
    last_weight: Optional[float],
    equipment: Optional[dict] = None,
) -> float:
    """One load step for this implement.

    DB +5 lb (2.5 lb when the rack's last log shows it). Cable or machine
    next pin is +5 lb. Barbell or Smith is +5 lb upper body, +10 lb lower.
    """
    try:
        explicit = float((catalog_ex or {}).get("load_step_lbs") or 0)
    except (TypeError, ValueError):
        explicit = 0.0
    if explicit > 0:
        return explicit
    kind = _implement_kind(catalog_ex, equipment)
    if kind == "db":
        return _db_step_lbs(last_weight)
    if kind == "pin":
        return 5.0
    if kind == "bar":
        return 10.0 if _is_lower_body(catalog_ex) else 5.0
    return 5.0


def _shift_load(weight: float, step: float, *, up: bool) -> float:
    weight = float(weight)
    step = float(step)
    if up:
        return round(weight + step, 1)
    dropped = round(weight - step, 1)
    if dropped <= 0:
        if weight >= step:
            return round(step, 1)
        return round(weight, 1)
    return dropped


def _target_held_at_cap(judged_reps: int, hi: int) -> int:
    """+1 rep until the top of the band, then stay there."""
    if int(judged_reps) + 1 <= int(hi):
        return int(judged_reps) + 1
    return int(hi)


def resolve_load_cap(
    catalog_ex: dict,
    equipment: Optional[dict],
    explicit: Optional[float] = None,
) -> Optional[float]:
    """Equipment max for this lift. Library fallback: DBs 50, FITBENCH 30."""
    if explicit is not None:
        try:
            return float(explicit)
        except (TypeError, ValueError):
            return None
    if not isinstance(equipment, dict):
        return None
    cap = available_load_lbs(catalog_ex, equipment)
    from .equipment_store import owned_equipment_items

    items = owned_equipment_items(equipment)
    by_tag = {str(i.get("tag") or ""): i for i in items}
    tags = set(movement_required_tags(catalog_ex)) | set(movement_any_tags(catalog_ex))
    for item in items:
        blob = " ".join(
            str(item.get(k) or "") for k in ("tag", "name", "id")
        ).lower()
        if "fitbench" in blob:
            tags.add("fitbench")
    for tag, known in LIBRARY_LOAD_CAPS.items():
        if tag not in tags:
            continue
        item = by_tag.get(tag)
        item_max = None if not isinstance(item, dict) else item.get("max_weight_lbs")
        if item_max is None:
            cap = known if cap is None else min(float(cap), float(known))
    return cap


def _judged_set(last: dict) -> Tuple[float, int]:
    """First working set. Later sets do not pick the load."""
    weight = last.get("first_weight_lbs")
    reps = last.get("first_reps")
    if weight is None:
        weight = last.get("weight_lbs")
    if reps is None:
        reps = last.get("reps")
    return float(weight), int(reps)


def prescribe(
    catalog_ex: dict,
    last: Optional[dict],
    *,
    recovery_score: Optional[float] = None,
    continuity: Optional[Dict[str, Any]] = None,
    default_hard_sets: Optional[int] = None,
    rhr_under_recovered: bool = False,
    equipment: Optional[dict] = None,
    load_cap: Optional[float] = None,
    deload: bool = False,
    weighins: Optional[Sequence[Any]] = None,
    as_of: Optional[str] = None,
) -> dict:
    """Double progression from the first working set of the last log.

    Compound band is 5–9. Isolation band is 8–15. One implement step on a
    miss of either end. A deload flag, RHR under-recovery, or recovery
    below 50 blocks a load increase and the 10% deload cut wins. Continuity
    phases that are not normal keep their ramp and do not progress.

    Set volume is seeded from goals.default_hard_sets, never catalog default_sets=3.
    """
    lo, hi = progression_band(catalog_ex)
    label = rep_range_label((lo, hi))
    assisted = catalog_is_assisted(catalog_ex)
    if load_cap is None:
        load_cap = resolve_load_cap(catalog_ex, equipment)
    if default_hard_sets is not None:
        sets = max(1, int(default_hard_sets))
    else:
        try:
            raw_i = int(catalog_ex.get("default_sets") or 0)
        except (TypeError, ValueError):
            raw_i = 0
        # Blind catalog default_sets=3 is junk volume (DeanT / default_hard_sets=2).
        sets = 2 if raw_i in (0, 3) else raw_i
    reps = int(catalog_ex.get("default_reps") or 10)
    weight: Optional[float] = None
    rationale = "No history for this lift — seeded from the generator."
    reason = "seed"
    target_reps = reps
    cont = continuity or training_continuity(0)
    allow_prog = bool(cont.get("allow_load_progression", True))
    load_m = float(cont.get("load_multiplier") or 1.0)
    continuity_cut = False
    anchor: Optional[float] = None
    judged_reps: Optional[int] = None

    if last:
        anchor, judged_reps = _judged_set(last)
        weight = anchor
        sets = int(last.get("sets") or sets)
        sets = max(1, min(4, sets))
        if not allow_prog:
            continuity_cut = True
            # A lighter bar is easier. On an assisted machine, easier is more pin.
            if assisted and load_m < 1:
                weight = round(anchor * (2.0 - load_m), 1)
            else:
                weight = round(anchor * load_m, 1)
            if assisted and load_cap is not None and weight > float(load_cap) + 1e-9:
                weight = round(float(load_cap), 1)
            target_reps = lo
            reps = lo
            reason = "deload_override"
            if cont.get("phase") in ("reentry", "restart"):
                sets = max(1, min(sets, 2))
            elif cont.get("phase") == "return":
                sets = max(1, min(sets, 3))
            cut = int(cont.get("load_cut_pct") or round((1.0 - load_m) * 100))
            days = cont.get("days_since")
            days_txt = f"{days}d since last log" if days is not None else "no recent logs"
            if assisted:
                rationale = (
                    f"{cont.get('label') or 'Return'} ({days_txt}): "
                    f"{anchor:g} lb assist last on {last['date']} → {weight:g} lb assist "
                    f"(+{cut}% assistance), {format_rx(None, reps, sets)} to re-establish before progressing."
                )
            else:
                rationale = (
                    f"{cont.get('label') or 'Return'} ({days_txt}): "
                    f"{anchor:g} lb last on {last['date']} → {weight:g} lb "
                    f"(−{cut}%), {format_rx(None, reps, sets)} to re-establish before progressing."
                )
        elif judged_reps < lo:
            step = load_step_lbs(catalog_ex, anchor, equipment)
            if assisted:
                nxt = _shift_load(anchor, step, up=True)
                if load_cap is not None and nxt > float(load_cap) + 1e-9:
                    weight = round(float(load_cap), 1)
                    target_reps = _target_held_at_cap(judged_reps, hi)
                    reason = "hold_plus1"
                else:
                    weight = nxt
                    target_reps = lo
                    reason = "add_assistance"
            else:
                weight = _shift_load(anchor, step, up=False)
                target_reps = lo
                reason = "drop_load"
        elif judged_reps >= hi:
            step = load_step_lbs(catalog_ex, anchor, equipment)
            if assisted:
                nxt = _reduce_assistance(anchor, step)
                if nxt < anchor - 1e-9:
                    weight = nxt
                    target_reps = lo
                    reason = "reduce_assistance"
                else:
                    weight = anchor
                    target_reps = _target_held_at_cap(judged_reps, hi)
                    reason = "hold_plus1"
            else:
                nxt = _shift_load(anchor, step, up=True)
                if load_cap is not None and nxt > float(load_cap) + 1e-9:
                    weight = round(float(load_cap), 1)
                    target_reps = _target_held_at_cap(judged_reps, hi)
                    reason = "hold_plus1"
                else:
                    weight = nxt
                    target_reps = lo
                    reason = "add_load"
        else:
            weight = anchor
            target_reps = judged_reps + 1
            reason = "hold_plus1"
        reps = target_reps

    # Recovery under 50, an RHR flag, or an explicit deload blocks a harder
    # step. A normal lift does not add load. An assisted lift does not drop
    # the pin. The cut then makes the set easier: −10% load, or +10% assist.
    wants_cut = bool(deload) or bool(rhr_under_recovered) or (
        recovery_score is not None and float(recovery_score) < 50
    )
    if wants_cut and last and not continuity_cut:
        if weight is not None and anchor is not None:
            harder = (
                weight < anchor - 1e-9 if assisted else weight > anchor + 1e-9
            )
            if harder:
                weight = anchor
                target_reps = lo
                reps = lo
        reason = "deload_override"
    if wants_cut and weight is not None:
        before = weight
        if assisted:
            weight = round(float(weight) * 1.1, 1)
            if load_cap is not None and weight > float(load_cap) + 1e-9:
                weight = round(float(load_cap), 1)
        else:
            weight = round(float(weight) * 0.9, 1)
        # Continuity keeps the ramp sentence written above. Other paths
        # rebuild the rationale after this cut.
        moved = (
            weight > before + 1e-9 if assisted else weight < before - 1e-9
        )
        if continuity_cut and moved:
            if assisted:
                tail = " ~10% more assistance."
            else:
                tail = " ~10% load deload."
            if rhr_under_recovered:
                rationale += " RHR under-recovered →" + tail
            elif deload and (
                recovery_score is None or float(recovery_score) >= 50
            ):
                rationale += " Deload flag →" + tail
            else:
                rationale += " Recovery moderate/low →" + tail

    capped_to_max = False
    if load_cap is not None and weight is not None and weight > float(load_cap) + 1e-9:
        weight = round(float(load_cap), 1)
        capped_to_max = True
        if reason in ("add_load", "add_assistance"):
            reason = "hold_plus1"
            judged = int(judged_reps if judged_reps is not None else hi)
            target_reps = _target_held_at_cap(judged, hi)
            reps = target_reps

    if last and not continuity_cut:
        when = last.get("date") or "last session"
        shown = f"{anchor:g}" if anchor is not None else "?"
        got = f"{weight:g}" if weight is not None else "—"
        if reason == "add_load":
            rationale = (
                f"First working set {judged_reps} at the top of {label} "
                f"on {when} @ {shown} lb → {got} lb, target {target_reps}."
            )
        elif reason == "reduce_assistance":
            rationale = (
                f"First working set {judged_reps} at the top of {label} "
                f"on {when} @ {shown} lb assist → {got} lb assist, target {target_reps}."
            )
        elif reason == "add_assistance":
            rationale = (
                f"First working set {judged_reps} under {label} "
                f"on {when} @ {shown} lb assist → {got} lb assist, target {target_reps}."
            )
        elif reason == "drop_load":
            rationale = (
                f"First working set {judged_reps} under {label} "
                f"on {when} @ {shown} lb → {got} lb, target {target_reps}."
            )
        elif reason == "hold_plus1":
            if judged_reps is not None and judged_reps >= hi:
                rationale = (
                    f"First working set {judged_reps} at the top of {label} "
                    f"on {when} @ {shown} lb stays {got} lb, target {target_reps}."
                )
            else:
                rationale = (
                    f"First working set {judged_reps} inside {label} "
                    f"on {when} @ {shown} lb → {got} lb, target {target_reps}."
                )
        elif reason == "deload_override":
            if assisted:
                rationale = (
                    f"Deload override on {when} @ {shown} lb assist → {got} lb assist, "
                    f"target {target_reps}. No assistance decrease."
                )
                tail = " ~10% more assistance."
            else:
                rationale = (
                    f"Deload override on {when} @ {shown} lb → {got} lb, "
                    f"target {target_reps}. No load increase."
                )
                tail = " ~10% load deload."
            if rhr_under_recovered:
                rationale += " RHR under-recovered →" + tail
            elif deload and (
                recovery_score is None or float(recovery_score) >= 50
            ):
                rationale += " Deload flag →" + tail
            elif recovery_score is not None and float(recovery_score) < 50:
                rationale += " Recovery moderate/low →" + tail

    if capped_to_max and weight is not None:
        if assisted:
            rationale += f" Assistance held at {weight:g} lb (equipment max)."
        else:
            rationale += f" Load held at {weight:g} lb (equipment max)."

    result = {
        "weight_lbs": weight,
        "load": weight,
        "sets": sets,
        "reps": int(target_reps),
        "target_reps": int(target_reps),
        "rep_range": [lo, hi],
        "rep_range_label": label,
        "progression_reason": reason,
        "rationale": rationale,
        "last": last,
        "continuity_phase": cont.get("phase"),
    }
    return _attach_assisted_plan(result, catalog_ex, as_of=as_of, weighins=weighins)


def _session_is_deload(session: Any) -> bool:
    """A logged deload is not a double-progression baseline."""
    if isinstance(session, dict):
        flagged = bool(session.get("deload") or session.get("deload_week"))
        kind = str(session.get("session_type") or session.get("type") or "")
        notes = str(session.get("notes") or "")
    else:
        flagged = bool(
            getattr(session, "deload", False) or getattr(session, "deload_week", False)
        )
        kind = str(getattr(session, "session_type", "") or "")
        notes = str(getattr(session, "notes", "") or "")
    return flagged or kind.strip().lower() == "deload" or "deload" in notes.lower()


def _set_entry_from_dict(raw: dict) -> Optional[SetEntry]:
    weight = raw.get("weight_lbs")
    if weight is None:
        weight = raw.get("best_working_weight")
    reps = raw.get("reps")
    if weight is None or reps is None:
        return None
    try:
        count = raw.get("sets")
        if isinstance(count, list):
            count = 1
        return SetEntry(
            weight_lbs=float(weight),
            sets=int(count or 1),
            reps=int(reps),
        )
    except (TypeError, ValueError):
        return None


def _exercise_from_dict(raw: dict) -> Optional[ExerciseEntry]:
    name = str(raw.get("name") or raw.get("exercise") or "").strip()
    if not name:
        return None
    sets: List[SetEntry] = []
    raw_sets = raw.get("sets")
    if isinstance(raw_sets, list):
        for st in raw_sets:
            if isinstance(st, SetEntry):
                sets.append(st)
            elif isinstance(st, dict):
                parsed = _set_entry_from_dict(st)
                if parsed:
                    sets.append(parsed)
    if not sets:
        summary = _set_entry_from_dict(raw)
        if summary:
            sets.append(summary)
    if not sets:
        return None
    return ExerciseEntry(name=name, sets=sets)


def progression_sessions(sessions: Sequence[Any]) -> List[Session]:
    """Non-deload logs as Session models. Dict briefs are accepted."""
    from .session_work import session_counts_for_progression

    out: List[Session] = []
    for session in sessions or []:
        if not session_counts_for_progression(session):
            continue
        if _session_is_deload(session):
            continue
        if isinstance(session, Session):
            out.append(session)
            continue
        if not isinstance(session, dict):
            continue
        exercises: List[ExerciseEntry] = []
        for ex in session.get("exercises") or []:
            if isinstance(ex, ExerciseEntry):
                exercises.append(ex)
            elif isinstance(ex, dict):
                parsed = _exercise_from_dict(ex)
                if parsed:
                    exercises.append(parsed)
        if not exercises:
            continue
        out.append(
            Session(
                date=str(session.get("date") or "")[:10],
                session_type=str(
                    session.get("session_type") or session.get("type") or ""
                ),
                exercises=exercises,
                notes=str(session.get("notes") or ""),
            )
        )
    return out


def _catalog_index(catalog: Optional[dict]) -> Dict[str, dict]:
    out: Dict[str, dict] = {}
    for ex in (catalog or {}).get("exercises") or []:
        if isinstance(ex, dict) and ex.get("id"):
            out[str(ex["id"])] = ex
    return out


def _catalog_row_for_name(name: str, catalog: Optional[dict]) -> dict:
    by_id = _catalog_index(catalog)
    cid = match_catalog_id(name, by_id) if name and by_id else None
    if cid and cid in by_id:
        return by_id[cid]
    key = _norm_name(name)
    for ex in (catalog or {}).get("exercises") or []:
        if isinstance(ex, dict) and _norm_name(str(ex.get("name") or "")) == key:
            return ex
    return {"name": name, "movement": "compound"}


def _fmt_load(weight: float) -> str:
    if abs(float(weight) - round(float(weight))) < 1e-9:
        return str(int(round(float(weight))))
    return f"{float(weight):g}"


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or isinstance(value, list):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return n


def _optional_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _llm_sets(row: dict, rx: dict) -> Optional[int]:
    return _positive_int(row.get("sets")) or _positive_int(rx.get("sets"))


def _llm_weight(row: dict, rx: dict) -> Optional[float]:
    for src in (row, rx):
        for key in ("weight_lbs", "load"):
            weight = _optional_float(src.get(key))
            if weight is not None:
                return weight
    return None


def _llm_reps(row: dict, rx: dict) -> Optional[int]:
    return _positive_int(row.get("reps")) or _positive_int(rx.get("reps"))


def conservative_new_lift_lbs(
    catalog_ex: dict,
    equipment: Optional[dict] = None,
) -> float:
    """Ceiling for a lift with no usable log. Inventory max can only lower it."""
    kind = _implement_kind(catalog_ex or {}, equipment)
    cap = float(NEW_LIFT_LOAD_CAP_LBS.get(kind, 45.0))
    owned = resolve_load_cap(catalog_ex or {}, equipment)
    if owned is not None:
        cap = min(cap, float(owned))
    return cap


def _history_load_reason(rx: dict) -> str:
    last = rx.get("last") or {}
    anchor = last.get("first_weight_lbs")
    if anchor is None:
        anchor = last.get("weight_lbs")
    judged = last.get("first_reps")
    if judged is None:
        judged = last.get("reps")
    weight = rx.get("weight_lbs")
    reps = rx.get("reps")
    verb = {
        "hold_plus1": "hold",
        "add_load": "add to",
        "drop_load": "drop to",
        "reduce_assistance": "assistance reduced",
        "add_assistance": "assistance increased",
        "deload_override": "deload",
    }.get(str(rx.get("progression_reason") or ""), "set")
    return (
        f"{_fmt_load(float(anchor))}×{int(judged)} last first set → "
        f"{verb} {_fmt_load(float(weight))}, aim {int(reps)}"
    )


_ASSISTED_PLAN_KEYS = (
    "load_reason",
    "assistance_lbs",
    "effective_load_lbs",
    "effective_load_source",
    "weighin_days_away",
)


def _attach_assisted_plan(
    rx: dict,
    catalog_ex: Optional[dict],
    *,
    as_of: Optional[str],
    weighins: Optional[Sequence[Any]],
) -> dict:
    """Add assisted fields only. Other lifts stay key-identical."""
    if not catalog_is_assisted(catalog_ex):
        return rx
    weight = rx.get("weight_lbs")
    if weight is None:
        return rx
    for key in (
        "assistance_lbs",
        "effective_load_lbs",
        "effective_load_source",
        "weighin_days_away",
    ):
        rx.pop(key, None)
    rx.update(assisted_plan_fields(float(weight), as_of, weighins))
    if rx.get("last"):
        rx["load_reason"] = _history_load_reason(rx)
    return rx


def _copy_assisted_keys(src: dict, *dests: dict) -> None:
    for key in _ASSISTED_PLAN_KEYS:
        if src.get(key) is None:
            continue
        for dest in dests:
            dest[key] = src[key]


def _plan_day(as_of: Optional[str]) -> Optional[str]:
    day = str(as_of or "")[:10]
    if len(day) == 10:
        return day
    return None


def clamp_llm_plan_loads(workout: dict, sessions: Sequence[Any], catalog: Optional[dict], **kwargs: Any) -> dict:
    """SOP clamp, then the catalog guard (resolve, substitute or drop, start load)."""
    from .catalog_guard import apply_catalog_guard, guard_plan

    guarded = apply_catalog_guard(catalog) if isinstance(catalog, dict) else catalog
    out = _clamp_llm_plan_loads_unguarded(workout, sessions, guarded, **kwargs)
    if not isinstance(guarded, dict):
        return out
    try:
        return guard_plan(
            out,
            guarded,
            sessions,
            equipment=kwargs.get("equipment"),
            as_of=kwargs.get("as_of"),
        )
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger("fitdash.catalog_guard").exception("guard_plan failed")
        return out


def _clamp_llm_plan_loads_unguarded(
    workout: dict,
    sessions: Sequence[Any],
    catalog: Optional[dict],
    *,
    goals: Optional[dict] = None,
    recovery: Optional[dict] = None,
    equipment: Optional[dict] = None,
    as_of: Optional[str] = None,
    weighins: Optional[Sequence[Any]] = None,
) -> dict:
    """Overwrite LLM load and reps with the SOP target when a log exists.

    Exercise choice, order, and set count stay with the model. A logged
    deload is not the baseline. Today's deload flag, recovery under 50, or
    an RHR under-recovery flag still wins through ``prescribe``. A lift
    with no history keeps the model number up to ``NEW_LIFT_LOAD_CAP_LBS``.
    """
    workout = dict(workout or {})
    exercises = workout.get("exercises")
    if not isinstance(exercises, list):
        return workout
    goals = goals if isinstance(goals, dict) else {}
    recovery = recovery if isinstance(recovery, dict) else {}
    inputs = recovery.get("inputs") if isinstance(recovery.get("inputs"), dict) else {}
    deload = bool(
        goals.get("deload") or goals.get("deload_week") or recovery.get("deload")
    )
    score = _optional_float(recovery.get("score"))
    rhr = bool(
        recovery.get("rhr_under_recovered") or inputs.get("rhr_under_recovered")
    )
    equip = equipment if isinstance(equipment, dict) else None
    usable = progression_sessions(sessions)
    continuity = training_continuity(
        days_since_last_session(sessions or [], as_of=_plan_day(as_of))
    )
    hard = _positive_int(goals.get("default_hard_sets"))
    by_id = _catalog_index(catalog)
    clamped: List[dict] = []
    for raw in exercises:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        name = str(row.get("name") or row.get("exercise") or "").strip()
        if not name:
            continue
        row["name"] = name
        cat = _catalog_row_for_name(name, catalog)
        rx_in = dict(row.get("prescription") or {})
        llm_sets = _llm_sets(row, rx_in)
        last = last_performance(usable, name, by_id or None)
        rx = prescribe(
            cat,
            last,
            recovery_score=score,
            continuity=continuity,
            default_hard_sets=hard,
            rhr_under_recovered=rhr,
            equipment=equip,
            deload=deload,
            weighins=weighins,
            as_of=as_of,
        )
        if last and rx.get("weight_lbs") is not None:
            source = (
                "deload"
                if rx.get("progression_reason") == "deload_override"
                else "sop"
            )
            weight = float(rx["weight_lbs"])
            reps = int(rx["reps"])
            load_reason = _history_load_reason(rx)
            row["progression_reason"] = rx.get("progression_reason")
            row["rep_range"] = rx.get("rep_range_label")
            row["target_reps"] = reps
            rx_in["progression_reason"] = rx.get("progression_reason")
            rx_in["rep_range"] = rx.get("rep_range")
            rx_in["rep_range_label"] = rx.get("rep_range_label")
            rx_in["target_reps"] = reps
        else:
            source = "llm_new"
            cap = conservative_new_lift_lbs(cat, equip)
            guessed = _llm_weight(row, rx_in)
            reps = _llm_reps(row, rx_in)
            if reps is None:
                reps = int((rx.get("rep_range") or [5])[0])
            if guessed is None:
                weight = cap
                load_reason = (
                    f"no history → conservative default {_fmt_load(cap)}, aim {reps}"
                )
            elif guessed > cap + 1e-9:
                weight = cap
                load_reason = f"no history → capped at {_fmt_load(cap)}, aim {reps}"
            else:
                weight = guessed
                load_reason = (
                    f"no history → kept LLM {_fmt_load(weight)}, aim {reps}"
                )
            row["target_reps"] = reps
            rx_in["target_reps"] = reps
            if rx.get("rep_range_label") and row.get("rep_range") is None:
                row["rep_range"] = rx.get("rep_range_label")
                rx_in["rep_range_label"] = rx.get("rep_range_label")
        chosen_sets = llm_sets if llm_sets is not None else _positive_int(rx.get("sets"))
        if chosen_sets is not None:
            row["sets"] = chosen_sets
            rx_in["sets"] = chosen_sets
        row["weight_lbs"] = weight
        row["load"] = weight
        row["reps"] = reps
        row["load_source"] = source
        row["load_reason"] = load_reason
        rx_in["weight_lbs"] = weight
        rx_in["load"] = weight
        rx_in["reps"] = reps
        rx_in["load_source"] = source
        rx_in["load_reason"] = load_reason
        if catalog_is_assisted(cat):
            had_last = "last" in row
            row["weight_lbs"] = weight
            row["last"] = last
            row["progression_reason"] = rx.get("progression_reason") or row.get(
                "progression_reason"
            )
            _attach_assisted_plan(row, cat, as_of=as_of, weighins=weighins)
            if not had_last:
                row.pop("last", None)
            _copy_assisted_keys(row, rx_in)
        row["prescription"] = rx_in
        clamped.append(row)
    workout["exercises"] = clamped
    return workout


def _remainder_plan_rows(lifts: Sequence[dict], pool: Sequence[dict]) -> List[dict]:
    """Plan rows for the frozen remainder. Sets and tonnage stay as subtracted."""
    from .training_day import lift_leaf_key

    by_key: Dict[str, dict] = {}
    for ex in pool or []:
        key = lift_leaf_key(str(ex.get("name") or ""))
        if key and key not in by_key:
            by_key[key] = ex
    rows: List[dict] = []
    for lift in lifts or []:
        match = by_key.get(str(lift.get("slug") or "")) or {}
        sets = int(lift.get("sets") or 0)
        reps = int(lift.get("reps") or 0)
        weight = lift.get("weight_lbs")
        volume = float(lift.get("volume") or 0)
        prescription = {
            "weight_lbs": weight,
            "load": weight,
            "sets": sets,
            "reps": reps,
            "volume": volume,
            "planned_sets": lift.get("planned_sets"),
            "planned_volume": lift.get("planned_volume"),
        }
        rows.append(
            {
                "id": match.get("id") or str(lift.get("slug") or "")[3:],
                "name": lift.get("name") or match.get("name"),
                "primary_muscles": list(match.get("primary_muscles") or []),
                "secondary_muscles": list(match.get("secondary_muscles") or []),
                "movement": match.get("movement"),
                "equipment": match.get("equipment"),
                "load": weight,
                "weight_lbs": weight,
                "sets": sets,
                "reps": reps,
                "volume": volume,
                "prescription": prescription,
                "set_credits": {},
                "rationale": "Remaining sets and volume from the frozen session.",
                "last": None,
            }
        )
    return rows


def _stamp_plan_remainder(plan: dict, remainder: Optional[dict], objective: Any) -> dict:
    from .training_day import remainder_public

    public = remainder_public(remainder)
    if public is None:
        return plan
    plan["remainder"] = public
    plan["training_objective"] = objective
    ctx = plan.get("context")
    if isinstance(ctx, dict):
        ctx["remainder"] = public
        ctx["training_objective"] = objective
    return plan


def _row_sets(row: dict) -> int:
    try:
        return int((row.get("prescription") or {}).get("sets") or 0)
    except (TypeError, ValueError):
        return 0


def _resize_plan_row(row: dict, sets: int, sec_frac: float) -> None:
    sets = max(0, int(sets))
    rx = dict(row.get("prescription") or {})
    rx["sets"] = sets
    row["prescription"] = rx
    credits = credit_sets_for_exercise(
        row.get("primary_muscles") or [],
        row.get("secondary_muscles") or [],
        sets,
        secondary_fraction=sec_frac,
    )
    row["set_credits"] = {k: round(v, 2) for k, v in credits.items()}


def _sum_row_sets(rows: Sequence[dict]) -> int:
    return sum(_row_sets(row) for row in rows)


def _progression_score(row: dict) -> float:
    last = row.get("last") if isinstance(row.get("last"), dict) else {}
    rx = row.get("prescription") if isinstance(row.get("prescription"), dict) else {}
    try:
        weight = float(last.get("weight_lbs") or rx.get("weight_lbs") or 0)
        reps = float(last.get("reps") or rx.get("reps") or 0)
    except (TypeError, ValueError):
        return 0.0
    return weight * max(reps, 1.0)


def _variant_keep_rank(row: dict, fam: str, last_family_ids: Optional[dict]) -> tuple:
    """Higher rank stays. Rotation (not the last variant) wins, then progression."""
    last_id = str((last_family_ids or {}).get(fam) or "")
    eid = str(row.get("id") or "")
    rotation = 0 if last_id and eid == last_id else 1
    return (rotation, _progression_score(row), int(row.get("priority") or 0))


def collapse_family_duplicates(
    rows: Sequence[dict],
    *,
    bands: Optional[dict] = None,
    done: Optional[dict] = None,
    last_family_ids: Optional[dict] = None,
    session_cap: int = 14,
    sec_frac: float = 0.5,
    biceps_under: bool = False,
) -> List[dict]:
    """One exercise per family. Curls may be two only while biceps are under target
    and the session is within the set cap. Freed shrug sets go to an under-target
    muscle other than traps.
    """
    kept: List[dict] = [row for row in rows if isinstance(row, dict)]
    bands = bands or {}
    logged = dict(done or {})
    session_sets = _sum_row_sets(kept)
    curl_cap = 2 if biceps_under and session_sets <= int(session_cap) else 1

    def _cap(fam: str) -> int:
        if fam == CURL_FAMILY:
            return curl_cap
        return 1

    # Only shrug, curl, and hinge are collapsed here. Legs still pairs
    # hack squat with leg press; that knee-family pairing is intentional.
    groups: Dict[str, List[dict]] = {}
    for row in kept:
        fam = pattern_family(row)
        if fam in (SHRUG_FAMILY, CURL_FAMILY):
            groups.setdefault(fam, []).append(row)
    hinges = [row for row in kept if primary_hinge_key(row)]
    if len(hinges) > 1:
        groups["__hinge__"] = hinges

    for fam, group in list(groups.items()):
        cap = 1 if fam == "__hinge__" else _cap(fam)
        if fam == SHRUG_FAMILY:
            for row in group:
                extra = _row_sets(row) - 2
                if extra > 0 and row in kept:
                    _resize_plan_row(row, 2, sec_frac)
        if len(group) <= cap:
            continue
        rank_fam = "" if fam == "__hinge__" else fam
        ranked = sorted(
            group,
            key=lambda row: _variant_keep_rank(
                row,
                rank_fam or (primary_hinge_key(row) or ""),
                last_family_ids,
            ),
            reverse=True,
        )
        for row in ranked[cap:]:
            if row in kept:
                kept.remove(row)
    freed = _sum_row_sets(list(rows)) - _sum_row_sets(kept)
    # Shrug sets we capped also count as freed only when a duplicate left.
    # Recompute from the dropped rows so a capped single shrug's extra sets move too.
    dropped_sets = 0
    kept_ids = {id(row) for row in kept}
    for row in rows:
        if id(row) not in kept_ids:
            dropped_sets += _row_sets(row)
    shrug_trim = 0
    for row in kept:
        if pattern_family(row) == SHRUG_FAMILY and _row_sets(row) == 2:
            original = next((src for src in rows if src is row), None)
            if original is not None:
                shrug_trim += max(0, _row_sets(original) - 2)
    freed = dropped_sets + shrug_trim
    if freed <= 0:
        return kept

    def _primaries(row: dict) -> List[str]:
        return [normalize_muscle(m) for m in (row.get("primary_muscles") or [])]

    def _under(muscle: str) -> bool:
        band = bands.get(muscle) or {}
        try:
            lo = float(band.get("min") or 4)
        except (TypeError, ValueError):
            lo = 4.0
        return float(logged.get(muscle) or 0) < lo

    dropped_shrug = any(pattern_family(row) == SHRUG_FAMILY and row not in kept for row in rows)
    session_sets = _sum_row_sets(kept)

    def _eligible(row: dict) -> bool:
        prim = _primaries(row)
        if not prim or str(row.get("movement") or "") == "compound":
            return False
        if _row_sets(row) >= 3:
            return False
        if pattern_family(row) == SHRUG_FAMILY or primary_hinge_key(row):
            return False
        if dropped_shrug and all(m == "traps" for m in prim):
            return False
        return any(_under(m) for m in prim)

    while freed > 0:
        candidates = [row for row in kept if _eligible(row)]
        if not candidates:
            break
        candidates.sort(
            key=lambda row: (
                -sum(1 for m in _primaries(row) if _under(m)),
                _row_sets(row),
            )
        )
        row = candidates[0]
        room = min(3 - _row_sets(row), max(0, int(session_cap) - session_sets))
        add = min(freed, room)
        if add <= 0:
            break
        _resize_plan_row(row, _row_sets(row) + add, sec_frac)
        freed -= add
        session_sets += add
        for muscle in _primaries(row):
            logged[muscle] = float(logged.get(muscle) or 0) + add
    return kept


def _abs_week_hits(
    sessions: Sequence[Any],
    index: Dict[str, dict],
    day: str,
) -> Tuple[Set[str], Set[str]]:
    """Dates and letters, before ``day``, that already logged an abs lift this week."""
    from .priority_ramp import week_monday

    monday = week_monday(day)
    if monday is None:
        return set(), set()
    start = monday.isoformat()
    today = str(day)[:10]
    by_name = {
        _norm_name(ex.get("name") or ""): ex
        for ex in index.values()
        if ex.get("name")
    }
    dates: Set[str] = set()
    letters: Set[str] = set()
    for session in sessions or []:
        sd = session_date_of(session)[:10]
        if not sd or sd < start or sd >= today:
            continue
        hit = False
        for name in _session_exercise_names(session):
            key = _norm_name(name)
            cid = NAME_ALIASES.get(key) or _slug(name)
            ex = index.get(cid) or by_name.get(key)
            if ex and _is_abs_row(ex):
                hit = True
                break
        if not hit:
            continue
        dates.add(sd)
        letters.add(session_type_of(session))
    return dates, letters


def _abs_dates_this_week(
    sessions: Sequence[Any],
    plans: Sequence[Any],
    index: Dict[str, dict],
    day: str,
) -> Set[str]:
    """Civil dates this America/New_York Mon–Sun week that already have abs.

    ``day`` is the planner's civil date, which is already New York local.
    Logged sessions and stored plans both count. Today is not included.
    """
    from .priority_ramp import week_monday

    dates, _letters = _abs_week_hits(sessions, index, day)
    monday = week_monday(day)
    if monday is None:
        return dates
    start = monday.isoformat()
    today = str(day or "")[:10]
    by_name = {
        _norm_name(ex.get("name") or ""): ex
        for ex in index.values()
        if ex.get("name")
    }
    for plan in plans or []:
        if not isinstance(plan, dict):
            continue
        stamp = str(plan.get("date") or plan.get("local_today") or "")[:10]
        if not stamp or stamp < start or stamp >= today:
            continue
        for ex in plan.get("exercises") or []:
            if not isinstance(ex, dict):
                continue
            eid = str(ex.get("id") or "")
            row = index.get(eid) if eid else None
            if row is None:
                row = by_name.get(_norm_name(str(ex.get("name") or "")))
            if row is not None and _is_abs_row(row):
                dates.add(stamp)
                break
            if _is_abs_row(ex):
                dates.add(stamp)
                break
    return dates


def abs_session_due(
    st: str,
    sessions: Sequence[Any],
    catalog: Optional[dict],
    day: str,
    *,
    today_logged_ids: Optional[Sequence[str]] = None,
    today_logged_names: Optional[Sequence[str]] = None,
    prior_plans: Optional[Sequence[Any]] = None,
) -> bool:
    """About two ab days per calendar week, across push, pull, and legs together."""
    if str(st or "") not in ("push", "pull", "legs"):
        return False
    index = {
        ex["id"]: ex
        for ex in catalog_exercises(catalog or {}, available_only=False)
    }
    logged_ids = {str(eid) for eid in (today_logged_ids or []) if str(eid)}
    logged_names = {_norm_name(name) for name in (today_logged_names or []) if name}
    for eid, ex in index.items():
        if not _is_abs_row(ex):
            continue
        if eid in logged_ids or _norm_name(ex.get("name") or "") in logged_names:
            return False
    dates = _abs_dates_this_week(sessions, list(prior_plans or []), index, day)
    if len(dates) >= 2:
        return False
    return True


def _coverage_plan_row(
    candidate: dict,
    sets: int,
    *,
    sessions: Sequence[Any],
    by_id: Dict[str, dict],
    sec_frac: float,
    note: str,
    recovery_score: Optional[float],
    continuity: dict,
    recovery_rhr_under: bool,
    equipment: Optional[dict],
    deload: bool,
    weighins: Optional[Sequence[Any]],
    day: str,
) -> dict:
    """One plan row at ``sets``. No history keeps weight empty."""
    last = last_performance(sessions, candidate.get("name") or "", by_id)
    ex_rx = dict(candidate)
    ex_rx["default_sets"] = int(sets)
    rx = prescribe(
        ex_rx,
        last,
        recovery_score=recovery_score,
        continuity=continuity,
        default_hard_sets=int(sets),
        rhr_under_recovered=bool(recovery_rhr_under),
        equipment=equipment,
        deload=bool(deload),
        weighins=weighins,
        as_of=day,
    )
    credits = credit_sets_for_exercise(
        candidate.get("primary_muscles") or [],
        candidate.get("secondary_muscles") or [],
        int(sets),
        secondary_fraction=sec_frac,
    )
    prescription = {
        "weight_lbs": rx.get("weight_lbs"),
        "load": rx.get("load"),
        "sets": int(sets),
        "reps": rx.get("reps"),
        "rep_range": rx.get("rep_range"),
        "rep_range_label": rx.get("rep_range_label"),
        "target_reps": rx.get("target_reps"),
        "progression_reason": rx.get("progression_reason"),
    }
    rationale = str(rx.get("rationale") or "")
    if note:
        rationale = f"{rationale} {note}".strip()
    row = {
        "id": candidate.get("id"),
        "name": candidate.get("name"),
        "priority": candidate.get("priority") or 0,
        "primary_muscles": list(candidate.get("primary_muscles") or []),
        "secondary_muscles": list(candidate.get("secondary_muscles") or []),
        "movement": candidate.get("movement"),
        "movement_pattern": candidate.get("movement_pattern") or "",
        "equipment": list(candidate.get("equipment") or []),
        "load": rx.get("load"),
        "rep_range": rx.get("rep_range_label"),
        "target_reps": rx.get("target_reps"),
        "progression_reason": rx.get("progression_reason"),
        "prescription": prescription,
        "set_credits": {k: round(v, 2) for k, v in credits.items()},
        "rationale": rationale,
        "last": rx.get("last"),
    }
    _copy_assisted_keys(rx, row, prescription)
    return row


def _pick_preferred(
    pool_by_id: Dict[str, dict],
    pool: Sequence[dict],
    ids: Sequence[str],
    pred,
    taken: Set[str],
    logged,
) -> Optional[dict]:
    for eid in ids:
        row = pool_by_id.get(eid)
        if row is None or str(row.get("id") or "") in taken or logged(row):
            continue
        return row
    if pred is None:
        return None
    hits = [
        row for row in pool
        if str(row.get("id") or "") not in taken and not logged(row) and pred(row)
    ]
    if not hits:
        return None
    hits.sort(key=lambda row: (-int(row.get("priority") or 0), str(row.get("name") or "")))
    return hits[0]


def _preferred_keep(rows: List[dict], pred, ids: Sequence[str]) -> List[dict]:
    matched = [row for row in rows if pred(row)]
    if len(matched) <= 1:
        return rows
    keep = None
    for eid in ids:
        for row in matched:
            if str(row.get("id") or "") == eid:
                keep = row
                break
        if keep is not None:
            break
    if keep is None:
        keep = matched[0]
    drop = {id(row) for row in matched if row is not keep}
    return [row for row in rows if id(row) not in drop]


def _is_btn_exercise(ex: Any, pool_by_id: Optional[Dict[str, dict]] = None) -> bool:
    """Behind-the-Neck Smith Press, by id or name."""
    if isinstance(ex, dict):
        if str(ex.get("id") or "") == BTN_PRESS_ID:
            return True
        name = str(ex.get("name") or ex.get("exercise") or "")
    else:
        name = str(getattr(ex, "name", "") or "")
    norm = _norm_name(name)
    if "behind" in norm and "neck" in norm:
        return True
    if pool_by_id:
        eid = _history_exercise_id(ex if isinstance(ex, dict) else {"name": name}, pool_by_id)
        return eid == BTN_PRESS_ID
    return False


def btn_logged_within(
    sessions: Sequence[Any],
    day: str,
    pool_by_id: Optional[Dict[str, dict]] = None,
    *,
    days: int = BTN_LOOKBACK_DAYS,
) -> bool:
    """True when Behind-the-Neck Smith Press was logged in the lookback window."""
    try:
        today = datetime.strptime(str(day or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    cutoff = today - timedelta(days=int(days))
    for session in sessions or []:
        stamp = session_date_of(session)[:10]
        if not stamp or stamp >= today.isoformat():
            continue
        try:
            when = datetime.strptime(stamp, "%Y-%m-%d").date()
        except ValueError:
            continue
        if when < cutoff:
            continue
        for ex in _session_exercises(session):
            if _is_btn_exercise(ex, pool_by_id):
                return True
    return False


def _shoulder_press_substitute(
    pool: Sequence[dict],
    taken: Set[str],
) -> Optional[dict]:
    """Another overhead press when Behind-the-Neck is left out."""
    hits = []
    for ex in pool:
        eid = str(ex.get("id") or "")
        if not eid or eid in taken or eid == BTN_PRESS_ID:
            continue
        if pattern_family(ex) != VERTICAL_PRESS_FAMILY:
            continue
        hits.append(ex)
    if not hits:
        return None
    hits.sort(
        key=lambda ex: (
            0 if str(ex.get("id") or "") == "db-shoulder-press" else 1,
            -int(ex.get("priority") or 0),
            str(ex.get("name") or ""),
        )
    )
    return hits[0]


def _week_abs_exercise_ids(
    sessions: Sequence[Any],
    plans: Sequence[Any],
    index: Dict[str, dict],
    day: str,
) -> Set[str]:
    """Abs catalog ids already used this Mon–Sun week, before ``day``."""
    from .priority_ramp import week_monday

    monday = week_monday(day)
    if monday is None:
        return set()
    start = monday.isoformat()
    today = str(day or "")[:10]
    found: Set[str] = set()

    def consider(stamp: str, exercises: Sequence[Any]) -> None:
        if not stamp or stamp < start or stamp >= today:
            return
        for ex in exercises:
            eid = _history_exercise_id(ex, index)
            row = index.get(eid) if eid else None
            if row is not None and _is_abs_row(row):
                found.add(eid)
            elif isinstance(ex, dict) and _is_abs_row(ex) and eid:
                found.add(eid)

    for session in sessions or []:
        consider(session_date_of(session)[:10], _session_exercises(session))
    for plan in plans or []:
        if not isinstance(plan, dict):
            continue
        stamp = str(plan.get("date") or plan.get("local_today") or "")[:10]
        consider(stamp, plan.get("exercises") or [])
    return found


def _choose_abs_exercise(
    options: Sequence[dict],
    week_ids: Set[str],
    seen: Dict[str, str],
    day: str,
) -> Optional[dict]:
    """Ab Crunch Machine is the only programmed abs exercise when it is selectable.

    A prior crunch this week does not rotate to another crunch. Cable Crunch
    is retired and is never a slot. Roman chair is only the fallback when the
    machine is not in the selectable pool. ``week_ids`` stays in the signature
    so callers that tracked the old weekly split keep working.
    """
    _ = (week_ids, seen, day)
    live = [ex for ex in options if not exercise_is_retired(ex)]
    by_id = {str(ex.get("id") or ""): ex for ex in live}
    primary = by_id.get("ab-crunch-machine")
    if primary is not None:
        return primary
    alternates = [ex for ex in live if str(ex.get("id") or "") != "ab-crunch-machine"]
    if alternates:
        return pick_rotated_accessories(alternates, seen, day, 1)[0]
    return None


def _session_floor_exempt(
    *,
    deload: bool,
    recovery_score: Optional[float],
    recovery_rhr_under: bool,
) -> bool:
    if deload or recovery_rhr_under:
        return True
    if recovery_score is None:
        return False
    try:
        return float(recovery_score) < LOW_RECOVERY_BELOW
    except (TypeError, ValueError):
        return False


def _push_variety_picks(
    pool: Sequence[dict],
    seen: Dict[str, str],
    recent_sets: Sequence[Set[str]],
    day: str,
) -> List[dict]:
    """One triceps variant and a light delt slot, least-recent first.

    Only catalog rows already in the available pool are eligible. Nothing
    is invented. A single delt raise is not forced onto every push day.
    """
    def primaries(ex: dict) -> Set[str]:
        return {normalize_muscle(m) for m in (ex.get("primary_muscles") or [])}

    triceps = [
        ex for ex in pool
        if str(ex.get("movement") or "") == "isolation" and "triceps" in primaries(ex)
    ]
    delts = [
        ex for ex in pool
        if str(ex.get("movement") or "") == "isolation"
        and primaries(ex) & {"side_delts", "rear_delts", "delts"}
    ]
    triceps.sort(key=lambda ex: str(ex.get("id") or ""))
    delts.sort(key=lambda ex: str(ex.get("id") or ""))
    chosen: List[dict] = []
    if triceps:
        chosen.extend(pick_rotated_accessories(triceps, seen, day, 1))
    if not delts:
        return chosen
    if len(delts) == 1:
        previous = recent_sets[0] if recent_sets else set()
        if str(delts[0].get("id") or "") not in previous:
            chosen.append(delts[0])
        return chosen
    chosen.extend(pick_rotated_accessories(delts, seen, day, 1))
    return chosen


def rotation_candidates_for(
    st: str,
    pool: Sequence[dict],
    pool_by_id: Optional[Dict[str, dict]] = None,
) -> List[dict]:
    """Accessories that take turns inside one day type.

    Legs uses the coverage movements the owner asked to rotate in.
    Push and pull use the isolations already in that day's pool.
    Abs is not in this list; it has its own twice-a-week rotation.
    """
    index = pool_by_id or {str(ex.get("id")): ex for ex in pool}
    if st == "legs":
        chosen: List[dict] = []
        for group in LEGS_ROTATION_GROUPS:
            for eid in group:
                row = index.get(eid)
                if row is not None:
                    chosen.append(row)
                    break
        return chosen
    if st not in ("push", "pull"):
        return []
    rows = [
        ex for ex in pool
        if str(ex.get("movement") or "") == "isolation"
        and not _is_abs_row(ex)
        and not _blocked_on_push(st, ex)
    ]
    rows.sort(key=lambda ex: str(ex.get("id") or ""))
    return rows


def _abs_rotation_candidates(pool_by_id: Dict[str, dict]) -> List[dict]:
    chosen = [
        pool_by_id[eid]
        for eid in ABS_PREFERENCE
        if eid in pool_by_id and not exercise_is_retired(pool_by_id[eid])
    ]
    if chosen:
        return chosen
    rest = [
        ex for ex in pool_by_id.values()
        if _is_abs_row(ex) and not exercise_is_retired(ex)
    ]
    rest.sort(key=lambda ex: str(ex.get("id") or ""))
    return rest


def _resolve_exercise_id(name: str, pool_by_id: Dict[str, dict]) -> str:
    norm = _norm_name(name)
    if not norm:
        return ""
    for ex in pool_by_id.values():
        if _norm_name(str(ex.get("name") or "")) == norm:
            return str(ex.get("id") or "")
        for alias in ex.get("aliases") or []:
            if _norm_name(str(alias)) == norm:
                return str(ex.get("id") or "")
    return ""


def _history_exercise_id(ex: Any, pool_by_id: Dict[str, dict]) -> str:
    if isinstance(ex, dict):
        eid = str(ex.get("id") or "").strip()
        if eid and eid in pool_by_id:
            return eid
        return _resolve_exercise_id(
            str(ex.get("name") or ex.get("exercise") or ""),
            pool_by_id,
        )
    return _resolve_exercise_id(str(getattr(ex, "name", "") or ""), pool_by_id)


def _session_exercises(session: Any) -> List[Any]:
    if isinstance(session, dict):
        return list(session.get("exercises") or [])
    return list(getattr(session, "exercises", None) or [])


def accessory_last_seen(
    st: str,
    day: str,
    sessions: Sequence[Any],
    plans: Sequence[Any],
    pool_by_id: Dict[str, dict],
) -> Dict[str, str]:
    """Newest YYYY-MM-DD each id was logged or planned, before ``day``.

    A session letter limits the match. An empty letter counts every day,
    which is how abs recency crosses push and legs. Today is excluded so
    regenerating the current plan does not pin the same accessories.
    """
    seen: Dict[str, str] = {}

    def touch(eid: str, stamp: str) -> None:
        if not eid or not stamp or stamp >= str(day or ""):
            return
        prev = seen.get(eid) or ""
        if stamp > prev:
            seen[eid] = stamp

    for session in sessions or []:
        if st and session_type_of(session) != st:
            continue
        stamp = session_date_of(session)
        for ex in _session_exercises(session):
            touch(_history_exercise_id(ex, pool_by_id), stamp)
    for plan in plans or []:
        if not isinstance(plan, dict):
            continue
        letter = str(plan.get("session_type") or "").strip().lower()
        if st and letter and letter != st:
            continue
        stamp = str(plan.get("date") or plan.get("local_today") or "")[:10]
        for ex in plan.get("exercises") or []:
            if isinstance(ex, dict):
                touch(_history_exercise_id(ex, pool_by_id), stamp)
    return seen


def _rotation_slots(count: int) -> int:
    if count <= 0:
        return 0
    return max(1, (count + ROTATION_WINDOW - 1) // ROTATION_WINDOW)


def recent_same_type_ids(
    st: str,
    day: str,
    sessions: Sequence[Any],
    plans: Sequence[Any],
    pool_by_id: Dict[str, dict],
    limit: int,
) -> List[Set[str]]:
    """Newest same-letter sessions before ``day``, each as a set of catalog ids."""
    by_day: Dict[str, Set[str]] = {}

    def add(stamp: str, eid: str) -> None:
        if not eid or not stamp or stamp >= str(day or ""):
            return
        by_day.setdefault(stamp, set()).add(eid)

    for session in sessions or []:
        if session_type_of(session) != st:
            continue
        stamp = session_date_of(session)
        for ex in _session_exercises(session):
            add(stamp, _history_exercise_id(ex, pool_by_id))
    for plan in plans or []:
        if not isinstance(plan, dict):
            continue
        letter = str(plan.get("session_type") or "").strip().lower()
        if letter and letter != st:
            continue
        stamp = str(plan.get("date") or plan.get("local_today") or "")[:10]
        for ex in plan.get("exercises") or []:
            if isinstance(ex, dict):
                add(stamp, _history_exercise_id(ex, pool_by_id))
    stamps = sorted(by_day, reverse=True)[: max(0, int(limit))]
    return [by_day[stamp] for stamp in stamps]


def pick_rotated_accessories(
    candidates: Sequence[dict],
    seen: Dict[str, str],
    day: str,
    slots: int,
) -> List[dict]:
    """Least-recently done first. A date salt breaks ties so a cold start still varies."""
    n = len(candidates)
    if n == 0 or slots < 1:
        return []
    try:
        salt = int(str(day or "").replace("-", "") or "0")
    except ValueError:
        salt = 0
    ordered = sorted(
        enumerate(candidates),
        key=lambda item: (
            seen.get(str(item[1].get("id") or "")) or "",
            (item[0] + salt) % n,
            str(item[1].get("id") or ""),
        ),
    )
    picked: List[dict] = []
    families: List[str] = []
    for _index, ex in ordered:
        if len(picked) >= slots:
            break
        fam = pattern_family(ex)
        if fam and fam in families:
            continue
        if _is_back_extension_row(ex) and any(_is_back_extension_row(other) for other in picked):
            continue
        picked.append(ex)
        if fam:
            families.append(fam)
    return picked


def _plans_for_rotation(
    user_id: Optional[str],
    day: str,
    st: str,
    prior_plans: Optional[Sequence[Any]],
) -> List[dict]:
    found: List[dict] = []
    if user_id:
        try:
            from .workout_plan_store import list_recent_good_workout_plans

            found.extend(
                list_recent_good_workout_plans(user_id, day, letter=st, limit=8) or []
            )
        except Exception:
            pass
    for plan in prior_plans or []:
        if isinstance(plan, dict):
            found.append(plan)
    return found


def shape_session_coverage(
    plan_ex: Sequence[dict],
    *,
    st: str,
    pool: Sequence[dict],
    pool_by_id: Dict[str, dict],
    pin_ids: Sequence[str],
    session_cap: int,
    default_hard: int,
    sessions: Sequence[Any],
    by_id: Dict[str, dict],
    catalog: Optional[dict],
    day: str,
    sec_frac: float,
    already_logged,
    recovery_score: Optional[float],
    continuity: dict,
    recovery_rhr_under: bool,
    equipment: Optional[dict],
    deload: bool,
    weighins: Optional[Sequence[Any]],
    today_logged_ids: Sequence[str],
    today_logged_names: Sequence[str],
    drop_extras: bool = True,
    force_counts: bool = False,
    prior_plans: Optional[Sequence[Any]] = None,
    user_id: Optional[str] = None,
    keep_written: bool = False,
) -> List[dict]:
    """Rotate accessories and keep the session guards. No fixed template.

    Compounds the planner or the model already chose stay. One hinge is
    allowed: Deadlift, RDL, or a back extension, never more than one.
    Hack Squat is ordered before Leg Press when both are present.     Abs is
    2 sets of Ab Crunch Machine on the days ``abs_session_due`` picks.
    Cable Crunch is retired and is never rotated in. The 14-set cap still
    wins: other accessories shrink first.

    ``drop_extras`` and ``force_counts`` used to stamp the legs template.
    They are accepted so older callers keep working, and they no longer
    force a slot list.
    """
    _ = (drop_extras, force_counts)
    retired_index = {
        ex["id"]: ex
        for ex in catalog_exercises(catalog or {}, available_only=False)
    } if isinstance(catalog, dict) else {}

    def _row_retired(row: dict) -> bool:
        if exercise_is_retired(row):
            return True
        eid = str(row.get("id") or "")
        cat = retired_index.get(eid) if eid else None
        if cat is None:
            cid = _canonical_exercise_id(str(row.get("name") or ""), retired_index)
            cat = retired_index.get(cid) if cid else None
        return bool(cat and exercise_is_retired(cat))

    rows: List[dict] = []
    for src in plan_ex or []:
        if _blocked_on_push(st, src) or _row_retired(src):
            continue
        row = dict(src)
        if isinstance(row.get("prescription"), dict):
            row["prescription"] = dict(row["prescription"])
        rows.append(row)
    pins = [str(p) for p in pin_ids if str(p)]
    pin_set = set(pins)
    protect_ids: Set[str] = set()
    main_sets = max(1, min(2, int(default_hard or 2)))

    def logged(row: dict) -> bool:
        return bool(already_logged(row))

    def room() -> int:
        return int(session_cap) - _sum_row_sets(rows)

    def exact(row: dict, sets: int) -> None:
        if row.get("last") and not force_counts:
            return
        current = _row_sets(row)
        if current == sets:
            return
        if current < sets and sets - current <= room():
            _resize_plan_row(row, sets, sec_frac)
        elif current > sets:
            _resize_plan_row(row, sets, sec_frac)

    def at_least(row: dict, sets: int) -> None:
        if force_counts:
            exact(row, sets)
            return
        if row.get("last"):
            return
        current = _row_sets(row)
        if current < sets and sets - current <= room():
            _resize_plan_row(row, sets, sec_frac)

    def trim_accessories_for(need: int) -> None:
        """Free ``need`` sets. Isolations go before compounds. Abs stays."""
        while room() < need:
            victim = None
            best = None
            for row in rows:
                if (
                    str(row.get("id") or "") in pin_set
                    or str(row.get("id") or "") in protect_ids
                    or _is_abs_row(row)
                ):
                    continue
                if _row_sets(row) < 1:
                    continue
                accessory = str(row.get("movement") or "") != "compound"
                rank = (
                    0 if accessory else 1,
                    int(row.get("priority") or 0),
                    -_row_sets(row),
                )
                if best is None or rank < best:
                    best = rank
                    victim = row
            if victim is None:
                break
            # Do not delete the last set of a compound until every
            # accessory set is already gone.
            if str(victim.get("movement") or "") == "compound" and any(
                str(other.get("movement") or "") != "compound"
                and not _is_abs_row(other)
                and str(other.get("id") or "") not in pin_set
                and _row_sets(other) > 0
                for other in rows
            ):
                break
            nxt = _row_sets(victim) - 1
            if nxt <= 0 and str(victim.get("movement") or "") == "compound":
                break
            if nxt <= 0:
                rows.remove(victim)
            else:
                _resize_plan_row(victim, nxt, sec_frac)

    def place_abs() -> None:
        if not abs_due:
            rows[:] = [
                row for row in rows
                if not _is_abs_row(row)
                or (str(row.get("id") or "") in pin_set and not _row_retired(row))
            ]
            return
        choice = abs_choice
        if choice is not None and _row_retired(choice):
            choice = None
        if choice is not None:
            rows[:] = [
                row for row in rows
                if not _is_abs_row(row)
                or str(row.get("id") or "") == str(choice.get("id") or "")
                or (str(row.get("id") or "") in pin_set and not _row_retired(row))
            ]
        existing = next((row for row in rows if _is_abs_row(row)), None)
        have = _row_sets(existing) if existing is not None else 0
        if have > ABS_SETS:
            _resize_plan_row(existing, ABS_SETS, sec_frac)
            have = ABS_SETS
        if have < ABS_SETS:
            trim_accessories_for(ABS_SETS - have)
        if have < ABS_SETS and room() < ABS_SETS - have:
            for row in rows:
                eid = str(row.get("id") or "")
                if eid in protect_ids and _row_sets(row) > 1:
                    _resize_plan_row(row, 1, sec_frac)
                    if room() >= ABS_SETS - have:
                        break
        if existing is not None:
            if _row_sets(existing) < ABS_SETS and room() >= ABS_SETS - _row_sets(existing):
                _resize_plan_row(existing, ABS_SETS, sec_frac)
        elif choice is not None and room() >= 2:
            use = ABS_SETS if room() >= ABS_SETS else 2
            rows.append(_coverage_plan_row(
                choice,
                use,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Abs: 2 hard sets.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            ))
            existing = rows[-1]
            if _row_sets(existing) < ABS_SETS and room() >= ABS_SETS - _row_sets(existing):
                _resize_plan_row(existing, ABS_SETS, sec_frac)
        elif room() >= ABS_SETS:
            add(_is_abs_row, ABS_PREFERENCE, ABS_SETS, "Abs: 2 hard sets.")

    def add(pred, ids, sets: int, note: str) -> None:
        if any(pred(row) for row in rows):
            return
        use = sets if sets <= room() else room()
        if use < 1:
            return
        taken = {str(row.get("id") or "") for row in rows}
        cand = _pick_preferred(pool_by_id, pool, ids, pred, taken, logged)
        if cand is None:
            return
        rows.append(_coverage_plan_row(
            cand,
            use,
            sessions=sessions,
            by_id=by_id,
            sec_frac=sec_frac,
            note=note,
            recovery_score=recovery_score,
            continuity=continuity,
            recovery_rhr_under=recovery_rhr_under,
            equipment=equipment,
            deload=deload,
            weighins=weighins,
            day=day,
        ))

    plans = _plans_for_rotation(user_id, day, st, prior_plans)
    seen = accessory_last_seen(st, day, sessions, plans, pool_by_id)
    candidates = rotation_candidates_for(st, pool, pool_by_id)
    recent_sets = recent_same_type_ids(
        st, day, sessions, plans, pool_by_id, ROTATION_WINDOW - 1
    )
    recent_ids = set().union(*recent_sets) if recent_sets else set()
    due = [ex for ex in candidates if str(ex.get("id") or "") not in recent_ids]
    slots = _rotation_slots(len(candidates))
    if due:
        picks = pick_rotated_accessories(due, seen, day, min(slots, len(due)))
    elif len(candidates) >= ROTATION_WINDOW:
        previous = recent_sets[0] if recent_sets else set()
        fresh = [ex for ex in candidates if str(ex.get("id") or "") not in previous]
        picks = pick_rotated_accessories(fresh or candidates, seen, day, slots)
    else:
        # A one- or two-item pool is not a fixed slot. It waits until it
        # has fallen out of the recent window, then comes back.
        picks = []
    pick_ids = {str(ex.get("id") or "") for ex in picks}
    cand_ids = {str(ex.get("id") or "") for ex in candidates}
    protect_ids.update(eid for eid in pick_ids if eid)

    def _owned(row: dict) -> bool:
        eid = str(row.get("id") or "")
        if eid in pin_set:
            return False
        if eid in cand_ids:
            return True
        pattern = str(row.get("movement_pattern") or "").strip().lower()
        if st == "legs" and pattern in ("hip_adduction", "hip_abduction"):
            return True
        if _is_back_extension_row(row):
            return True
        if st in ("push", "pull") and str(row.get("movement") or "") == "isolation":
            return not _is_abs_row(row)
        return False

    def _choose_hinge(hinges: Sequence[dict]) -> Optional[dict]:
        if not hinges:
            return None
        try:
            salt = int(str(day or "").replace("-", "") or "0")
        except ValueError:
            salt = 0
        n = len(hinges)

        def key(item):
            index, row = item
            eid = str(row.get("id") or "")
            return (seen.get(eid) or "", (index + salt) % n, index)

        return min(enumerate(hinges), key=key)[1]

    # A mains-only day already had its accessories trimmed (weekly budget).
    # Don't put them back. AI rows are kept; rotation only adds around them.
    if (
        not keep_written
        and st in ("push", "pull")
        and not any(
            str(row.get("movement") or "") == "isolation"
            and not _is_abs_row(row)
            and not primary_hinge_key(row)
            for row in rows
        )
    ):
        picks = []
        pick_ids = set()
        protect_ids.clear()
    if st == "push":
        for ex in _push_variety_picks(pool, seen, recent_sets, day):
            eid = str(ex.get("id") or "")
            if eid and eid not in pick_ids:
                picks.append(ex)
                pick_ids.add(eid)
                protect_ids.add(eid)
    back_pick = next((ex for ex in picks if _is_back_extension_row(ex)), None)
    hinges = [row for row in rows if primary_hinge_key(row)]
    pinned_hinge = next(
        (row for row in hinges if str(row.get("id") or "") in pin_set),
        None,
    )
    if pinned_hinge is not None:
        # A pinned hinge is the one slot. Don't swap it out for a rotation pick.
        rows = [
            row for row in rows
            if not primary_hinge_key(row) or row is pinned_hinge
        ]
        picks = [
            ex for ex in picks
            if not primary_hinge_key(ex) or str(ex.get("id") or "") in pin_set
        ]
        pick_ids = {str(ex.get("id") or "") for ex in picks}
        protect_ids.clear()
        protect_ids.update(eid for eid in pick_ids if eid)
    elif back_pick is not None:
        keep = next(
            (row for row in hinges if str(row.get("id") or "") == str(back_pick.get("id"))),
            None,
        )
        rows = [
            row for row in rows
            if not primary_hinge_key(row) or (keep is not None and row is keep)
        ]
    elif hinges:
        others = [row for row in hinges if not _is_back_extension_row(row)]
        keep = _choose_hinge(others or hinges)
        rows = [
            row for row in rows
            if not primary_hinge_key(row) or row is keep
        ]

    if not keep_written and picks:
        rows = [
            row for row in rows
            if not _owned(row) or str(row.get("id") or "") in pick_ids
        ]

    for ex in picks:
        eid = str(ex.get("id") or "")
        if any(str(row.get("id") or "") == eid for row in rows):
            continue
        if logged(ex):
            continue
        fam = pattern_family(ex)
        if fam and any(pattern_family(row) == fam for row in rows):
            continue
        need = max(2, main_sets)
        if room() < 2 and st == "legs":
            # The squat pair already spent the cap. A rotated hip isolation
            # may take sets from another hip isolation, not from the curl,
            # calves, abs, compounds, or a pick already placed this pass.
            while room() < 2:
                victim = next(
                    (
                        row for row in rows
                        if _row_sets(row) > 0
                        and str(row.get("id") or "") not in pin_set
                        and str(row.get("id") or "") not in pick_ids
                        and not _is_abs_row(row)
                        and pattern_family(row) not in (
                            HAMSTRING_CURL_FAMILY,
                            CALF_FAMILY,
                            KNEE_DOMINANT_FAMILY,
                        )
                        and not primary_hinge_key(row)
                        and str(row.get("movement") or "") != "compound"
                    ),
                    None,
                )
                if victim is None:
                    break
                rows.remove(victim)
        elif room() < 2:
            trim_accessories_for(2)
        if room() < 2:
            continue
        use = min(need, room())
        rows.append(_coverage_plan_row(
            ex,
            use,
            sessions=sessions,
            by_id=by_id,
            sec_frac=sec_frac,
            note="Rotated in with the other accessories.",
            recovery_score=recovery_score,
            continuity=continuity,
            recovery_rhr_under=recovery_rhr_under,
            equipment=equipment,
            deload=deload,
            weighins=weighins,
            day=day,
        ))

    if st == "legs":
        # A pick that already fit can leave 2 sets. Use them for the next
        # least-recent legs accessory instead of stopping at the slot count.
        placed = {str(row.get("id") or "") for row in rows}
        rest = [
            ex for ex in candidates
            if str(ex.get("id") or "") not in placed and not logged(ex)
        ]
        while rest and room() >= 2:
            extra = pick_rotated_accessories(rest, seen, day, 1)
            if not extra:
                break
            ex = extra[0]
            eid = str(ex.get("id") or "")
            rest = [item for item in rest if str(item.get("id") or "") != eid]
            if any(str(row.get("id") or "") == eid for row in rows):
                continue
            rows.append(_coverage_plan_row(
                ex,
                2,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Rotated in with the other accessories.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            ))

    abs_due = abs_session_due(
        st,
        sessions,
        catalog,
        day,
        today_logged_ids=today_logged_ids,
        today_logged_names=today_logged_names,
        prior_plans=plans,
    )

    abs_options = _abs_rotation_candidates(pool_by_id)
    abs_choice = None
    if abs_due and abs_options:
        # Ab Crunch Machine is the only abs pick. Cable Crunch is retired
        # and must not replace the plan's crunch.
        abs_seen = accessory_last_seen("", day, sessions, plans, pool_by_id)
        week_abs = _week_abs_exercise_ids(sessions, plans, pool_by_id, day)
        abs_choice = _choose_abs_exercise(abs_options, week_abs, abs_seen, day)
    place_abs()

    def _main_compound_id() -> Optional[str]:
        compounds = [
            row for row in rows
            if str(row.get("movement") or "") == "compound"
            and not _is_back_extension_row(row)
        ]
        if not compounds:
            return None
        compounds.sort(
            key=lambda row: (
                -int(row.get("priority") or 0),
                rows.index(row),
            )
        )
        return str(compounds[0].get("id") or "")

    def _row_set_cap(row: dict, main_id: Optional[str]) -> int:
        if _is_abs_row(row):
            return ABS_SETS
        # Legs: only the squat pattern may reach 4. Every hinge stays at 3.
        if st == "legs" and pattern_family(row) == KNEE_DOMINANT_FAMILY:
            # Hack opens at up to 4. Leg Press, when both are in the pool, stays at 3.
            if str(row.get("id") or "") == "leg-press" and pool_by_id.get("hack-squat") is not None:
                return ACCESSORY_SET_CAP
            return MAIN_COMPOUND_SET_CAP
        if primary_hinge_key(row):
            return ACCESSORY_SET_CAP
        if main_id and str(row.get("id") or "") == main_id:
            return MAIN_COMPOUND_SET_CAP
        return ACCESSORY_SET_CAP

    def _pattern_variants(kind: str) -> List[dict]:
        """Available compounds that can fill one rotating slot."""
        found: List[dict] = []
        for ex in pool:
            eid = str(ex.get("id") or "")
            if not eid:
                continue
            if kind == "hinge":
                if primary_hinge_key(ex):
                    found.append(ex)
                continue
            if pattern_family(ex) != kind:
                continue
            if str(ex.get("movement") or "") != "compound":
                continue
            if eid == BTN_PRESS_ID and not btn_logged_within(sessions, day, pool_by_id):
                continue
            found.append(ex)
        return found

    def _rotate_compound_variants() -> None:
        """Swap a just-used compound for a less-recent same-pattern variant.

        Sets stay. The replacement load comes from that exercise's own history.
        The squat slot is left to ``_rotate_squat_slot``. Pins stay put.
        """
        if st == "push":
            kinds = (HORIZONTAL_PRESS_FAMILY, INCLINE_PRESS_FAMILY, VERTICAL_PRESS_FAMILY)
        elif st == "pull":
            kinds = (HORIZONTAL_ROW_FAMILY, VERTICAL_PULL_FAMILY)
        elif st == "legs":
            kinds = ("hinge",)
        else:
            return
        previous = recent_sets[0] if recent_sets else set()
        if not previous:
            return
        for row in list(rows):
            eid = str(row.get("id") or "")
            if not eid or eid in pin_set or eid not in previous:
                continue
            if st == "legs" and pattern_family(row) == KNEE_DOMINANT_FAMILY:
                continue
            if primary_hinge_key(row):
                kind = "hinge"
            else:
                kind = pattern_family(row) or ""
            if kind not in kinds:
                continue
            current_seen = seen.get(eid) or ""
            less_recent = []
            for ex in _pattern_variants(kind):
                vid = str(ex.get("id") or "")
                if not vid or vid == eid:
                    continue
                if any(str(other.get("id") or "") == vid for other in rows):
                    continue
                if (seen.get(vid) or "") < current_seen:
                    less_recent.append(ex)
            if not less_recent:
                continue
            want = pick_rotated_accessories(less_recent, seen, day, 1)[0]
            kept = max(2, _row_sets(row))
            index = rows.index(row)
            rows.pop(index)
            fresh = _coverage_plan_row(
                want,
                kept,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Compound rotated to a less-recent variant.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            )
            if _row_sets(fresh) != kept:
                _resize_plan_row(fresh, kept, sec_frac)
            rows.insert(index, fresh)

    def _squat_room_protected(row: dict) -> bool:
        """Curl, calves, abs, and compounds stay. Hip isolations can yield sets."""
        if str(row.get("id") or "") in pin_set or _is_abs_row(row):
            return True
        fam = pattern_family(row)
        if fam in (HAMSTRING_CURL_FAMILY, CALF_FAMILY, KNEE_DOMINANT_FAMILY):
            return True
        if primary_hinge_key(row) or str(row.get("movement") or "") == "compound":
            return True
        return False

    def _free_squat_room(need: int) -> None:
        while room() < need:
            victim = next(
                (row for row in rows if not _squat_room_protected(row) and _row_sets(row) > 0),
                None,
            )
            if victim is None:
                return
            rows.remove(victim)

    def _upsert_squat(ex: dict, sets: int) -> None:
        if logged(ex):
            return
        eid = str(ex.get("id") or "")
        target = max(2, min(MAIN_COMPOUND_SET_CAP, int(sets)))
        existing = next((row for row in rows if str(row.get("id") or "") == eid), None)
        if existing is None:
            _free_squat_room(2)
            use = target if room() >= target else room()
            if use < 2:
                return
            rows.append(_coverage_plan_row(
                ex,
                use,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Squat pattern kept on the legs day.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            ))
            existing = rows[-1]
        have = _row_sets(existing)
        if have < target:
            _free_squat_room(target - have)
            gained = room()
            if gained >= target - have:
                _resize_plan_row(existing, target, sec_frac)
            elif have < 3 and target >= 3:
                _free_squat_room(3 - have)
                if room() >= 3 - have:
                    _resize_plan_row(existing, 3, sec_frac)
        elif have > target:
            _resize_plan_row(existing, target, sec_frac)

    def _rotate_squat_slot() -> None:
        """Hack Squat and Leg Press share a legs day when both are available.

        Hack is always listed first. Which one carries the extra set rotates:
        an even count of prior legs days gives Hack 4 and Leg Press 2; an odd
        count gives both 3. The opener is therefore Hack at 3–4 sets. Sets for
        that pair come from hip isolations before a hamstring curl or calves
        is removed. Any other squat pool keeps a single squat pattern.
        """
        if st != "legs":
            return
        hack = pool_by_id.get("hack-squat")
        press = pool_by_id.get("leg-press")
        knees = [row for row in rows if pattern_family(row) == KNEE_DOMINANT_FAMILY]
        if hack is not None and press is not None:
            # Even number of prior legs days: Hack carries the 4-set emphasis.
            hack_sets, press_sets = (4, 2) if len(recent_sets) % 2 == 0 else (3, 3)
            present = {str(row.get("id") or "") for row in knees}
            # The missing squat is placed first so the opener's extra sets
            # cannot consume the only free accessory sets.
            pair = [(hack, hack_sets), (press, press_sets)]
            pair.sort(key=lambda item: 0 if str(item[0].get("id") or "") not in present else 1)
            for ex, _sets in pair:
                if str(ex.get("id") or "") not in present:
                    _upsert_squat(ex, 2)
            _upsert_squat(hack, hack_sets)
            _upsert_squat(press, press_sets)
            return
        if knees:
            opener = knees[0]
            ex = pool_by_id.get(str(opener.get("id") or ""))
            if ex is not None:
                _upsert_squat(ex, 4)
            return
        choice = hack or press
        if choice is None:
            variants = [
                ex for ex in _pattern_variants(KNEE_DOMINANT_FAMILY)
                if not logged(ex)
            ]
            choice = variants[0] if variants else None
        if choice is not None:
            _upsert_squat(choice, 4)

    def _ensure_legs_hinge() -> None:
        """One hinge, after the squats, at 2–3 sets. Never a second hinge."""
        if st != "legs":
            return
        for row in list(rows):
            if primary_hinge_key(row) and logged(row) and str(row.get("id") or "") not in pin_set:
                rows.remove(row)
        hinges = [row for row in rows if primary_hinge_key(row)]
        if len(hinges) > 1:
            keep = hinges[0]
            for row in hinges[1:]:
                if str(row.get("id") or "") in pin_set:
                    keep = row
            for row in list(hinges):
                if row is not keep and str(row.get("id") or "") not in pin_set:
                    rows.remove(row)
            hinges = [row for row in rows if primary_hinge_key(row)]
        if hinges:
            hinge = hinges[0]
            if _row_sets(hinge) > ACCESSORY_SET_CAP:
                _resize_plan_row(hinge, ACCESSORY_SET_CAP, sec_frac)
            elif _row_sets(hinge) < 2 and room() >= 2 - _row_sets(hinge):
                _resize_plan_row(hinge, 2, sec_frac)
            return
        variants = [ex for ex in _pattern_variants("hinge") if not logged(ex)]
        if not variants:
            return
        want = pick_rotated_accessories(variants, seen, day, 1)[0]
        if room() < 2:
            trim_accessories_for(2)
        use = 3 if room() >= 3 else room()
        if use < 2:
            return
        rows.append(_coverage_plan_row(
            want,
            use,
            sessions=sessions,
            by_id=by_id,
            sec_frac=sec_frac,
            note="One hinge after the squats.",
            recovery_score=recovery_score,
            continuity=continuity,
            recovery_rhr_under=recovery_rhr_under,
            equipment=equipment,
            deload=deload,
            weighins=weighins,
            day=day,
        ))

    def _clamp_row_sets() -> None:
        main_id = _main_compound_id()
        for row in rows:
            cap_sets = _row_set_cap(row, main_id)
            if _row_sets(row) > cap_sets:
                _resize_plan_row(row, cap_sets, sec_frac)

    # Per-exercise caps before the session cap, so a 5-set accessory
    # shrinks instead of being deleted to make room.
    _rotate_compound_variants()
    _rotate_squat_slot()
    _ensure_legs_hinge()
    _clamp_row_sets()

    while _sum_row_sets(rows) > int(session_cap):
        before = _sum_row_sets(rows)
        trim_accessories_for(1)
        if _sum_row_sets(rows) < before:
            continue
        shrunk = False
        for row in list(rows):
            eid = str(row.get("id") or "")
            if _is_abs_row(row) or str(row.get("movement") or "") == "compound":
                continue
            if _row_sets(row) > 1:
                _resize_plan_row(row, _row_sets(row) - 1, sec_frac)
                shrunk = True
                break
        if shrunk:
            continue
        victims = [
            row for row in rows
            if not _is_abs_row(row)
            and str(row.get("movement") or "") != "compound"
            and str(row.get("id") or "") not in pin_set
        ]
        others = [row for row in victims if str(row.get("id") or "") not in protect_ids]
        victim = (others or victims)[0] if (others or victims) else None
        if victim is None:
            break
        rows.remove(victim)

    if abs_due:
        abs_row = next((row for row in rows if _is_abs_row(row)), None)
        if abs_row is not None and _row_sets(abs_row) < ABS_SETS:
            need = ABS_SETS - _row_sets(abs_row)
            while room() < need:
                victims = [
                    row for row in rows
                    if row is not abs_row
                    and not _is_abs_row(row)
                    and str(row.get("movement") or "") != "compound"
                    and str(row.get("id") or "") not in pin_set
                    and _row_sets(row) > 0
                ]
                if not victims:
                    break
                victims.sort(key=lambda row: (
                    0 if str(row.get("id") or "") not in protect_ids else 1,
                    -_row_sets(row),
                ))
                victim = victims[0]
                if _row_sets(victim) > 1:
                    _resize_plan_row(victim, _row_sets(victim) - 1, sec_frac)
                else:
                    rows.remove(victim)
            if room() >= need:
                _resize_plan_row(abs_row, ABS_SETS, sec_frac)

    # Behind-the-neck is out of auto-selection unless it was logged recently.
    # A pin is an explicit choice and stays.
    if not btn_logged_within(sessions, day, pool_by_id):
        for row in list(rows):
            if str(row.get("id") or "") != BTN_PRESS_ID:
                continue
            if str(row.get("id") or "") in pin_set:
                continue
            sets_now = _row_sets(row)
            rows.remove(row)
            sub = _shoulder_press_substitute(pool, {str(item.get("id") or "") for item in rows})
            if sub is None or logged(sub):
                continue
            if _family_slot_taken(sub, rows):
                continue
            use = sets_now if sets_now <= room() else room()
            if use < 2:
                continue
            rows.append(_coverage_plan_row(
                sub,
                use,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Overhead press in place of behind-the-neck.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            ))

    _clamp_row_sets()

    # Weekly volume can thin a day. Fill back to the floor from the
    # rotation pool, least-recent first, without breaking the hinge or the cap.
    # Skip the fill when the pool cannot actually reach the floor. A
    # one-lift catalog must not be inflated just because 10 is out of reach.
    if not _session_floor_exempt(
        deload=bool(deload),
        recovery_score=recovery_score,
        recovery_rhr_under=bool(recovery_rhr_under),
    ):
        floor_target = min(SESSION_SET_FLOOR, int(session_cap))
        rotation_ids = {str(ex.get("id") or "") for ex in candidates}

        def _can_add(ex: dict) -> bool:
            eid = str(ex.get("id") or "")
            if not eid or any(str(row.get("id") or "") == eid for row in rows):
                return False
            if eid in pin_set:
                return False
            if logged(ex):
                return False
            if _is_abs_row(ex):
                return False
            if eid == BTN_PRESS_ID and not btn_logged_within(sessions, day, pool_by_id):
                return False
            if _blocked_on_push(st, ex):
                return False
            if _family_slot_taken(ex, rows):
                return False
            return True

        def _floor_reachable() -> bool:
            main_id = _main_compound_id()
            total = sum(_row_set_cap(row, main_id) for row in rows)
            virtual = list(rows)
            for ex in pool:
                eid = str(ex.get("id") or "")
                if not eid or any(str(row.get("id") or "") == eid for row in virtual):
                    continue
                if logged(ex) or _is_abs_row(ex):
                    continue
                if eid == BTN_PRESS_ID and not btn_logged_within(sessions, day, pool_by_id):
                    continue
                if _family_slot_taken(ex, virtual):
                    continue
                total += _row_set_cap(ex, main_id)
                virtual.append(ex)
                if min(total, int(session_cap)) >= floor_target:
                    return True
            return min(total, int(session_cap)) >= floor_target

        if not _floor_reachable():
            floor_target = _sum_row_sets(rows)

        def _filler_key(ex: dict) -> tuple:
            eid = str(ex.get("id") or "")
            try:
                salt = int(str(day or "").replace("-", "") or "0")
            except ValueError:
                salt = 0
            return (
                0 if eid in rotation_ids else 1,
                seen.get(eid) or "",
                (salt + len(eid)) % 7,
                str(ex.get("name") or ""),
            )

        def _drop_under_two() -> None:
            for row in list(rows):
                have = _row_sets(row)
                if have >= 2:
                    continue
                if have > 0 and room() >= 2 - have:
                    _resize_plan_row(row, 2, sec_frac)
                else:
                    rows.remove(row)

        def _fill_to_floor() -> None:
            while _sum_row_sets(rows) < floor_target and room() > 0:
                options = [ex for ex in pool if _can_add(ex)]
                options.sort(key=_filler_key)
                added = False
                for ex in options:
                    cap_sets = _row_set_cap(ex, _main_compound_id())
                    need = min(max(main_sets, 2), room(), cap_sets)
                    if need < 2:
                        break
                    rows.append(_coverage_plan_row(
                        ex,
                        need,
                        sessions=sessions,
                        by_id=by_id,
                        sec_frac=sec_frac,
                        note="Filled to the session set floor.",
                        recovery_score=recovery_score,
                        continuity=continuity,
                        recovery_rhr_under=recovery_rhr_under,
                        equipment=equipment,
                        deload=deload,
                        weighins=weighins,
                        day=day,
                    ))
                    added = True
                    break
                if added:
                    continue
                main_id = _main_compound_id()
                bumped = False
                bumpable = sorted(
                    rows,
                    key=lambda row: (
                        0 if str(row.get("id") or "") in rotation_ids else 1,
                        seen.get(str(row.get("id") or "")) or "",
                        -_row_sets(row),
                    ),
                )
                for row in bumpable:
                    cap_sets = _row_set_cap(row, main_id)
                    if _row_sets(row) >= cap_sets or room() < 1:
                        continue
                    _resize_plan_row(row, _row_sets(row) + 1, sec_frac)
                    bumped = True
                    break
                if not bumped:
                    break

        _fill_to_floor()
        _clamp_row_sets()
        _drop_under_two()
        if _sum_row_sets(rows) < floor_target:
            _fill_to_floor()
            _clamp_row_sets()
            _drop_under_two()

    def _drop_under_two_always() -> None:
        for row in list(rows):
            have = _row_sets(row)
            if have >= 2:
                continue
            if have > 0 and room() >= 2 - have:
                _resize_plan_row(row, 2, sec_frac)
            else:
                rows.remove(row)

    _drop_under_two_always()
    # Floor fills can bump the secondary squat. Put the squat counts
    # and the single hinge back after that pass.
    _rotate_squat_slot()
    _ensure_legs_hinge()
    _clamp_row_sets()

    def _rank(row: dict) -> tuple:
        eid = str(row.get("id") or "")
        if st == "legs" and pattern_family(row) == KNEE_DOMINANT_FAMILY:
            return (0, 0 if eid == "hack-squat" else 1)
        if eid in pin_set:
            return (1, pins.index(eid) if eid in pins else 0)
        if st == "legs" and primary_hinge_key(row):
            return (2, 0)
        if str(row.get("movement") or "") == "compound" or primary_hinge_key(row):
            return (3, 0)
        if _is_abs_row(row):
            return (5, 0)
        return (4, 0)

    def _is_working_compound(row: dict) -> bool:
        if str(row.get("movement") or "") != "compound":
            return False
        if primary_hinge_key(row) or _is_back_extension_row(row):
            return False
        return True

    def _plain_accessory(row: dict) -> bool:
        if str(row.get("id") or "") in pin_set or _is_abs_row(row):
            return False
        if str(row.get("movement") or "") == "compound" or primary_hinge_key(row):
            return False
        return _row_sets(row) > 0

    def _fund_from_accessories(need: int) -> bool:
        """Free ``need`` sets from accessories. Compounds stay at their counts."""
        while room() < need:
            shrinkable = [row for row in rows if _plain_accessory(row) and _row_sets(row) > 2]
            if shrinkable:
                shrinkable.sort(key=lambda row: (-_row_sets(row), int(row.get("priority") or 0)))
                victim = shrinkable[0]
                _resize_plan_row(victim, _row_sets(victim) - 1, sec_frac)
                continue
            droppable = [row for row in rows if _plain_accessory(row)]
            if droppable and len(rows) - 1 >= SESSION_EXERCISE_FLOOR:
                droppable.sort(key=lambda row: (int(row.get("priority") or 0), -_row_sets(row)))
                rows.remove(droppable[0])
                continue
            break
        return room() >= need

    def _ensure_opener_sets() -> None:
        """Push and pull: the first compound is at least 3, and 4 when it is the main."""
        if st not in ("push", "pull"):
            return
        ordered = sorted(rows, key=_rank)
        compounds = [row for row in ordered if _is_working_compound(row)]
        if not compounds:
            return
        first = compounds[0]
        main_id = _main_compound_id()
        is_main = str(first.get("id") or "") == (main_id or "")
        have = _row_sets(first)
        goal = MAIN_COMPOUND_SET_CAP if is_main else 3
        goal = min(goal, _row_set_cap(first, main_id))
        if have >= goal:
            return
        for target in (goal, 3):
            if target <= have:
                return
            if not _fund_from_accessories(target - have):
                continue
            _resize_plan_row(first, target, sec_frac)
            note = str(first.get("rationale") or "")
            if "Opener compound" not in note:
                first["rationale"] = (note + " Opener compound at 3–4 sets.").strip()
            return

    def _can_add_exercise(ex: dict) -> bool:
        eid = str(ex.get("id") or "")
        if not eid or any(str(row.get("id") or "") == eid for row in rows):
            return False
        if eid in pin_set or logged(ex) or _is_abs_row(ex):
            return False
        if eid == BTN_PRESS_ID and not btn_logged_within(sessions, day, pool_by_id):
            return False
        if _blocked_on_push(st, ex):
            return False
        if _family_slot_taken(ex, rows):
            return False
        if primary_hinge_key(ex) and any(primary_hinge_key(row) for row in rows):
            return False
        return True

    def _yield_sets(need: int, protect_ids: Set[str]) -> None:
        """Free sets for another exercise. The opener compound is left alone."""
        while room() < need:
            best = None
            best_key = None
            for row in rows:
                eid = str(row.get("id") or "")
                if eid in protect_ids or eid in pin_set or _is_abs_row(row):
                    continue
                if _row_sets(row) <= 2:
                    continue
                accessory = _plain_accessory(row)
                key = (0 if accessory else 1, -_row_sets(row), int(row.get("priority") or 0))
                if best_key is None or key < best_key:
                    best_key = key
                    best = row
            if best is None:
                return
            _resize_plan_row(best, _row_sets(best) - 1, sec_frac)

    def _ensure_exercise_count() -> None:
        """At least five exercises, filled from the rotation accessories."""
        if st not in ("push", "pull", "legs"):
            return
        ordered = sorted(rows, key=_rank)
        compounds = [row for row in ordered if _is_working_compound(row)]
        protect: Set[str] = set()
        if compounds:
            protect.add(str(compounds[0].get("id") or ""))
        for _ in range(SESSION_EXERCISE_FLOOR):
            if len(rows) >= SESSION_EXERCISE_FLOOR:
                return
            options = [ex for ex in candidates if _can_add_exercise(ex)]
            if not options:
                return
            options.sort(key=lambda ex: (seen.get(str(ex.get("id") or "")) or "", str(ex.get("id") or "")))
            if room() < 2:
                _yield_sets(2, protect)
            if room() < 2:
                return
            rows.append(_coverage_plan_row(
                options[0],
                2,
                sessions=sessions,
                by_id=by_id,
                sec_frac=sec_frac,
                note="Filled out to five exercises.",
                recovery_score=recovery_score,
                continuity=continuity,
                recovery_rhr_under=recovery_rhr_under,
                equipment=equipment,
                deload=deload,
                weighins=weighins,
                day=day,
            ))

    _ensure_opener_sets()
    _ensure_exercise_count()
    _clamp_row_sets()
    _drop_under_two_always()

    rows.sort(key=_rank)
    hack_at = next(
        (i for i, row in enumerate(rows) if str(row.get("id") or "") == "hack-squat"),
        None,
    )
    press_at = next(
        (i for i, row in enumerate(rows) if str(row.get("id") or "") == "leg-press"),
        None,
    )
    if hack_at is not None and press_at is not None and hack_at > press_at:
        moved = rows.pop(hack_at)
        rows.insert(press_at, moved)
    return rows


def _ai_plan_row(raw: dict, catalog: Optional[dict]) -> dict:
    """One AI exercise as a planner row. Catalog ids ride along; other fields stay."""
    row = dict(raw)
    name = str(row.get("name") or row.get("exercise") or "").strip()
    cat = _catalog_row_for_name(name, catalog) if name else {}
    if not cat.get("id"):
        cat = {}
    rx = dict(row.get("prescription") or {})
    try:
        sets = int(rx.get("sets") if rx.get("sets") is not None else row.get("sets") or 0)
    except (TypeError, ValueError):
        sets = 0
    if cat.get("id"):
        row["id"] = str(cat["id"])
    if cat.get("name"):
        row["name"] = str(cat["name"])
    elif name:
        row["name"] = name
    if cat.get("primary_muscles"):
        row["primary_muscles"] = list(cat["primary_muscles"])
    if cat.get("secondary_muscles"):
        row["secondary_muscles"] = list(cat["secondary_muscles"])
    if cat.get("movement"):
        row["movement"] = str(cat["movement"])
    if cat.get("movement_pattern"):
        row["movement_pattern"] = str(cat["movement_pattern"])
    if cat.get("priority") is not None:
        row["priority"] = int(cat["priority"])
    rx["sets"] = max(0, sets)
    row["prescription"] = rx
    row["last"] = None
    return row


def postshape_ai_workout(
    workout: dict,
    catalog: Optional[dict],
    sessions: Sequence[Any],
    *,
    goals: Optional[dict] = None,
    equipment: Optional[dict] = None,
    as_of: Optional[str] = None,
    recovery: Optional[dict] = None,
    user_id: Optional[str] = None,
    prior_plans: Optional[Sequence[Any]] = None,
) -> dict:
    """Rotate accessories on a freshly generated SuperGrok plan.

    Stored rows are not rewritten. Call this before the plan is saved.
    Loads the model already chose are left in place; new rows have no load.
    The same rotation and guards the rule planner uses apply here.
    """
    if not isinstance(workout, dict):
        return workout
    if str(workout.get("source") or "grok") not in ("grok", ""):
        return workout
    if workout.get("is_rest_day"):
        return workout
    st = str(workout.get("session_type") or "").strip().lower()
    if st not in ("push", "pull", "legs"):
        return workout
    goals = goals if isinstance(goals, dict) else {}
    catalog = catalog if isinstance(catalog, dict) else {"exercises": []}
    recovery = recovery if isinstance(recovery, dict) else {}
    available = [
        ex for ex in catalog_exercises(catalog, available_only=True)
        if st in (ex.get("session_types") or [])
    ]
    if isinstance(equipment, dict):
        available = [ex for ex in available if movement_feasible(ex, equipment)]
    pool_by_id = {str(ex.get("id")): ex for ex in available}
    day = str(as_of or workout.get("date") or "")[:10]
    if len(day) != 10:
        from .timeutil import local_today_iso

        day = local_today_iso()
    try:
        hard = int(goals.get("default_hard_sets") or 2)
    except (TypeError, ValueError):
        hard = 2
    hard = max(1, min(4, hard))
    try:
        cap = int(goals.get("session_working_set_cap") or 14)
    except (TypeError, ValueError):
        cap = 14
    cap = max(4, cap)
    try:
        sec = float(goals.get("secondary_set_fraction") or 0.5)
    except (TypeError, ValueError):
        sec = 0.5
    rows = [
        _ai_plan_row(raw, catalog)
        for raw in (workout.get("exercises") or [])
        if isinstance(raw, dict)
    ]
    shaped = shape_session_coverage(
        rows,
        st=st,
        pool=available,
        pool_by_id=pool_by_id,
        pin_ids=pinned_lift_ids(goals, st),
        session_cap=cap,
        default_hard=hard,
        sessions=list(sessions or []),
        by_id=pool_by_id,
        catalog=catalog,
        day=day,
        sec_frac=sec,
        already_logged=lambda _row: False,
        recovery_score=_optional_float(recovery.get("score")),
        continuity=training_continuity(days_since_last_session(sessions or [], as_of=day)),
        recovery_rhr_under=False,
        equipment=equipment if isinstance(equipment, dict) else None,
        deload=bool(goals.get("deload") or goals.get("deload_week") or recovery.get("deload")),
        weighins=None,
        today_logged_ids=[],
        today_logged_names=[],
        drop_extras=False,
        force_counts=False,
        prior_plans=prior_plans,
        user_id=user_id,
        keep_written=True,
    )
    out = dict(workout)
    out["exercises"] = shaped
    out["source"] = "grok"
    return out


def _credit_rows(rows: Sequence[dict]) -> Tuple[Dict[str, float], int]:
    planned: Dict[str, float] = {}
    total = 0
    for row in rows:
        total += _row_sets(row)
        for muscle, credit in (row.get("set_credits") or {}).items():
            planned[muscle] = planned.get(muscle, 0.0) + float(credit)
    return planned, total


def generate_workout_plan(catalog: dict, goals: dict, sessions: Sequence[Session], **kwargs: Any) -> dict:
    """Guarded planner: catalog guard in, every row resolved and weighted out.

    See ``catalog_guard``. The guard never writes; rows for lifts already
    logged on ``as_of`` are returned untouched.
    """
    from .catalog_guard import apply_catalog_guard, guard_plan

    guarded = apply_catalog_guard(catalog)
    plan = _generate_workout_plan_unguarded(guarded, goals, sessions, **kwargs)
    as_of = kwargs.get("as_of")
    if as_of is None:
        from .timeutil import local_today_iso

        as_of = local_today_iso()
    try:
        return guard_plan(
            plan,
            guarded,
            sessions,
            equipment=kwargs.get("equipment"),
            as_of=as_of,
        )
    except Exception:  # noqa: BLE001 - the guard must never break the plan
        import logging

        logging.getLogger("fitdash.catalog_guard").exception("guard_plan failed")
        return plan


def _generate_workout_plan_unguarded(
    catalog: dict,
    goals: dict,
    sessions: Sequence[Session],
    *,
    recovery_label: Optional[str] = None,
    recovery_score: Optional[float] = None,
    recovery_sparse: bool = False,
    recovery_rhr_under: bool = False,
    deload: bool = False,
    session_type: Optional[str] = None,
    as_of: Optional[str] = None,
    equipment: Optional[dict] = None,
    train_parent_completed: bool = False,
    last_wake_at: Optional[str] = None,
    now: Optional[datetime] = None,
    weighins: Optional[Sequence[Any]] = None,
    training_objective: Optional[dict] = None,
    lifts_status: Optional[str] = None,
    prior_lifts_status: Optional[str] = None,
    restore_flag: Optional[bool] = None,
    prior_restore_flag: Optional[bool] = None,
    phase: Optional[str] = None,
    user_id: Optional[str] = None,
    prior_plans: Optional[Sequence[Any]] = None,
    morning_projection: bool = False,
) -> dict:
    """
    Build today's workout from catalog + history + recovery.

    Similar role to generate_meal_plan for nutrition.

    When ``recovery_sparse`` is True (e.g. no real sleep logs from Health yet),
    a low recovery score does not force a rest day — zero-filled sleep debt
    would otherwise score ~30 Caution and blank the plan on cold cache.

    If a PPL session already closed in the current wake window (or on
    civil ``as_of`` when last_wake is unknown), ``session_type`` stays
    that letter and the exercise list is the next rotation letter (#951).
    A partial log (no close stamp) still pins the same letter. Pass an
    explicit ``session_type`` to force that letter.

    Day-complete (``already_trained_today``) is ``train_parent_completed``
    on the civil fallback. When last_wake is current it also requires a
    PPL session in that wake — parent complete alone must not pin the
    next letter. A partial session row is a pin, not a finished day.

    When ``training_objective`` is a frozen plan, the exercise list is
    that plan minus real logged sets and tonnage (#1109). The session
    closes only when that remainder is empty. An empty frozen plan stays
    open and does not invent lifts.
    """
    goals = normalize_goals(goals)
    if as_of is None:
        from .timeutil import local_today_iso

        day = local_today_iso()
    else:
        day = as_of
    # Ignore canary / probe lifts when choosing rotation and loads
    from .test_noise import filter_sessions

    sessions = filter_sessions(list(sessions))
    equipment_on = isinstance(equipment, dict)
    available = available_exercises(catalog)
    if equipment_on:
        available = [ex for ex in available if movement_feasible(ex, equipment)]
    by_id = {ex["id"]: ex for ex in available}

    rest_threshold = int(goals.get("rest_if_recovery_below") or 40)
    sec_frac = float(goals.get("secondary_set_fraction") or 0.5)
    days = days_since_last_session(sessions, as_of=day)
    continuity = training_continuity(days)
    tally = weekly_set_tally(
        sessions,
        catalog,
        as_of=day,
        window_days=7,
        secondary_fraction=sec_frac,
    )
    # Autonomous coach: pick focus from logs before volume bands / selection.
    # During re-entry/restart, lagging-everything is noise — prefer balanced bands
    # so we don't invent a "priority blast" after a long layoff.
    focus_goals = goals
    if continuity.get("phase") in ("reentry", "restart", "return"):
        focus_goals = {
            **goals,
            "auto_focus_muscles": False,
            "focus_muscles": list(goals.get("focus_muscles") or []),
        }
        # Drop empty manual focus so bands stay balanced during ramp
        if not focus_goals.get("focus_muscles"):
            focus_goals = {**focus_goals, "focus_muscles": []}
    focus_res = resolve_focus_for_plan(focus_goals, tally, max_focus=2)
    if continuity.get("phase") in ("reentry", "restart") and focus_res.get("source") == "auto":
        # Suppress auto lagging picks in deep return phases
        focus_res = {
            **focus_res,
            "muscles": list(goals.get("focus_muscles") or []),
            "source": "continuity" if not goals.get("focus_muscles") else focus_res.get("source"),
            "reason": (
                f"{continuity.get('label')}: volume ramp — no auto-priority "
                "until continuity is normal (don’t fill multi-week debt)."
            ),
            "auto": False,
        }
    goals = {**goals, "focus_muscles": list(focus_res.get("muscles") or [])}
    goals["_focus_resolution"] = {
        "source": focus_res.get("source"),
        "auto": focus_res.get("auto"),
        "reason": focus_res.get("reason"),
    }

    from .priority_ramp import (
        bump_equal_sets,
        ensure_workout_message,
        collect_ramp_signals,
        prior_week_credits,
        ramp_is_live,
        ramp_public,
        resolve_priority_ramp,
        this_week_credits,
    )

    prior_credits: Dict[str, float] = {}
    if ramp_is_live(goals, day):
        prior_credits = prior_week_credits(sessions, catalog, day, sec_frac)
    signals = collect_ramp_signals(
        goals,
        sessions,
        as_of=day,
        recovery_label=recovery_label,
        deload=bool(deload),
        lifts_status=lifts_status,
        prior_lifts_status=prior_lifts_status,
        restore_flag=restore_flag,
        prior_restore_flag=prior_restore_flag,
    )
    ramp = resolve_priority_ramp(
        goals,
        as_of=day,
        prior_credits=prior_credits,
        lifts_status=signals["lifts_status"],
        prior_lifts_status=signals["prior_lifts_status"],
        restore_flag=signals["restore_flag"],
        prior_restore_flag=signals["prior_restore_flag"],
        phase=phase,
        session_cap=goals.get("session_working_set_cap"),
    )
    long_bands = (
        ramp["targets"] if ramp.get("live") else _focus_muscle_targets(goals)
    )
    if ramp.get("live"):
        # Equal ramp: an auto-focus list must not maintenance-drop anyone.
        goals = {**goals, "focus_muscles": []}
        focus_res = {
            **focus_res,
            "muscles": [],
            "source": "equal_volume",
            "reason": "Equal volume ramp. No focus list.",
        }

    def _stamp_ramp(report: dict) -> dict:
        if ramp.get("live") and isinstance(report, dict):
            report["priority_ramp"] = ramp_public(ramp)
        return report

    explicit = str(session_type or "").strip().lower()
    from .training_day import (
        closed_ppl_for_planning,
        day_complete_for_planning,
        frozen_plan_remainder,
        planning_window_sessions,
        ppl_logged_for_planning,
        remainder_is_history,
        remainder_public,
    )

    from .session_work import session_plan_objective

    snap = session_plan_objective(sessions, day=day)
    if snap:
        # The plan frozen when this session started wins over a different
        # saved workout_plan row or an empty quest cache.
        training_objective = snap

    logged_today = ppl_logged_for_planning(
        sessions,
        as_of=day,
        last_wake_at=last_wake_at,
        now=now,
    )
    window_sessions = planning_window_sessions(
        sessions,
        as_of=day,
        last_wake_at=last_wake_at,
        now=now,
    )
    # A frozen target from another PPL letter must not become today's
    # plan (#1304): the quest builder would then see it as today's lifts.
    obj_letter = (
        str(training_objective.get("session_type") or "").lower()
        if isinstance(training_objective, dict)
        else ""
    )
    if obj_letter in ("push", "pull", "legs"):
        want = explicit if explicit in ("push", "pull", "legs") else (
            logged_today
            if logged_today in ("push", "pull", "legs")
            else next_session_type(sessions, goals)
        )
        if want in ("push", "pull", "legs") and want != obj_letter:
            training_objective = None
    remainder = frozen_plan_remainder(training_objective, window_sessions)
    if remainder_is_history(window_sessions, day, remainder):
        # Last night's closed session; its leftovers are history (#1304).
        remainder = None
        training_objective = None
    closed_letter = closed_ppl_for_planning(
        sessions,
        as_of=day,
        last_wake_at=last_wake_at,
        now=now,
        training_objective=training_objective,
    )
    force_letter = explicit in ("push", "pull", "legs")
    day_complete = day_complete_for_planning(
        train_parent_completed,
        ppl_logged_today=logged_today,
        last_wake_at=last_wake_at,
        as_of=day,
        now=now,
        remainder_open=bool(remainder is not None and not remainder["done"]),
    )
    if (
        remainder is not None
        and remainder["empty_plan"]
        and not force_letter
    ):
        pin = logged_today if logged_today in ("push", "pull", "legs") else None
        if pin is None:
            pin = next_session_type(sessions, goals)
        public = remainder_public(remainder)
        return {
            "date": day,
            "session_type": pin,
            "is_rest_day": False,
            "already_trained_today": False,
            "session_closed_today": False,
            "ppl_logged_today": logged_today,
            "next_session_type": pin,
            "exercises": [],
            "remainder": public,
            "training_objective": training_objective,
            "message": "Frozen plan has no lifts. Nothing to prescribe.",
            "goals": goals,
            "context": {
                "recovery_label": recovery_label,
                "recovery_score": recovery_score,
                "last_session_type": last_session_type(sessions),
                "next_session_type": pin,
                "already_trained_today": False,
                "session_closed_today": False,
                "ppl_logged_today": logged_today,
                "days_since_last": days,
                "training_continuity": continuity,
                "remainder": public,
                "training_objective": training_objective,
            },
        }
    # A persisted close rolls the plan onto the next letter (#951).
    # Parent-complete without a close stamp still returns the empty
    # "already trained" shell. An explicit session_type still generates
    # that letter.
    plan_next = bool(closed_letter) and not force_letter
    # Parent complete pins only when this wake actually trained (or civil fallback).
    if day_complete and not force_letter and not plan_next:
        pin = logged_today or next_session_type(sessions, goals)
        nxt = next_letter_after(pin, goals) if pin in ("push", "pull", "legs") else pin
        balance = _stamp_ramp(volume_balance_report(tally, goals, bands=long_bands))
        balance["suggested_focus"] = focus_res.get("suggested") or suggest_focus_muscles(
            tally, goals
        )
        balance["focus"] = {
            "muscles": goals.get("focus_muscles") or [],
            "source": focus_res.get("source"),
            "reason": focus_res.get("reason"),
        }
        st_done = pin if pin in ("push", "pull", "legs") else logged_today or "session"
        trained_message = ensure_workout_message(
            (
                f"Already trained today ({str(st_done).upper()}). "
                f"Next session: {str(nxt).upper()} tomorrow."
            ),
            ramp,
        )
        return _stamp_plan_remainder({
            "date": day,
            "session_type": st_done,
            "is_rest_day": False,
            "already_trained_today": True,
            "ppl_logged_today": logged_today,
            "exercises": [],
            "next_session_type": nxt,
            "message": trained_message,
            "goals": goals,
            "volume": balance,
            "context": {
                "recovery_label": recovery_label,
                "recovery_score": recovery_score,
                "last_session_type": last_session_type(sessions),
                "next_session_type": nxt,
                "days_since_last": days,
                "training_continuity": continuity,
                "volume_framework": VOLUME_FRAMEWORK,
                "weekly_sets": tally,
                "focus": balance["focus"],
                "already_trained_today": True,
                "ppl_logged_today": logged_today,
            },
        }, remainder, training_objective)

    pin_open_session = bool(logged_today) and not force_letter and not plan_next
    if (
        not pin_open_session
        and not plan_next
        and recovery_score is not None
        and recovery_score < rest_threshold
        and not recovery_sparse
    ):
        balance = _stamp_ramp(volume_balance_report(tally, goals, bands=long_bands))
        balance["suggested_focus"] = focus_res.get("suggested") or suggest_focus_muscles(
            tally, goals
        )
        balance["focus"] = {
            "muscles": goals.get("focus_muscles") or [],
            "source": focus_res.get("source"),
            "reason": focus_res.get("reason"),
        }
        rest_message = ensure_workout_message(
            (
                f"Recovery score {recovery_score:.0f} is below threshold "
                f"({rest_threshold}). Suggested rest or light walk/mobility only."
            ),
            ramp,
        )
        return _stamp_plan_remainder({
            "date": day,
            "session_type": "rest",
            "is_rest_day": True,
            "exercises": [],
            "message": rest_message,
            "goals": goals,
            "volume": balance,
            "context": {
                "recovery_label": recovery_label,
                "recovery_score": recovery_score,
                "last_session_type": last_session_type(sessions),
                "days_since_last": days,
                "training_continuity": continuity,
                "volume_framework": VOLUME_FRAMEWORK,
                "weekly_sets": tally,
                "focus": balance["focus"],
            },
        }, remainder, training_objective)

    if plan_next:
        st = next_letter_after(closed_letter, goals)
    else:
        st = (
            session_type
            or (logged_today if pin_open_session else None)
            or next_session_type(sessions, goals)
        ).lower()
    pool = [
        ex
        for ex in available
        if st in ex["session_types"] and not _hand_only_pattern(ex)
    ]
    # Do not steal lifts from another PPL slot or invent unequipped gear.
    if not pool and not equipment_on:
        pool = [ex for ex in available if not _hand_only_pattern(ex)]

    bands = scale_muscle_targets_for_continuity(long_bands, continuity)
    focus = {normalize_muscle(m) for m in (goals.get("focus_muscles") or [])}
    done: Dict[str, float] = dict(tally.get("by_muscle") or {})
    last_family_ids = last_pattern_family_ids(sessions, by_id)
    logged_ids = _logged_catalog_ids(sessions, by_id)
    if plan_next:
        # Next letter is a full session. Do not shrink it by today's close.
        today_sessions = []
    elif last_wake_at:
        from .training_day import session_in_wake as _in_wake
        from .training_day import wake_covers_as_of as _wake_ok

        if _wake_ok(last_wake_at, day, now=now):
            today_sessions = [
                s
                for s in sessions
                if _in_wake(s, last_wake_at=last_wake_at, now=now)
            ]
        else:
            today_sessions = [s for s in sessions if session_date_of(s) == day]
    else:
        today_sessions = [s for s in sessions if session_date_of(s) == day]
    today_logged_ids = _logged_catalog_ids(today_sessions, by_id)
    today_logged_names = {
        _norm_name(n)
        for s in today_sessions
        for n in _session_exercise_names(s)
        if _norm_name(n)
    }

    def _repeat_penalty(e: dict) -> int:
        # Rotate implements inside a family (DB flat ↔ Smith), don't restack last.
        fam = pattern_family(e)
        if not fam:
            return 0
        last_id = last_family_ids.get(fam)
        if not last_id or e.get("id") != last_id:
            return 0
        # New calf row stays off Today until Chris has actually logged it.
        # Cap still prevents stacking both in one session.
        if fam == CALF_FAMILY and "db-calf-raises" not in logged_ids:
            return 0
        return 1

    # #1193: accessory tiebreak only. Main-lift order and progression stay put.
    muscle_report = None
    try:
        from .muscle_sets import (
            accessory_sets_allowed,
            accessory_tiebreak,
            build_muscle_set_report,
            is_plan_accessory,
        )

        history = []
        for session in sessions:
            if hasattr(session, "to_dict"):
                history.append(session.to_dict())
            elif isinstance(session, dict):
                history.append(session)
        report_goals = dict(goals)
        if deload:
            report_goals["deload"] = True
        muscle_report = build_muscle_set_report(
            {
                "sessions": history,
                "workout_store": {"goals": report_goals, "catalog": catalog},
            },
            as_of=day,
        )
    except Exception:  # noqa: BLE001
        muscle_report = None
        accessory_sets_allowed = None  # type: ignore
        accessory_tiebreak = None  # type: ignore
        is_plan_accessory = None  # type: ignore

    def _accessory_tiebreak(ex: dict) -> float:
        if muscle_report is None or accessory_tiebreak is None:
            return 0.0
        return float(accessory_tiebreak(ex, muscle_report, goals))

    def _late_hip_or_abs(candidate: dict) -> int:
        """Hip and abs isolations fill only after the other session muscles.

        A second abduction must not take the calf or hamstring slot.
        """
        pattern = str(candidate.get("movement_pattern") or "").strip().lower()
        if pattern in ("hip_adduction", "hip_abduction"):
            return 1
        if str(candidate.get("movement") or "") == "isolation":
            prim = [normalize_muscle(m) for m in (candidate.get("primary_muscles") or [])]
            if prim and all(m == "abs" for m in prim):
                return 1
        return 0

    # Rank pool by volume need (under-target muscles) + compound efficiency.
    # Hip and abs isolations sort after the other lifts so they cannot
    # take a hamstring or calf slot. The last-but-one key breaks accessory ties.
    pool_scored = sorted(
        pool,
        key=lambda e: (
            _repeat_penalty(e),
            _late_hip_or_abs(e),
            -_score_exercise_for_volume(e, done, bands, focus=focus),
            0 if e.get("movement") == "compound" else 1,
            -int(e.get("priority") or 0),
            -_accessory_tiebreak(e),
            e.get("name") or "",
        ),
    )

    n = max(3, min(8, int(goals.get("exercises_per_session") or 5)))
    # Legs is six lifts. Push and pull stay on exercises_per_session.
    if st == "legs":
        n = min(8, max(n, 6))
    # Fewer movements during deep re-entry — finish the session, don’t pile debt
    if continuity.get("phase") in ("reentry", "restart"):
        n = max(3, min(n, 4))
    elif continuity.get("phase") == "return":
        n = max(3, min(n, 5))
    n_logged_today = max(len(today_logged_ids), len(today_logged_names))
    if n_logged_today:
        n = max(0, n - n_logged_today)
    base_cap = max(6, int(goals.get("session_working_set_cap") or 14))
    session_cap = max(4, int(round(base_cap * float(continuity.get("session_cap_scale") or 1.0))))
    default_hard = max(1, min(4, int(goals.get("default_hard_sets") or 2)))
    if continuity.get("phase") in ("reentry", "restart"):
        default_hard = min(default_hard, 2)
    elif continuity.get("phase") == "return":
        default_hard = min(default_hard, 2)

    use_remainder = (
        remainder is not None
        and not remainder.get("empty_plan")
        and not remainder.get("done")
        and not force_letter
        and not plan_next
    )

    def _already_logged_today(e: dict) -> bool:
        eid = str(e.get("id") or "")
        if eid and eid in today_logged_ids:
            return True
        return _norm_name(str(e.get("name") or "")) in today_logged_names

    chosen: List[dict] = []
    # Pinned lifts open the session, in order (#1316). They take their
    # pattern-family slot, so e.g. Pulldowns cannot also stack.
    pool_by_id = {str(e.get("id")): e for e in pool}
    pin_ids = [
        p for p in pinned_lift_ids(goals, st)
        if p in pool_by_id and not _already_logged_today(pool_by_id[p])
    ]
    for p in pin_ids:
        chosen.append(pool_by_id[p])

    # A recent behind-the-neck log is what makes that press eligible.
    # Otherwise the fill skips it and another overhead press takes the slot.
    if (
        st == "push"
        and BTN_PRESS_ID in pool_by_id
        and BTN_PRESS_ID not in {str(c.get("id") or "") for c in chosen}
        and btn_logged_within(sessions, day, pool_by_id)
        and not _already_logged_today(pool_by_id[BTN_PRESS_ID])
        and not _family_slot_taken(pool_by_id[BTN_PRESS_ID], chosen)
    ):
        chosen.append(pool_by_id[BTN_PRESS_ID])

    # Seed with top compound if compounds preferred
    if n and goals.get("prefer_compounds_first", True):
        for e in pool_scored:
            if _already_logged_today(e):
                continue
            if e.get("movement") == "compound" and not _family_slot_taken(e, chosen):
                chosen.append(e)
                break
    biceps_min = float((bands.get("biceps") or {}).get("min") or 4)
    biceps_under = float(done.get("biceps") or 0) < biceps_min
    for e in pool_scored:
        if len(chosen) >= n:
            break
        if _already_logged_today(e):
            continue
        if e["id"] in {c["id"] for c in chosen}:
            continue
        if _family_slot_taken(e, chosen, allow_second_curl=biceps_under):
            continue
        prim_now = [normalize_muscle(m) for m in (e.get("primary_muscles") or [])]
        if (
            pattern_family(e) != SHRUG_FAMILY
            and prim_now
            and all(m == "traps" for m in prim_now)
            and any(pattern_family(c) == SHRUG_FAMILY for c in chosen)
        ):
            continue
        # Behind-the-neck stays out unless it was logged in the last 60 days.
        if (
            str(e.get("id") or "") == BTN_PRESS_ID
            and str(e.get("id") or "") not in set(pin_ids)
            and not btn_logged_within(sessions, day, pool_by_id)
        ):
            continue
        pattern = str(e.get("movement_pattern") or "").strip().lower()
        # Hips and back extensions rotate in later. The fill does not pin them.
        if pattern in ("hip_adduction", "hip_abduction"):
            continue
        if _is_back_extension_row(e):
            continue
        if _blocked_on_push(st, e):
            continue
        if str(e.get("movement") or "") == "isolation":
            abs_prim = [normalize_muscle(m) for m in (e.get("primary_muscles") or [])]
            if abs_prim and all(m == "abs" for m in abs_prim):
                continue
        # Skip isolations whose primaries are already over weekly max
        prim = [normalize_muscle(m) for m in (e.get("primary_muscles") or [])]
        if e.get("movement") != "compound" and prim:
            if all(float(done.get(m) or 0) >= float((bands.get(m) or {}).get("max") or 8) for m in prim):
                continue
        chosen.append(e)

    plan_ex: List[dict] = []
    planned_credits: Dict[str, float] = {}
    session_sets = 0
    cap_left = None
    if muscle_report and isinstance(muscle_report.get("budget"), dict):
        cap_value = muscle_report["budget"].get("cap")
        logged_proper = int(muscle_report["budget"].get("week_proper_sets") or 0)
        if isinstance(cap_value, int):
            cap_left = cap_value - logged_proper

    if use_remainder:
        chosen = []

    def _is_main(e: dict) -> bool:
        if str(e.get("id")) in pin_ids:
            return True
        # RDL has no pattern family, so the accessory check would trim it.
        # The preferred hinge stays a main lift.
        if primary_hinge_key(e):
            return True
        if is_plan_accessory is not None:
            return not is_plan_accessory(e, goals)
        return e.get("movement") == "compound"

    # Budget order (#1316): pins, then main lifts, then accessories, so the
    # weekly and session caps trim accessories first.
    chosen = (
        [e for e in chosen if str(e.get("id")) in pin_ids]
        + [e for e in chosen if str(e.get("id")) not in pin_ids and _is_main(e)]
        + [e for e in chosen if not _is_main(e)]
    )

    for ex in chosen:
        if session_sets >= session_cap and not _is_main(ex):
            break
        last = last_performance(sessions, ex["name"], by_id)
        if not last:
            for alias, aid in NAME_ALIASES.items():
                if aid == ex["id"]:
                    last = last_performance(sessions, alias, by_id)
                    if last:
                        break
        # Volume from goals.default_hard_sets — never catalog default_sets=3
        ex_rx = dict(ex)
        ex_rx["default_sets"] = default_hard
        equip_for_rx = equipment if equipment_on else None
        load_cap = resolve_load_cap(ex, equip_for_rx)
        rx = prescribe(
            ex_rx,
            last,
            recovery_score=recovery_score,
            continuity=continuity,
            default_hard_sets=default_hard,
            rhr_under_recovered=bool(recovery_rhr_under),
            equipment=equip_for_rx,
            load_cap=load_cap,
            deload=bool(deload),
            weighins=weighins,
            as_of=as_of,
        )
        capped_w, _inv_cap, was_capped = cap_weight_to_inventory(
            rx.get("weight_lbs"), ex, equip_for_rx
        )
        if was_capped:
            rx["weight_lbs"] = capped_w
            rx["load"] = capped_w
            if rx.get("progression_reason") in ("add_load", "add_assistance"):
                _lo, _hi = rx.get("rep_range") or progression_band(ex)
                judged = int((rx.get("last") or {}).get("reps") or _hi)
                rx["target_reps"] = _target_held_at_cap(judged, int(_hi))
                rx["reps"] = rx["target_reps"]
                rx["progression_reason"] = "hold_plus1"
            noun = "Assistance" if catalog_is_assisted(ex) else "Load"
            rx["rationale"] = (
                f"{rx['rationale']} {noun} capped at {capped_w:g} lb "
                f"(owned max)."
            )
            _attach_assisted_plan(rx, ex, as_of=as_of, weighins=weighins)
        elif capped_w is not None:
            changed = capped_w != rx.get("weight_lbs")
            rx["weight_lbs"] = capped_w
            rx["load"] = capped_w
            if changed and catalog_is_assisted(ex):
                _attach_assisted_plan(rx, ex, as_of=as_of, weighins=weighins)
        hard = int(rx["sets"] or default_hard)
        if pattern_family(ex) == SHRUG_FAMILY:
            # One shrug at 2 sets covers the 4/week traps target across two pull days.
            hard = min(hard, 2)
        if pattern_family(ex) == CURL_FAMILY:
            prior_curls = sum(1 for row in plan_ex if pattern_family(row) == CURL_FAMILY)
            if prior_curls >= 1 and (
                not biceps_under or session_sets + hard > session_cap
            ):
                continue
        hard = _cap_sets_for_muscles(
            hard,
            ex.get("primary_muscles") or [],
            ex.get("secondary_muscles") or [],
            {**done, **{k: done.get(k, 0) + planned_credits.get(k, 0) for k in set(done) | set(planned_credits)}},
            bands,
            secondary_fraction=sec_frac,
        )
        # Also respect remaining session budget
        hard = max(1, min(hard, session_cap - session_sets))
        if _is_main(ex) and not deload:
            # A single-set log or a spent budget never squeezes a main or
            # pinned lift below the floor (#1316). Accessories are trimmed.
            hard = max(hard, MAIN_LIFT_MIN_SETS)
        # Accessories only: do not schedule sets past the weekly proper-set cap.
        # Main-lift set counts stay on the existing progression path.
        if (
            cap_left is not None
            and muscle_report is not None
            and is_plan_accessory is not None
            and is_plan_accessory(ex, goals)
        ):
            allowed = accessory_sets_allowed(hard, cap_left)
            if allowed < 1:
                continue
            if allowed < hard:
                rx["rationale"] = (
                    f"{rx['rationale']} Weekly proper-set cap leaves room for "
                    f"{allowed} accessory sets."
                ).strip()
            hard = allowed
        hard = min(hard, 4)
        if cap_left is not None:
            cap_left -= hard
        rx["sets"] = hard
        prior_sets = (last or {}).get("sets")
        if prior_sets is None:
            prior_sets = default_hard
        if hard < int(prior_sets or hard):
            framework_note = (
                f"Volume cap: {hard} hard sets "
                f"(ramped band · continuity {continuity.get('label')})."
                if continuity.get("phase") != "normal"
                else f"Volume cap: {hard} hard sets (≈4–8/muscle/week framework)."
            )
            rx["rationale"] = f"{rx['rationale']} {framework_note}".strip()

        credits = credit_sets_for_exercise(
            ex.get("primary_muscles") or [],
            ex.get("secondary_muscles") or [],
            hard,
            secondary_fraction=sec_frac,
        )
        for m, c in credits.items():
            planned_credits[m] = planned_credits.get(m, 0.0) + c
        session_sets += hard

        prescription = {
            "weight_lbs": rx["weight_lbs"],
            "load": rx.get("load"),
            "sets": rx["sets"],
            "reps": rx["reps"],
            "rep_range": rx["rep_range"],
            "rep_range_label": rx.get("rep_range_label"),
            "target_reps": rx.get("target_reps"),
            "progression_reason": rx.get("progression_reason"),
        }
        plan_row = {
            "id": ex["id"],
            "name": ex["name"],
            "priority": ex.get("priority") or 0,
            "primary_muscles": ex["primary_muscles"],
            "secondary_muscles": ex["secondary_muscles"],
            "movement": ex["movement"],
            "movement_pattern": ex.get("movement_pattern") or "",
            "equipment": ex["equipment"],
            "load": rx.get("load"),
            "rep_range": rx.get("rep_range_label"),
            "target_reps": rx.get("target_reps"),
            "progression_reason": rx.get("progression_reason"),
            "prescription": prescription,
            "set_credits": {k: round(v, 2) for k, v in credits.items()},
            "rationale": rx["rationale"],
            "last": rx["last"],
        }
        _copy_assisted_keys(rx, plan_row, prescription)
        plan_ex.append(plan_row)

    def _apply_coverage(rows: List[dict]) -> None:
        nonlocal plan_ex, planned_credits, session_sets
        if use_remainder:
            return
        plan_ex = shape_session_coverage(
            rows,
            st=st,
            pool=pool,
            pool_by_id=pool_by_id,
            pin_ids=pin_ids,
            session_cap=session_cap,
            default_hard=default_hard,
            sessions=sessions,
            by_id=by_id,
            catalog=catalog,
            day=day,
            sec_frac=sec_frac,
            already_logged=_already_logged_today,
            recovery_score=recovery_score,
            continuity=continuity,
            recovery_rhr_under=bool(recovery_rhr_under),
            equipment=equipment if equipment_on else None,
            deload=bool(deload),
            weighins=weighins,
            today_logged_ids=list(today_logged_ids),
            today_logged_names=list(today_logged_names),
            drop_extras=False,
            prior_plans=prior_plans,
            user_id=user_id,
        )
        planned_credits, session_sets = _credit_rows(plan_ex)

    _apply_coverage(plan_ex)

    held_compounds: List[str] = []
    if use_remainder:
        plan_ex = _remainder_plan_rows(remainder["lifts"], pool)
        session_sets = sum(max(0, int(row.get("sets") or 0)) for row in plan_ex)
        planned_credits = {}
    elif plan_ex and ramp.get("live") and not ramp.get("rollback"):
        week_logged = this_week_credits(sessions, catalog, day, sec_frac)

        def _new_equal_rows(current_rows: Sequence[dict]) -> List[dict]:
            taken = {str(row.get("id")) for row in current_rows}
            families: Dict[str, int] = {}
            for row in current_rows:
                fam = pattern_family(row)
                if fam:
                    families[fam] = families.get(fam, 0) + 1
            built: List[dict] = []
            for candidate in pool:
                if str(candidate.get("id")) in taken:
                    continue
                if candidate.get("movement") != "compound":
                    continue
                if primary_hinge_key(candidate) and any(
                    primary_hinge_key(row) for row in current_rows
                ):
                    continue
                fam = pattern_family(candidate)
                if fam and families.get(fam, 0) >= PATTERN_FAMILY_SESSION_CAP:
                    continue
                last = last_performance(sessions, candidate["name"], by_id)
                ex_rx = dict(candidate)
                ex_rx["default_sets"] = 1
                rx_new = prescribe(
                    ex_rx,
                    last,
                    recovery_score=recovery_score,
                    continuity=continuity,
                    default_hard_sets=1,
                    rhr_under_recovered=bool(recovery_rhr_under),
                    equipment=equipment if equipment_on else None,
                    deload=bool(deload),
                    weighins=weighins,
                    as_of=day,
                )
                one = credit_sets_for_exercise(
                    candidate.get("primary_muscles") or [],
                    candidate.get("secondary_muscles") or [],
                    1,
                    secondary_fraction=sec_frac,
                )
                prescription_new = {
                    "weight_lbs": rx_new.get("weight_lbs"),
                    "load": rx_new.get("load"),
                    "sets": 1,
                    "reps": rx_new.get("reps"),
                    "rep_range": rx_new.get("rep_range"),
                    "rep_range_label": rx_new.get("rep_range_label"),
                    "target_reps": rx_new.get("target_reps"),
                    "progression_reason": rx_new.get("progression_reason"),
                }
                fresh = {
                    "id": candidate["id"],
                    "name": candidate["name"],
                    "priority": candidate.get("priority") or 0,
                    "primary_muscles": candidate.get("primary_muscles") or [],
                    "secondary_muscles": candidate.get("secondary_muscles") or [],
                    "movement": candidate.get("movement"),
                    "equipment": candidate.get("equipment") or [],
                    "load": rx_new.get("load"),
                    "rep_range": rx_new.get("rep_range_label"),
                    "target_reps": rx_new.get("target_reps"),
                    "progression_reason": rx_new.get("progression_reason"),
                    "prescription": prescription_new,
                    "set_credits": {k: round(v, 2) for k, v in one.items()},
                    "rationale": str(rx_new.get("rationale") or ""),
                    "last": rx_new.get("last"),
                }
                _copy_assisted_keys(rx_new, fresh, prescription_new)
                built.append(fresh)
            return built

        bumped = bump_equal_sets(
            plan_ex,
            targets=ramp.get("targets") or {},
            logged=week_logged,
            session_muscles=SESSION_MUSCLES.get(st, ()),
            secondary_fraction=sec_frac,
            session_cap=session_cap,
            max_exercises=n,
            new_rows=_new_equal_rows,
            pinned_ids=pinned_lift_ids(goals, st),
            logged_today_ids=today_logged_ids,
            logged_today_names=today_logged_names,
            spare_baseline=done,
            spare_targets=bands,
        )
        plan_ex = bumped["exercises"]
        planned_credits = bumped["planned_credits"]
        session_sets = int(bumped["session_sets"])
        held_compounds = list(bumped.get("held") or [])

    if (
        plan_ex
        and ramp.get("live")
        and not ramp.get("rollback")
        and not use_remainder
    ):
        # After pins, compounds, and the equal-ramp adds: a 1-set slot for
        # a group still under its ramp target, when this letter trains it.
        # If the exercise list is already full, that slot replaces the
        # lowest-priority isolation whose muscle is already at or over target.
        # Compounds stay. The list does not grow past exercises_per_session,
        # and the 14-set cap still holds.
        taken_ids = {str(row.get("id") or "") for row in plan_ex}
        session_ok = set(SESSION_MUSCLES.get(st, ()))

        def _hits_group(candidate: dict, group: str) -> bool:
            tagged = [
                normalize_muscle(m)
                for m in list(candidate.get("volume_primary") or [])
                + list(candidate.get("primary_muscles") or [])
            ]
            return group in tagged

        def _coverage_pick(group: str) -> Optional[dict]:
            hits = []
            for candidate in pool:
                if str(candidate.get("id") or "") in taken_ids:
                    continue
                if _already_logged_today(candidate):
                    continue
                if _family_slot_taken(candidate, plan_ex):
                    continue
                if _hand_only_pattern(candidate):
                    continue
                if not _hits_group(candidate, group):
                    continue
                hits.append(candidate)
            if not hits:
                return None
            hits.sort(
                key=lambda candidate: (
                    0 if candidate.get("movement") == "isolation" else 1,
                    -int(candidate.get("priority") or 0),
                    str(candidate.get("name") or ""),
                )
            )
            return hits[0]

        added_rows: List[dict] = []

        def _band_min(group: str) -> float:
            band = bands.get(group) or {}
            try:
                return float(band.get("min") or 0)
            except (TypeError, ValueError):
                return 0.0

        def _have(group: str) -> float:
            return float(done.get(group) or 0) + float(planned_credits.get(group) or 0)

        def _already_primary(group: str) -> bool:
            for row in list(plan_ex) + added_rows:
                prim = [normalize_muscle(m) for m in (row.get("primary_muscles") or [])]
                if group in prim:
                    return True
            return False

        def _row_sets(row: dict) -> int:
            try:
                return int((row.get("prescription") or {}).get("sets") or 0)
            except (TypeError, ValueError):
                return 0

        def _spare_isolation() -> Optional[dict]:
            """Lowest-priority isolation that can leave the session.

            Every muscle it credits must stay at or over target without it.
            A compound is never a candidate. A lift already logged today stays.
            """
            spares = []
            for index, row in enumerate(plan_ex):
                if str(row.get("movement") or "") == "compound":
                    continue
                if str(row.get("id") or "") in pin_ids:
                    continue
                if _already_logged_today(row):
                    continue
                family = pattern_family(row)
                if family and not any(
                    other is not row and pattern_family(other) == family
                    for other in plan_ex
                ):
                    continue
                credits = row.get("set_credits") or {}
                if not credits:
                    continue
                covered = True
                for muscle, credit in credits.items():
                    target = _band_min(normalize_muscle(muscle))
                    remain = _have(normalize_muscle(muscle)) - float(credit)
                    if remain + 1e-9 < target:
                        covered = False
                        break
                if not covered:
                    continue
                src = pool_by_id.get(str(row.get("id") or "")) or row
                spares.append((int(src.get("priority") or 0), -index, row))
            if not spares:
                return None
            spares.sort(key=lambda item: (item[0], item[1]))
            return spares[0][2]

        for group in ZERO_COVERAGE_GROUPS:
            if group not in session_ok:
                continue
            if group == "abs" and not abs_session_due(
                st,
                sessions,
                catalog,
                day,
                today_logged_ids=list(today_logged_ids),
                today_logged_names=list(today_logged_names),
            ):
                continue
            target = _band_min(group)
            if target <= 0 or _have(group) + 1e-9 >= target:
                continue
            if _already_primary(group):
                continue
            candidate = _coverage_pick(group)
            if candidate is None:
                continue
            pattern = str(candidate.get("movement_pattern") or "").strip().lower()
            if (
                st == "legs"
                and _is_back_extension_row(candidate)
                and str(candidate.get("id") or "") not in set(pin_ids)
            ):
                hinge_sets = sum(
                    _row_sets(row)
                    for row in list(plan_ex) + added_rows
                    if primary_hinge_key(row)
                )
                if hinge_sets >= HINGE_LOW_BELOW:
                    continue
            if pattern in ("hip_adduction", "hip_abduction") and any(
                str(row.get("movement_pattern") or "").strip().lower() == pattern
                for row in list(plan_ex) + added_rows
            ):
                continue
            # A full session can swap a 1-set coverage lift for the
            # lowest-priority isolation whose muscle is already covered.
            # Compounds stay. The session does not grow past n or the cap.
            occupied = len(plan_ex) + len(added_rows)
            replacing: Optional[dict] = None
            if occupied >= n and (today_logged_ids or today_logged_names):
                # A set already logged today does not evict a different lift.
                continue
            if occupied >= n:
                replacing = _spare_isolation()
                if replacing is None:
                    continue
                if session_sets - _row_sets(replacing) + 1 > session_cap:
                    continue
            elif session_sets + 1 > session_cap:
                continue
            last = last_performance(sessions, candidate["name"], by_id)
            ex_rx = dict(candidate)
            ex_rx["default_sets"] = 1
            rx_new = prescribe(
                ex_rx,
                last,
                recovery_score=recovery_score,
                continuity=continuity,
                default_hard_sets=1,
                rhr_under_recovered=bool(recovery_rhr_under),
                equipment=equipment if equipment_on else None,
                deload=bool(deload),
                weighins=weighins,
                as_of=day,
            )
            one = credit_sets_for_exercise(
                candidate.get("primary_muscles") or [],
                candidate.get("secondary_muscles") or [],
                1,
                secondary_fraction=sec_frac,
            )
            prescription_new = {
                "weight_lbs": rx_new.get("weight_lbs"),
                "load": rx_new.get("load"),
                "sets": 1,
                "reps": rx_new.get("reps"),
                "rep_range": rx_new.get("rep_range"),
                "rep_range_label": rx_new.get("rep_range_label"),
                "target_reps": rx_new.get("target_reps"),
                "progression_reason": rx_new.get("progression_reason"),
            }
            fresh = {
                "id": candidate["id"],
                "name": candidate["name"],
                "primary_muscles": candidate.get("primary_muscles") or [],
                "secondary_muscles": candidate.get("secondary_muscles") or [],
                "movement": candidate.get("movement"),
                "movement_pattern": candidate.get("movement_pattern") or "",
                "equipment": candidate.get("equipment") or [],
                "load": rx_new.get("load"),
                "rep_range": rx_new.get("rep_range_label"),
                "target_reps": rx_new.get("target_reps"),
                "progression_reason": rx_new.get("progression_reason"),
                "prescription": prescription_new,
                "set_credits": {k: round(v, 2) for k, v in one.items()},
                "rationale": (
                    str(rx_new.get("rationale") or "")
                    + f" Coverage: 1 hard set for {group.replace('_', ' ')} under target."
                ).strip(),
                "last": rx_new.get("last"),
            }
            _copy_assisted_keys(rx_new, fresh, prescription_new)
            if replacing is not None:
                for muscle, credit in (replacing.get("set_credits") or {}).items():
                    planned_credits[muscle] = float(planned_credits.get(muscle) or 0) - float(credit)
                    if planned_credits[muscle] <= 1e-9:
                        planned_credits.pop(muscle, None)
                session_sets = max(0, session_sets - _row_sets(replacing))
                plan_ex.remove(replacing)
            added_rows.append(fresh)
            taken_ids.add(str(candidate.get("id") or ""))
            for muscle, credit in one.items():
                planned_credits[muscle] = planned_credits.get(muscle, 0.0) + credit
            session_sets += 1
        if added_rows:
            compounds_new = [
                row for row in added_rows if row.get("movement") == "compound"
            ]
            isolations_new = [
                row for row in added_rows if row.get("movement") != "compound"
            ]
            insert_at = 0
            for index, row in enumerate(plan_ex):
                if row.get("movement") == "compound":
                    insert_at = index + 1
            for offset, row in enumerate(compounds_new):
                plan_ex.insert(insert_at + offset, row)
            plan_ex.extend(isolations_new)

    # Ramp bumps can raise the hinge to 2 sets. Drop back extension in that
    # case, and put any coverage rows back into the legs order. A compound
    # the ramp added stays; only a second hinge is removed.
    _apply_coverage_finalize = shape_session_coverage
    if not use_remainder:
        plan_ex = _apply_coverage_finalize(
            plan_ex,
            st=st,
            pool=pool,
            pool_by_id=pool_by_id,
            pin_ids=pin_ids,
            session_cap=session_cap,
            default_hard=default_hard,
            sessions=sessions,
            by_id=by_id,
            catalog=catalog,
            day=day,
            sec_frac=sec_frac,
            already_logged=_already_logged_today,
            recovery_score=recovery_score,
            continuity=continuity,
            recovery_rhr_under=bool(recovery_rhr_under),
            equipment=equipment if equipment_on else None,
            deload=bool(deload),
            weighins=weighins,
            today_logged_ids=list(today_logged_ids),
            today_logged_names=list(today_logged_names),
            drop_extras=False,
            prior_plans=prior_plans,
            user_id=user_id,
        )
        planned_credits, session_sets = _credit_rows(plan_ex)

    # Report volume against long-term bands, but annotate ramped planning bands
    balance = _stamp_ramp(
        volume_balance_report(
            tally, goals, planned_credits=planned_credits, bands=long_bands
        )
    )
    balance["planning_bands"] = {
        m: {"min": bands[m]["min"], "max": bands[m]["max"], "priority": bands[m]["priority"]}
        for m in bands
    }
    balance["continuity"] = {
        "phase": continuity.get("phase"),
        "volume_band_scale": continuity.get("volume_band_scale"),
        "note": (
            "Weekly under-target fill uses ramped planning bands during return — "
            "not multi-week catch-up."
            if continuity.get("phase") != "normal"
            else "Full weekly band."
        ),
    }
    balance["suggested_focus"] = focus_res.get("suggested") or suggest_focus_muscles(
        tally, goals
    )
    balance["focus"] = {
        "muscles": list(goals.get("focus_muscles") or []),
        "source": focus_res.get("source"),
        "reason": focus_res.get("reason"),
    }

    last_st = last_session_type(sessions)
    empty_plan_error = None
    if not plan_ex:
        if equipment_on:
            empty_plan_error = (
                f"No accessible equipment can load a {st.upper()} lift from the library. "
                "Fix the equipment inventory — the planner will not invent lifts."
            )
        else:
            empty_plan_error = (
                f"No {st.upper()} plan could be built from the library."
            )
        msg_parts = [empty_plan_error]
    else:
        if use_remainder:
            msg_parts = [
                (
                    f"Remaining {st.upper()} work "
                    f"({len(plan_ex)} lifts, {session_sets} sets, "
                    f"{float(remainder.get('volume') or 0):g} lb)."
                )
            ]
        else:
            msg_parts = [
                f"Suggested {st.upper()} session ({len(plan_ex)} exercises, {session_sets} hard sets)."
            ]
    if continuity.get("phase") != "normal":
        msg_parts.insert(0, continuity.get("summary") or continuity.get("label") or "Return phase")
    if last_st:
        msg_parts.append(f"Last trained: {last_st}")
    if days is not None:
        msg_parts.append(f"{days}d since last log")
    if recovery_label:
        msg_parts.append(f"Recovery: {recovery_label}")
    focus_list = list(goals.get("focus_muscles") or [])
    if focus_list:
        src = focus_res.get("source") or "auto"
        pretty = ", ".join(m.replace("_", " ") for m in focus_list)
        label = "Auto focus" if src == "auto" else "Focus"
        msg_parts.append(f"{label}: {pretty}")
    under = balance.get("under_target") or []
    if under and continuity.get("phase") == "normal":
        msg_parts.append(
            f"Volume fill: {', '.join(under[:4])}"
            + ("…" if len(under) > 4 else "")
        )
    elif under and continuity.get("phase") != "normal":
        msg_parts.append(
            f"Ramp targets (not catch-up): {', '.join(under[:3])}"
            + ("…" if len(under) > 3 else "")
        )
    if held_compounds:
        import logging

        logging.getLogger("fitdash.workout").info(
            "held compounds: %s", " | ".join(held_compounds)
        )
    if ramp.get("live"):
        msg_parts.append(str(ramp.get("today_line") or ""))
    elif continuity.get("phase") == "normal":
        msg_parts.append("Framework: ≈4–8 sets/muscle/week (w/ overlap)")
    else:
        scale_pct = int(round(float(continuity.get("volume_band_scale") or 1) * 100))
        msg_parts.append(
            f"Framework: ≈4–8 long-term · this week planning band ~{scale_pct}% ramp"
        )

    if plan_next:
        display_session = closed_letter
        nxt_open = st
        trained = True
        session_closed = True
        logged_out = closed_letter
    else:
        display_session = st
        nxt_open = logged_today if pin_open_session else next_session_type(sessions, goals)
        trained = False
        session_closed = False
        logged_out = logged_today
    if plan_next and plan_ex:
        message = (
            f"Already trained today ({str(display_session).upper()}). "
            f"Next session: {str(nxt_open).upper()}."
        )
        if ramp.get("live"):
            message = f"{message} · {ramp.get('today_line') or ''}".strip()
    else:
        message = " · ".join(part for part in msg_parts if part)
    if plan_ex:
        plan_ex = collapse_family_duplicates(
            plan_ex,
            bands=bands,
            done=done,
            last_family_ids=last_family_ids,
            session_cap=session_cap,
            sec_frac=sec_frac,
            biceps_under=biceps_under,
        )
    message = ensure_workout_message(message, ramp)
    out = {
        "date": day,
        "session_type": display_session,
        "is_rest_day": False,
        "already_trained_today": trained,
        "session_closed_today": session_closed,
        "ppl_logged_today": logged_out,
        "next_session_type": nxt_open,
        "exercises": plan_ex,
        "message": message,
        "held_compounds": held_compounds,
        "goals": goals,
        "volume": balance,
        "context": {
            "recovery_label": recovery_label,
            "recovery_score": recovery_score,
            "last_session_type": last_st,
            "next_session_type": nxt_open,
            "already_trained_today": trained,
            "session_closed_today": session_closed,
            "ppl_logged_today": logged_out,
            "days_since_last": days,
            "training_continuity": continuity,
            "catalog_available": len(available),
            "pool_for_session": len(pool),
            "equipment_filtered": equipment_on,
            "equipment_owned": (
                sorted(
                    {
                        str(i.get("tag"))
                        for i in ((equipment or {}).get("items") or [])
                        if isinstance(i, dict) and i.get("tag")
                    }
                )
                if equipment_on
                else []
            ),
            "session_hard_sets": session_sets,
            "session_working_set_cap": session_cap,
            "volume_framework": VOLUME_FRAMEWORK,
            "focus": balance["focus"],
            "weekly_sets": tally,
        },
    }
    if empty_plan_error and not use_remainder:
        out["generate_error"] = empty_plan_error
        out["message"] = empty_plan_error
        out["context"]["generate_error"] = empty_plan_error
    if (
        (today_logged_ids or today_logged_names)
        and not use_remainder
        and not plan_next
        and not morning_projection
    ):
        # One projection of the plan without the logs that counted as today.
        # Drop those same rows (wake window or civil day — whichever made
        # them "today"). A second call is not a projection: morning_projection
        # is the base case, and a filter that removes nothing is the other.
        # The old civil-date-only filter left an after-midnight /log session
        # in the list, so every call still saw it and called itself again.
        today_ids = {id(s) for s in today_sessions}
        morning_sessions = [s for s in sessions if id(s) not in today_ids]
        if len(morning_sessions) < len(list(sessions)):
            morning = generate_workout_plan(
                catalog,
                goals,
                morning_sessions,
                recovery_label=recovery_label,
                recovery_score=recovery_score,
                recovery_sparse=recovery_sparse,
                recovery_rhr_under=recovery_rhr_under,
                deload=deload,
                session_type=st,
                as_of=day,
                equipment=equipment,
                train_parent_completed=train_parent_completed,
                last_wake_at=last_wake_at,
                now=now,
                weighins=weighins,
                training_objective=None,
                lifts_status=lifts_status,
                prior_lifts_status=prior_lifts_status,
                restore_flag=restore_flag,
                prior_restore_flag=prior_restore_flag,
                phase=phase,
                morning_projection=True,
            )
            if str(morning.get("session_type") or "") == st and not morning.get("is_rest_day"):
                morning_rows = [ex for ex in (morning.get("exercises") or []) if isinstance(ex, dict)]
                matched = prescribed_log_matches(morning_rows, today_sessions, catalog, by_id)
                matched_ids = {id(ex) for ex in matched}
                kept = [ex for ex in morning_rows if id(ex) not in matched_ids]
                # A date change can salt in one new accessory. The session is
                # still done when every compound and the hinge were logged.
                unlogged_mains = [
                    ex for ex in kept
                    if str(ex.get("movement") or "") == "compound" or primary_hinge_key(ex)
                ]
                session_done = bool(matched) and not unlogged_mains and (
                    not kept or len(matched) >= SESSION_EXERCISE_FLOOR
                )
                if morning_rows and session_done:
                    # Every prescribed lift was logged (Log tab, no quest
                    # check-off). That session is done. Do not leave an
                    # empty "0 lifts" plan and do not project again.
                    nxt = next_letter_after(st, goals)
                    n_match = len(matched)
                    unit = "lift" if n_match == 1 else "lifts"
                    out["exercises"] = []
                    out["already_trained_today"] = True
                    out["session_closed_today"] = True
                    out["session_type"] = st
                    out["ppl_logged_today"] = st
                    out["next_session_type"] = nxt
                    out["prescribed_match_count"] = n_match
                    out["prescribed_planned_count"] = len(morning_rows)
                    out["message"] = (
                        f"Already trained today ({st.upper()}). "
                        f"{n_match} {unit} as prescribed. "
                        f"Next session: {str(nxt).upper()} tomorrow."
                    )
                    if isinstance(out.get("context"), dict):
                        out["context"]["already_trained_today"] = True
                        out["context"]["session_closed_today"] = True
                        out["context"]["ppl_logged_today"] = st
                        out["context"]["next_session_type"] = nxt
                        out["context"]["session_hard_sets"] = 0
                        out["context"]["prescribed_match_count"] = n_match
                        out["context"]["prescribed_planned_count"] = len(morning_rows)
                    out["held_compounds"] = []
                else:
                    # Keep this morning's lift list. Drop what was logged.
                    # Do not add a new lift and do not swap one out.
                    kept_sets = sum(
                        int((ex.get("prescription") or {}).get("sets") or 0) for ex in kept
                    )
                    out["exercises"] = kept
                    out["prescribed_match_count"] = len(matched)
                    out["prescribed_planned_count"] = len(morning_rows)
                    out["message"] = re.sub(
                        rf"Suggested {re.escape(st.upper())} session \(\d+ exercises, \d+ hard sets\)",
                        f"Suggested {st.upper()} session ({len(kept)} exercises, {kept_sets} hard sets)",
                        str(out.get("message") or ""),
                    )
                    if isinstance(out.get("context"), dict):
                        out["context"]["session_hard_sets"] = kept_sets
                        out["context"]["prescribed_match_count"] = len(matched)
                        out["context"]["prescribed_planned_count"] = len(morning_rows)
                    out["held_compounds"] = [
                        note for note in (out.get("held_compounds") or [])
                        if "Did not add" not in note
                    ]
    return _stamp_plan_remainder(out, remainder, training_objective)


def update_goals(raw: dict) -> dict:
    g = normalize_goals(raw)
    g["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return g


def add_or_update_exercise(catalog: dict, raw: dict) -> dict:
    cat = deepcopy(catalog) if catalog else {"exercises": []}
    ex = normalize_exercise(raw)
    items = list(cat.get("exercises") or [])
    replaced = False
    for i, existing in enumerate(items):
        if not isinstance(existing, dict):
            continue
        if str(existing.get("id")) == ex["id"] or _norm_name(
            str(existing.get("name") or "")
        ) == _norm_name(ex["name"]):
            items[i] = ex
            replaced = True
            break
    if not replaced:
        items.append(ex)
    cat["exercises"] = items
    cat["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return cat


def set_exercise_available(catalog: dict, exercise_id: str, available: bool) -> dict:
    cat = deepcopy(catalog) if catalog else {"exercises": []}
    for ex in cat.get("exercises") or []:
        if isinstance(ex, dict) and str(ex.get("id")) == exercise_id:
            if available and exercise_is_retired(ex):
                ex["available"] = False
                ex["selectable"] = False
                continue
            ex["available"] = bool(available)
    cat["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return cat


def redirect_retired_exercises(exercises: Sequence[Any], catalog: Optional[dict]) -> List[dict]:
    """Swap a retired prescription for its successor. Drop it if that lift is already planned.

    History rows are not passed through here. This is the plan, quest, and
    swap emission path.
    """
    library = catalog_exercises(catalog or {}, available_only=False) if catalog else []
    by_id = {ex["id"]: ex for ex in library}
    incoming_ids = set()
    for raw in exercises or []:
        if not isinstance(raw, dict):
            continue
        eid = str(raw.get("id") or "").strip()
        if eid:
            incoming_ids.add(eid)
        else:
            cid = _canonical_exercise_id(str(raw.get("name") or ""), by_id)
            if cid:
                incoming_ids.add(cid)
    out: List[dict] = []
    used: Set[str] = set()
    for raw in exercises or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        eid = str(row.get("id") or "").strip()
        cat = by_id.get(eid) if eid else None
        if cat is None:
            cid = _canonical_exercise_id(str(row.get("name") or ""), by_id)
            cat = by_id.get(cid) if cid else None
            eid = str((cat or {}).get("id") or eid)
        if cat is not None and exercise_is_retired(cat):
            succ_id = str(cat.get("replaced_by") or "").strip()
            succ = by_id.get(succ_id)
            if (
                not succ
                or exercise_is_retired(succ)
                or succ_id in used
                or (succ_id in incoming_ids and succ_id != eid)
            ):
                continue
            row["id"] = succ["id"]
            row["name"] = succ["name"]
            row["primary_muscles"] = list(succ.get("primary_muscles") or row.get("primary_muscles") or [])
            row["replaced_retired"] = cat["id"]
            eid = succ["id"]
        if eid and eid in used:
            continue
        if eid:
            used.add(eid)
        out.append(row)
    return out
