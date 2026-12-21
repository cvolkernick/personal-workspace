"""Lift prescription text: format and parse both shapes.

New (explicit, reps then sets, spaces around ×):
  ``75 lb × 5 reps × 3 sets``
  ``12 reps × 2 sets``
  ``Smith Flat Bench — 75 lb × 5 reps × 3 sets``

Legacy (sets then reps, no spaces around ×):
  ``75.0 lb 3×5``
  ``2×7``
  ``DB Flat Press (50 lb 3×10)``

The new form always has spaces around ×. The legacy form never does.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

TIMES = "\u00d7"
DASH = "\u2014"


def fmt_load(w) -> str:
    n = float(w)
    return str(int(round(n))) if abs(n - round(n)) < 1e-9 else f"{n:g}"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def format_rx(weight_lbs, reps, sets, *, explicit: bool = True) -> str:
    """'75 lb × 5 reps × 3 sets' | '12 reps × 2 sets' | '50 lb × 8 reps × 1 set'."""
    r = _plural(int(reps), "rep", "reps") if explicit else str(int(reps))
    s = _plural(int(sets), "set", "sets") if explicit else str(int(sets))
    core = f"{r} {TIMES} {s}"
    if weight_lbs is not None and float(weight_lbs) > 0:
        return f"{fmt_load(weight_lbs)} lb {TIMES} {core}"
    return core


def lift_task_title(name: str, rx: str, cue: str = "") -> str:
    if not rx:
        return name + (f" {DASH} {cue}" if cue else "")
    return f"{name} {DASH} {rx}" + (f" \u00b7 {cue}" if cue else "")


# v2 / explicit: "75 lb × 5 reps × 3 sets", "12 reps × 2 sets" (words optional, spaces required)
_NEW = re.compile(
    r"(?:(?P<w>\d+(?:\.\d+)?)\s*lb\s*\u00d7\s*)?"
    r"(?P<reps>\d+)(?:\s*reps?)?\s+\u00d7\s+(?P<sets>\d+)(?:\s*sets?)?",
    re.I,
)
# Legacy: unspaced sets×reps, sets first ("3×5", "2×7").
_LEGACY = re.compile(r"(?P<sets>\d+)\s*[\u00d7xX]\s*(?P<reps>\d+)")
_WEIGHT = re.compile(r"(\d+(?:\.\d+)?)\s*lb", re.I)

# "Name — detail" (new). "Name (detail)" (legacy; name may itself contain parens).
TITLE_NEW = re.compile(r"^(?P<name>.+?)\s+\u2014\s+(?P<detail>.+)$")
TITLE_LEGACY = re.compile(r"^(?P<name>.+?)\s+\((?P<detail>[^)]*)\)\s*$")


def parse_rx(text: str) -> Tuple[Optional[float], Optional[int], Optional[int]]:
    """(weight_lbs, reps, sets). New format first (spaced ×, reps first), then legacy (sets first)."""
    t = text or ""
    m = _NEW.search(t)
    if m:
        w = float(m.group("w")) if m.group("w") else None
        return w, int(m.group("reps")), int(m.group("sets"))
    m = _LEGACY.search(t)
    w = None
    mw = _WEIGHT.search(t)
    if mw:
        w = float(mw.group(1))
    if m:
        return w, int(m.group("reps")), int(m.group("sets"))
    return w, None, None


def split_lift_title(title: str) -> Tuple[str, str]:
    """(name, detail) for either title shape; ("title", "") when neither matches."""
    t = (title or "").strip()
    m = TITLE_NEW.match(t)
    if m and parse_rx(m.group("detail"))[1] is not None:
        return m.group("name").strip(), m.group("detail").strip()
    m = TITLE_LEGACY.match(t)
    if m:
        return m.group("name").strip(), m.group("detail").strip()
    return t, ""


def catalog_unit_hint(cat_ex: Optional[dict]) -> str:
    """Human-readable load unit hint derived from catalog metadata (#1482)."""
    if not isinstance(cat_ex, dict):
        return "lbs"
    explicit = str(
        cat_ex.get("weight_unit_hint") or cat_ex.get("unit_hint") or ""
    ).strip()
    if explicit:
        return explicit
    name = str(cat_ex.get("name") or "").lower()
    equip = [str(e or "").lower() for e in (cat_ex.get("equipment") or [])]
    eq_set = set(equip)
    if "assisted" in name or "assisted_bodyweight" in eq_set:
        return "lbs counterbalance"
    if any("dumbbell" in e for e in equip) or name.startswith("db ") or "dumbbell" in name:
        return "lbs per dumbbell"
    if any("kettlebell" in e for e in equip) or name.startswith("kb ") or "kettlebell" in name:
        return "lbs per kettlebell"
    if any("smith" in e for e in equip) or "smith" in name:
        return "lbs (plates + bar)"
    if any(k in e for e in equip for k in ("barbell", "ez_bar", "ez bar", "trap_bar")):
        return "lbs total (bar + plates)"
    if any(k in e for e in equip for k in ("plate_loaded", "sled")) or "leg press" in name:
        return "lbs (plates loaded)"
    if any(k in e for e in equip for k in ("cable", "machine", "pulley", "stack", "pec_deck")):
        return "lbs (pin stack)"
    if eq_set and eq_set.issubset({"bodyweight", "pullup_bar", "dip_bars", "bench", "mat"}):
        return "lbs added (or BW)"
    return "lbs"
