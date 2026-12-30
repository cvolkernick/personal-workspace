"""#1444: custom smith-barbell-row resolves to catalog smith-row without writes."""

import json
import shutil
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path

from rt_dashboard.analytics import dashboard_payload
from rt_dashboard.custom_movements import merge_custom_universe
from rt_dashboard.library_store import apply_library_overlay
from rt_dashboard.models import ExerciseEntry, Session, SetEntry
from rt_dashboard.workout_planner import (
    _canonical_exercise_id,
    generate_workout_plan,
    last_performance,
)

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["smith-row", "Smith Row", "smith-barbell-row", "Smith Barbell Row"]

JS = r"""
const fs = require("fs");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const src = fs.readFileSync(input.app, "utf8");
function extractFn(name) {
  const start = src.indexOf("function " + name + "(");
  if (start < 0) throw new Error("missing function " + name);
  let depth = 0;
  for (let i = src.indexOf("{", start); i < src.length; i++) {
    if (src[i] === "{") depth++;
    if (src[i] === "}" && --depth === 0) return src.slice(start, i + 1);
  }
  throw new Error("unclosed function " + name);
}
const start = src.indexOf("const LOG_NAME_ALIASES = ");
const end = src.indexOf("const TREND_GROUP_BY_ID", start);
const order = src.indexOf("const LIBRARY_SESSION_ORDER = ");
const label = src.indexOf("const LIBRARY_GROUP_LABEL = ");
const fns = ["normExerciseName", "slugExerciseName", "catalogById", "canonicalExerciseId",
  "catalogHomeSession", "catalogLogSessions", "catalogRowForLogName", "canonicalLogPickerName",
  "historyLogLifts", "libraryLogExercises", "lastPerformanceForLog"];
const api = new Function("state",
  src.slice(start, end) + "const TREND_GROUP_BY_ID = {};\n" +
  src.slice(order, src.indexOf(";", label) + 1) + "\n" +
  fns.map(extractFn).join("\n") +
  "return { canonicalExerciseId, libraryLogExercises, lastPerformanceForLog };"
)(input.state);
console.log(JSON.stringify({
  ids: input.names.map(n => api.canonicalExerciseId(n, input.catalog)),
  picker: api.libraryLogExercises().map(x => x.name),
  last: input.names.map(n => {
    const p = api.lastPerformanceForLog(input.state.sessions, n, input.catalog);
    return p && p.date;
  }),
}));
"""


def _session(day, name, weight):
    return Session(
        date=day,
        session_type="pull",
        exercises=[ExerciseEntry(name=name, sets=[SetEntry(weight, 3, 10)])],
    )


class SmithBarbellRowAliasTests(unittest.TestCase):
    def setUp(self):
        self.catalog = json.loads((ROOT / "fitness/exercises/catalog.json").read_text())
        row = next(e for e in self.catalog["exercises"] if e["id"] == "smith-row")
        custom = deepcopy(row)
        custom.pop("aliases", None)
        custom.update(id="smith-barbell-row", name="Smith Barbell Row", available=True)
        self.custom = {"exercises": [custom]}
        self.unfolded = deepcopy(self.catalog)
        self.unfolded["exercises"].append(deepcopy(custom))
        self.history = [
            _session("2026-12-25", "Smith Row", 90),
            _session("2026-12-27", "Smith Barbell Row", 95),
        ]

    def test_catalog_alias_and_merge_do_not_rewrite_inputs(self):
        app_catalog = (ROOT / "fitness/exercises/catalog.json").read_bytes()
        self.assertEqual(app_catalog, (ROOT.parent / "fitness/exercises/catalog.json").read_bytes())
        row = next(e for e in self.catalog["exercises"] if e["id"] == "smith-row")
        self.assertIn("Smith Barbell Row", row["aliases"])

        before = deepcopy((self.catalog, self.custom))
        merged = merge_custom_universe(self.catalog, self.custom)
        rows = [e for e in merged["exercises"] if e["id"] in ("smith-row", "smith-barbell-row")]
        self.assertEqual([e["id"] for e in rows], ["smith-row"])
        self.assertEqual(rows[0]["name"], "Smith Row")
        self.assertTrue(rows[0]["available"])
        self.assertEqual((self.catalog, self.custom), before)

        disabled = apply_library_overlay(merged, {"disabled": ["smith-barbell-row"]})
        self.assertFalse(next(e for e in disabled["exercises"] if e["id"] == "smith-row")["available"])
        explicit = apply_library_overlay(
            merged, {"enabled": ["smith-barbell-row"], "disabled": ["smith-row"]}
        )
        self.assertFalse(next(e for e in explicit["exercises"] if e["id"] == "smith-row")["available"])

    def test_names_and_ids_resolve_and_history_is_shared(self):
        merged = merge_custom_universe(self.catalog, self.custom)
        before = [s.to_dict() for s in self.history]
        for catalog in (self.catalog, merged, self.unfolded):
            by_id = {e["id"]: e for e in catalog["exercises"]}
            for name in NAMES:
                with self.subTest(name=name, rows=len(catalog["exercises"])):
                    self.assertEqual(_canonical_exercise_id(name, by_id), "smith-row")
                    self.assertEqual(last_performance(self.history, name, by_id)["date"], "2026-12-27")
                    for session in self.history:
                        found = last_performance([session], name, by_id)
                        self.assertEqual(found["date"], session.date)
            payload = dashboard_payload(self.history, goals={}, catalog=merged)
            self.assertEqual(
                [p["date"] for p in payload["strength_trends"]["Smith Row"]],
                ["2026-12-25", "2026-12-27"],
            )
            self.assertEqual(
                [s["exercises"][0]["name"] for s in payload["sessions"]],
                ["Smith Row", "Smith Barbell Row"],
            )
        self.assertEqual([s.to_dict() for s in self.history], before)

        raw = [_session("2026-12-28", "smith-barbell-row", 100)]
        by_id = {e["id"]: e for e in merged["exercises"]}
        self.assertEqual(last_performance(raw, "Smith Row", by_id)["weight_lbs"], 100)

    def test_planner_lists_the_lift_once(self):
        merged = merge_custom_universe(self.catalog, self.custom)
        both = deepcopy(self.unfolded)
        next(e for e in both["exercises"] if e["id"] == "smith-row")["available"] = True
        for catalog in (merged, self.unfolded, both):
            small = deepcopy(catalog)
            small["exercises"] = [
                e for e in small["exercises"]
                if e["id"] in ("smith-row", "smith-barbell-row", "pulldowns")
            ]
            plan = generate_workout_plan(
                small, {}, self.history, recovery_score=80, session_type="pull", as_of="2026-12-29"
            )
            ids = [e["id"] for e in plan["exercises"]]
            self.assertNotIn("smith-barbell-row", ids)
            self.assertEqual(ids.count("smith-row"), 1)

    @unittest.skipUnless(shutil.which("node"), "node is required")
    def test_log_picker_resolves_and_shows_shared_history(self):
        merged = merge_custom_universe(self.catalog, self.custom)
        sessions = [
            {"date": s.date, "session_type": "pull",
             "exercises": [{"name": s.exercises[0].name,
                            "sets": [{"weight_lbs": 90, "sets": 3, "reps": 10}]}]}
            for s in self.history
        ]
        for catalog in (merged, self.unfolded):
            small = {"exercises": [
                e for e in catalog["exercises"] if e["id"] in ("smith-row", "smith-barbell-row")
            ]}
            data = {
                "app": str(ROOT / "static/app.js"),
                "catalog": small,
                "names": NAMES,
                "state": {"workout_store": {"catalog": small}, "sessions": sessions},
            }
            out = subprocess.run(
                ["node", "-e", JS], input=json.dumps(data), text=True,
                capture_output=True, check=False, timeout=30,
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            result = json.loads(out.stdout)
            self.assertEqual(result["ids"], ["smith-row"] * len(NAMES))
            self.assertEqual(result["picker"], ["Smith Row"])
            self.assertEqual(result["last"], ["2026-12-27"] * len(NAMES))
