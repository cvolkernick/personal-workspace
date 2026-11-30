"""Log picker vs history chart (spec fitdash-log-picker-history-mismatch-2026-11-30).

Catalog is the name source of truth. The Log picker unions lifts with history
(even ``available=false``) under the catalog name; the history chart uses the
same canonical names. Stored logs are not rewritten. No "Smith Flat Press".
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rt_dashboard.analytics import (  # noqa: E402
    catalog_lift_aliases,
    dashboard_payload,
)
from rt_dashboard.models import ExerciseEntry, Session, SetEntry  # noqa: E402

CATALOG = json.loads(
    (ROOT.parent / "fitness" / "exercises" / "catalog.json").read_text(encoding="utf-8")
)
GOALS = json.loads(
    (ROOT.parent / "fitness" / "exercises" / "goals.json").read_text(encoding="utf-8")
)


def _s(day: str, kind: str, *rows) -> Session:
    return Session(
        date=day,
        session_type=kind,
        exercises=[ExerciseEntry(name=n, sets=[SetEntry(w, s, r)]) for n, w, s, r in rows],
    )


SESSIONS = [
    _s("2026-11-17", "push", ("Smith Flat Bench", 70, 1, 10), ("DB Flat Press", 50, 2, 5)),
    _s("2026-11-22", "pull", ("Smith Barbell Row", 95, 3, 8), ("Barbell Shrugs", 135, 3, 12)),
    _s("2026-11-10", "pull", ("Smith Row", 90, 3, 8), ("Seated Cable Row", 120, 3, 10)),
    _s("2026-11-05", "push", ("Barbell Flat Bench Press", 135, 3, 6)),
    _s("2026-11-29", "push", ("Tricep Pushdowns", 47.5, 3, 12)),
    _s("2026-09-05", "push", ("Tricep Pushdown", 40, 3, 12)),
    _s("2026-11-24", "legs", ("Calf Raises", 110, 4, 8), ("RDLs", 155, 3, 8)),
    _s("2026-11-26", "legs", ("Calf Extensions", 115, 3, 10)),
]


class HistoryChartCanonicalNames(unittest.TestCase):
    def setUp(self):
        self.payload = dashboard_payload(SESSIONS, goals=GOALS, catalog=CATALOG)
        self.top = self.payload["top_exercises"]

    def test_one_calf_entry_and_one_smith_row(self):
        self.assertIn("Calf Extensions", self.top)
        self.assertNotIn("Calf Raises", self.top)
        self.assertIn("Smith Row", self.top)
        self.assertNotIn("Smith Barbell Row", self.top)
        self.assertEqual(len(self.payload["strength_trends"]["Calf Extensions"]), 2)
        self.assertEqual(len(self.payload["strength_trends"]["Smith Row"]), 2)

    def test_pushdowns_merge_and_names_kept(self):
        self.assertIn("Tricep Pushdowns", self.top)
        self.assertNotIn("Tricep Pushdown", self.top)
        for name in ("Smith Flat Bench", "Barbell Flat Bench Press", "Barbell Shrugs"):
            self.assertIn(name, self.top)
        for bad in ("Smith Flat Press", "Smith Bench"):
            self.assertNotIn(bad, self.top)

    def test_main_lifts_pinned_first(self):
        mains = list(GOALS["main_lifts"])
        self.assertEqual(self.top[: len(mains)], mains)
        self.assertEqual(self.payload["main_lifts"], mains)
        self.assertNotIn("RDLs", self.top)

    def test_goals_lift_aliases_payload_unchanged(self):
        self.assertEqual(self.payload["lift_aliases"], GOALS.get("lift_aliases") or {})

    def test_stored_logs_not_rewritten(self):
        names = [e["name"] for s in self.payload["sessions"] for e in s["exercises"]]
        self.assertIn("Calf Raises", names)
        self.assertIn("Smith Barbell Row", names)
        self.assertIn("Tricep Pushdown", names)
        self.assertEqual([e.name for e in SESSIONS[6].exercises], ["Calf Raises", "RDLs"])

    def test_alias_table_keeps_trend_groups_and_mains(self):
        table = catalog_lift_aliases(CATALOG, GOALS["main_lifts"])
        self.assertEqual(table.get("calf raises"), "Calf Extensions")
        self.assertEqual(table.get("smith barbell row"), "Smith Row")
        self.assertEqual(table.get("smith flat bench press"), "Smith Flat Bench")
        self.assertNotIn("tricep pushdowns (rope)", table)  # builtin trend group wins
        for main in GOALS["main_lifts"]:
            self.assertNotIn(main.lower(), table)
        self.assertNotIn("smith flat press", table)
        self.assertEqual(catalog_lift_aliases(None), {})

    def test_catalog_not_flipped(self):
        by_id = {e["id"]: e for e in CATALOG["exercises"]}
        for eid in ("barbell-flat-bench", "smith-row", "tricep-pushdowns"):
            self.assertFalse(by_id[eid]["available"], eid)
        self.assertTrue(by_id["smith-flat-bench"]["available"])
        self.assertEqual(by_id["smith-flat-bench"]["session_types"], ["push"])
        self.assertFalse(any(e["name"] == "Smith Flat Press" for e in CATALOG["exercises"]))


class LogPickerNode(unittest.TestCase):
    def test_union_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node missing")
        proc = subprocess.run(
            [node, str(ROOT / "tests" / "log_picker_history_union.js")],
            cwd=str(ROOT), text=True, capture_output=True, check=False, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok log-picker-history-union", proc.stdout)


if __name__ == "__main__":
    unittest.main()
