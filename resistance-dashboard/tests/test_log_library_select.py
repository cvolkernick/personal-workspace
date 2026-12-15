"""Log workout exercise name is a library dropdown, not free text."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
SW = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")


class LogLibrarySelect(unittest.TestCase):
    def test_log_row_is_select_from_available_library(self):
        self.assertIn('<select class="ex-name" required aria-label="Exercise">', JS)
        self.assertNotIn('<input type="text" class="ex-name"', JS)
        self.assertIn("function libraryLogExercises", JS)
        self.assertIn(
            "if (!ex || !ex.available || ex.retired === true || ex.selectable === false) continue",
            JS,
        )
        self.assertIn("function fillExerciseNameSelect", JS)
        self.assertIn("function refreshExerciseNameSelects", JS)
        self.assertIn('#exercise-rows select.ex-name', JS)
        self.assertIn('session: "logged"', JS)
        self.assertIn("Not in library", JS)
        self.assertIn("fillExerciseNameSelect(card.querySelector(\".ex-name\")", JS)
        self.assertIn("No exercises in library", JS)
        self.assertIn("Select exercise", JS)
        self.assertIn("loaded && items.length === 0 && !wanted", JS)

    def test_catalog_render_refreshes_log_dropdowns(self):
        catalog = JS.split("function renderExerciseCatalog", 1)[1].split(
            "function renderLibrarySuggestions", 1
        )[0]
        self.assertIn("refreshExerciseNameSelects()", catalog)
        self.assertIn("available", catalog)

    def test_collect_still_posts_name(self):
        draft = JS.split("function manualLogDraftState", 1)[1].split(
            "function collectExercises", 1
        )[0]
        collect = JS.split("function collectExercises", 1)[1].split(
            "function destroyChart", 1
        )[0]
        self.assertIn('card.querySelector(".ex-name").value.trim()', draft)
        self.assertIn("manualLogDraftState().exercises", collect)

    def test_seed_library_has_available_names(self):
        catalog = json.loads(
            (ROOT.parent / "fitness" / "exercises" / "catalog.json").read_text(
                encoding="utf-8"
            )
        )
        names = [
            e["name"]
            for e in catalog.get("exercises") or []
            if isinstance(e, dict) and e.get("available") and e.get("name")
        ]
        off = [
            e["name"]
            for e in catalog.get("exercises") or []
            if isinstance(e, dict) and not e.get("available") and e.get("name")
        ]
        self.assertIn("DB Flat Press", names)
        self.assertIn("Smith Flat Bench", names)
        self.assertIn("Smith Incline Bench", names)
        self.assertNotIn("Smith Bench", names)
        self.assertIn("Seated Leg Curls", names)
        self.assertIn("Lying Leg Curl", names)
        self.assertIn("Calf Extensions", names)
        self.assertIn("DB Calf Raises", names)
        self.assertNotIn("Smith Flat Press", names + off)
        self.assertTrue(off, "catalog should keep some movements off-library")
        self.assertNotIn("DB Floor Press", names)
        self.assertGreaterEqual(len(names), 5)

    def test_calf_raises_canonicalizes_to_calf_extensions(self):
        """Old spelling is recognized and shown as the catalog name (2026-11-30)."""
        import re
        import sys

        sys.path.insert(0, str(ROOT))
        from rt_dashboard.workout_planner import NAME_ALIASES

        catalog = json.loads(
            (ROOT.parent / "fitness" / "exercises" / "catalog.json").read_text(
                encoding="utf-8"
            )
        )
        by_id = {e["id"]: e for e in catalog["exercises"] if isinstance(e, dict)}
        self.assertEqual(NAME_ALIASES["calf raises"], "calf-raises")
        self.assertEqual(by_id["calf-raises"]["name"], "Calf Extensions")
        block = JS.split("const LOG_NAME_ALIASES = {", 1)[1].split("};", 1)[0]
        js_aliases = dict(re.findall(r'"([^"]+)": "([^"]+)"', block))
        self.assertEqual(js_aliases.get("calf raises"), "calf-raises")
        # JS log aliases mirror workout_planner.NAME_ALIASES exactly.
        self.assertEqual(js_aliases, NAME_ALIASES)
        for alias, cid in (
            ("smith barbell row", "smith-row"),
            ("barbell flat bench press", "barbell-flat-bench"),
            ("barbell shrugs", "barbell-shrugs"),
            ("tricep pushdown", "tricep-pushdowns"),
            ("smith flat bench", "smith-flat-bench"),
        ):
            self.assertEqual(js_aliases.get(alias), cid, alias)
            self.assertIn(cid, by_id)
        self.assertNotIn("smith flat press", js_aliases)
        picker = JS.split("function fillExerciseNameSelect", 1)[1].split(
            "function refreshExerciseNameSelects", 1
        )[0]
        self.assertIn("canonicalLogPickerName(", picker)

    def test_picker_unions_history_without_flipping_available(self):
        lib = JS.split("function libraryLogExercises", 1)[1].split(
            "function fillExerciseNameSelect", 1
        )[0]
        self.assertIn("historyLogLifts(state)", lib)
        self.assertIn("catalogRowForLogName(lift.name, catalog)", lib)
        self.assertIn("catalogLogSessions(ex.session_types)", lib)
        self.assertNotIn("available = true", lib)
        self.assertNotIn(".available=", lib.replace(" ", ""))

    def test_help_copy_points_at_library(self):
        log = HTML[HTML.find('id="log-card"') : HTML.find('id="history-card"')]
        self.assertIn("exercise library", log)
        self.assertIn("More → Exercise library", log)
        self.assertIn("Log cannot take a typed name", log)
        self.assertNotIn("Add a movement there if it is missing", log)
        self.assertNotIn("e.g. DB Flat Press", log)

    def test_cache_bumped(self):
        self.assertIn('const CACHE = "fitdash-shell-v191"', SW)
        self.assertNotIn("fitdash-shell-v113", SW)
        self.assertNotIn("fitdash-shell-v100", SW)
        self.assertNotIn("fitdash-shell-v98", SW)
        self.assertNotIn("fitdash-shell-v96", SW)
        self.assertNotIn("fitdash-shell-v90", SW)
        self.assertNotIn("fitdash-shell-v89", SW)
        self.assertNotIn("fitdash-shell-v88", SW)
        self.assertNotIn("fitdash-shell-v87", SW)
        self.assertNotIn("/app.js?v=hsa-834-1", SW)
        self.assertIn("/app.js?v=retire-cable-crunch-1", HTML)
        self.assertIn("/app.js?v=retire-cable-crunch-1", SW)
        self.assertNotIn("/app.js?v=rhr-trend-906-1", HTML)
        self.assertNotIn("/app.js?v=rhr-trend-906-1", SW)
        self.assertNotIn("/app.js?v=recipes-dish-1", HTML)
        self.assertNotIn("/app.js?v=recipes-dish-1", SW)
        self.assertNotIn("/app.js?v=quest-gt-local-1", HTML)
        self.assertNotIn("/app.js?v=library-add-1", HTML)
        self.assertNotIn("/app.js?v=library-add-1", SW)
        self.assertNotIn("/app.js?v=restock-stock-1", HTML)
        self.assertNotIn("/app.js?v=restock-stock-1", SW)
        self.assertNotIn("/app.js?v=log-lib-select-1", HTML)
        self.assertNotIn("/app.js?v=log-lib-select-1", SW)
        self.assertNotIn("/app.js?v=ask-429-1", HTML)
        self.assertNotIn("/app.js?v=ask-429-1", SW)
        self.assertNotIn("fitdash-shell-v82", SW)
        self.assertNotIn("fitdash-shell-v81", SW)
        self.assertNotIn("fitdash-shell-v80", SW)
        self.assertNotIn("fitdash-shell-v79", SW)


if __name__ == "__main__":
    unittest.main()
