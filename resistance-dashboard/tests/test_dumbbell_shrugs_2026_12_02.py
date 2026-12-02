"""Dumbbell Shrugs replace Smith/Barbell Shrugs as the programmed shrug
(spec fitdash-shrug-swap-wrist-2026-12-02).

History for both bar shrugs still resolves and credits traps. No log, food-log,
equipment, or Turso writes: pure planner and catalog reads.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from rt_dashboard import muscle_sets as ms
from rt_dashboard.catalog_guard import resolve_catalog_id
from rt_dashboard.models import ExerciseEntry, Session, SetEntry
from rt_dashboard.workout_planner import (
    NAME_ALIASES,
    SHRUG_FAMILY,
    generate_workout_plan,
    pattern_family,
)
from rt_dashboard.workout_store import load_workspace_catalog, load_workspace_goals

ROOT = Path(__file__).resolve().parents[1]
APP_CATALOG = ROOT / "fitness" / "exercises" / "catalog.json"
REPO_CATALOG = ROOT.parent / "fitness" / "exercises" / "catalog.json"
CATALOG, _ = load_workspace_catalog()
GOALS, _ = load_workspace_goals()
BAR_SHRUGS = {"Smith Shrugs", "Barbell Shrugs"}
DB_KEYS = (
    "dumbbell shrugs",
    "dumbbell shrug",
    "db shrugs",
    "db shrug",
    "neutral shrug",
    "neutral db shrugs",
)


def _by_id(catalog=None):
    return {e["id"]: e for e in (catalog or CATALOG)["exercises"]}


def _s(day, kind, *lifts):
    return Session(
        date=day,
        session_type=kind,
        exercises=[ExerciseEntry(name=n, sets=[SetEntry(w, s, r)]) for (n, w, s, r) in lifts],
    )


def _plan(history, kind, as_of):
    return generate_workout_plan(
        CATALOG, GOALS, history, recovery_score=80, session_type=kind, as_of=as_of
    )


def _shrugs(plan):
    return [e for e in plan["exercises"] if "shrug" in e["name"].lower()]


# The shape of today's real history: last shrug was a logged Barbell Shrugs.
HISTORY = [
    _s("2026-11-10", "push", ("Smith Shrugs", 110, 1, 13)),
    _s("2026-11-22", "pull", ("Barbell Shrugs", 95, 2, 15), ("Pulldowns", 100, 3, 8)),
]


class CatalogRows(unittest.TestCase):
    def test_copies_are_identical(self):
        self.assertEqual(APP_CATALOG.read_bytes(), REPO_CATALOG.read_bytes())
        json.loads(APP_CATALOG.read_text())

    def test_db_shrugs_row(self):
        row = _by_id()["db-shrugs"]
        self.assertEqual(row["name"], "Dumbbell Shrugs")
        self.assertIs(row["available"], True)
        self.assertEqual(row["session_types"], ["pull"])
        self.assertEqual(row["equipment"], ["dumbbells"])
        self.assertEqual(row["rep_range"], [10, 15])
        self.assertIs(row["starting_load"], False)
        self.assertIs(row["rep_band_locked"], True)
        self.assertEqual(row["primary_muscles"], ["traps"])
        self.assertEqual(row["volume_primary"], ["traps"])
        self.assertEqual(row["movement"], "isolation")
        self.assertEqual(row["priority"], 3)
        self.assertEqual(row["aliases"], ["Dumbbell Shrugs", "DB Shrugs", "Neutral DB Shrugs"])

    def test_bar_shrugs_are_credit_only_and_keep_their_names(self):
        rows = _by_id()
        self.assertEqual(rows["smith-shrugs"]["name"], "Smith Shrugs")
        self.assertEqual(rows["barbell-shrugs"]["name"], "Barbell Shrugs")
        for rid in ("smith-shrugs", "barbell-shrugs"):
            self.assertIs(rows[rid]["available"], False, rid)
            self.assertEqual(rows[rid]["session_types"], ["pull", "push"], rid)
            self.assertEqual(rows[rid]["primary_muscles"], ["traps"], rid)
        self.assertEqual(rows["smith-shrugs"]["equipment"], ["smith_machine"])
        self.assertEqual(rows["barbell-shrugs"]["equipment"], ["barbell"])

    def test_cable_shrugs_are_not_added(self):
        self.assertNotIn("cable-shrugs", _by_id())

    def test_only_one_available_shrug(self):
        live = [e["id"] for e in CATALOG["exercises"] if e.get("available") and "shrug" in e["id"]]
        self.assertEqual(live, ["db-shrugs"])

    def test_shrug_family(self):
        self.assertEqual(pattern_family(_by_id()["db-shrugs"]), SHRUG_FAMILY)


def _pull_days(history, start="2026-12-02", count=21):
    """Pull plans over consecutive days. The shrug is a rotation accessory (as
    Smith Shrugs was), so it shows on some pull days, not every one."""
    from datetime import date, timedelta

    day0 = date.fromisoformat(start)
    return [_plan(history, "pull", str(day0 + timedelta(days=i))) for i in range(count)]


class PlannerSlot(unittest.TestCase):
    def test_pull_programs_dumbbell_shrugs_never_the_bar(self):
        for history in ([], HISTORY):
            plans = _pull_days(history)
            seen = set()
            for plan in plans:
                shrugs = _shrugs(plan)
                self.assertLessEqual(len(shrugs), 1, "one shrug per session")
                for row in shrugs:
                    seen.add(row["name"])
                    self.assertLessEqual(row["prescription"]["sets"], 2)
                self.assertFalse(BAR_SHRUGS & {e["name"] for e in plan["exercises"]})
            self.assertEqual(seen, {"Dumbbell Shrugs"}, history)

    def test_no_invented_starting_load(self):
        rows = [r for p in _pull_days(HISTORY) for r in _shrugs(p)]
        self.assertTrue(rows)
        for row in rows:
            self.assertIsNone(row["prescription"]["weight_lbs"])
            self.assertIsNone(row.get("load"))
            self.assertEqual(row["prescription"].get("load_source", row.get("load_source")), "unlogged")
            self.assertEqual(row.get("rep_range"), "10-15")
            self.assertNotIn("weight_text", row)

    def test_push_has_no_shrug(self):
        for day in ("2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"):
            self.assertEqual(_shrugs(_plan(HISTORY, "push", day)), [], day)

    def test_bar_shrug_history_does_not_bring_the_bar_back(self):
        # Logged both bar shrugs on the same pull day (2026-10-08 in real history).
        both = [_s("2026-10-08", "pull", ("Smith Shrugs", 90, 1, 13), ("Barbell Shrugs", 95, 1, 13))]
        for plan in _pull_days(both, start="2026-10-12"):
            self.assertFalse(BAR_SHRUGS & {e["name"] for e in plan["exercises"]})


class AliasesAndCredits(unittest.TestCase):
    def test_db_aliases_resolve_to_db_shrugs(self):
        for key in DB_KEYS:
            self.assertEqual(NAME_ALIASES.get(key), "db-shrugs", key)
            self.assertEqual(resolve_catalog_id(key, CATALOG), "db-shrugs", key)
        self.assertEqual(resolve_catalog_id("DB Shrugs", CATALOG), "db-shrugs")

    def test_bar_names_still_resolve_to_their_own_rows(self):
        self.assertEqual(resolve_catalog_id("Smith Shrugs", CATALOG), "smith-shrugs")
        self.assertEqual(resolve_catalog_id("Barbell Shrugs", CATALOG), "barbell-shrugs")
        self.assertEqual(NAME_ALIASES["smith shrugs"], "smith-shrugs")
        self.assertEqual(NAME_ALIASES["barbell shrugs"], "barbell-shrugs")
        self.assertEqual(NAME_ALIASES["barbell shrug"], "barbell-shrugs")

    def test_app_js_alias_map_matches(self):
        src = (ROOT / "static" / "app.js").read_text()
        for key in DB_KEYS:
            self.assertIn(f'"{key}": "db-shrugs"', src, key)
        self.assertIn('"smith shrugs": "smith-shrugs"', src)
        self.assertIn('"barbell shrugs": "barbell-shrugs"', src)
        self.assertNotIn('"smith shrugs": "db-shrugs"', src)

    def test_bar_shrug_history_still_credits_traps(self):
        sessions = [
            {"date": "2026-11-23", "session_type": "pull", "exercises": [
                {"name": "Smith Shrugs", "sets": [{"weight_lbs": 110, "sets": 2, "reps": 13}]},
                {"name": "Barbell Shrugs", "sets": [{"weight_lbs": 95, "sets": 2, "reps": 15}]},
            ]},
        ]
        credits, proper = ms.week_group_credits(sessions, CATALOG, week_start="2026-11-23")
        self.assertGreaterEqual(credits["traps"], 4.0)
        self.assertGreaterEqual(proper, 4)
        # Stored names are read, never rewritten.
        self.assertEqual(sessions[0]["exercises"][0]["name"], "Smith Shrugs")


if __name__ == "__main__":
    unittest.main()
