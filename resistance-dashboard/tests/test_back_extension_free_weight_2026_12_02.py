"""Free-weight back extension in the Log picker (spec fitdash-back-extension-free-weight-2026-12-02).

Root cause: ``read_nutrition_file`` ignored its ``default`` and returned macro
targets (no ``exercises``) for a missing catalog, so ``workout_store.catalog``
was empty and the Log picker fell back to history only. No live log, food-log,
or Turso writes here; everything runs against temp dirs and the bundled files.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rt_dashboard.catalog_guard import resolve_catalog_id
from rt_dashboard.github_client import GitHubError, GitHubLiftClient
from rt_dashboard.library_store import apply_library_overlay
from rt_dashboard.nutrition_planner import (
    DEFAULT_TARGETS,
    default_inventory,
    normalize_targets,
)
from rt_dashboard.nutrition_store import read_nutrition_file
from rt_dashboard.workout_planner import (
    CATALOG_PATH,
    NAME_ALIASES,
    default_catalog,
    load_step_lbs,
    movement_feasible,
)
from rt_dashboard.workout_store import (
    apply_goals_volume_caps,
    load_catalog_and_goals,
    load_workspace_catalog,
)

ROOT = Path(__file__).resolve().parents[1]
APP_CATALOG = ROOT / "fitness" / "exercises" / "catalog.json"
REPO_CATALOG = ROOT.parent / "fitness" / "exercises" / "catalog.json"
ID = "back-extension-45"
NAME = "Back Extension (Free Weight)"
OLD_NAMES = (
    "45-Degree Back Extension",
    "45 Degree Back Extension",
    "Free Weight Back Extension",
    "Back Extension Freeweight",
    "45-Degree Hyperextension",
    "Hyperextension",
    "Hyperextension Bench",
)
ALIAS_KEYS = (
    "back extension (free weight)",
    "free weight back extension",
    "free-weight back extension",
    "back extension freeweight",
    "45-degree back extension",
    "45 degree back extension",
    "45-degree hyperextension",
    "45 degree hyperextension",
    "hyperextension",
    "hyperextension bench",
)


def _row(catalog: dict) -> dict:
    return next(e for e in catalog["exercises"] if e["id"] == ID)


def _offline_client(local_dir: str, prefer_local: bool) -> GitHubLiftClient:
    client = GitHubLiftClient(
        token="", local_fallback_dir=local_dir, prefer_local=prefer_local
    )
    client.get_file = mock.Mock(side_effect=GitHubError("offline"))  # no network
    return client


class CatalogFallbackNeverReturnsTargets(unittest.TestCase):
    def test_prefer_local_missing_file_returns_the_default(self):
        with tempfile.TemporaryDirectory() as d:
            data, src = read_nutrition_file(
                _offline_client(d, True), CATALOG_PATH, default_catalog()
            )
        self.assertEqual(src, "default")
        self.assertNotEqual(data, normalize_targets(DEFAULT_TARGETS))
        self.assertNotIn("protein_g", data)
        self.assertIn(ID, {e["id"] for e in data["exercises"]})

    def test_github_and_local_both_miss_returns_the_default(self):
        with tempfile.TemporaryDirectory() as d:
            data, src = read_nutrition_file(
                _offline_client(d, False), CATALOG_PATH, default_catalog()
            )
        self.assertEqual(src, "default")
        self.assertIn(ID, {e["id"] for e in data["exercises"]})

    def test_default_is_a_copy(self):
        base = default_catalog()
        with tempfile.TemporaryDirectory() as d:
            data, _ = read_nutrition_file(_offline_client(d, True), CATALOG_PATH, base)
        data["exercises"].clear()
        self.assertTrue(base["exercises"])

    def test_inventory_still_falls_back_to_the_inventory_default(self):
        with tempfile.TemporaryDirectory() as d:
            data, src = read_nutrition_file(
                _offline_client(d, True),
                "fitness/nutrition/inventory.json",
                default_inventory(),
            )
        self.assertEqual(src, "default")
        self.assertIn("ingredients", data)

    def test_load_catalog_and_goals_has_exercises_and_writes_no_files(self):
        with tempfile.TemporaryDirectory() as d:
            out = load_catalog_and_goals(_offline_client(d, True))
            src = out["sources"]["catalog"]
            self.assertIsInstance(src, dict)
            self.assertEqual(src["kind"], "bundled")
            self.assertTrue(out["catalog"]["exercises"])
            self.assertIn(ID, {e["id"] for e in out["catalog"]["exercises"]})
            # The bundled fallback is never frozen into a local catalog copy.
            self.assertFalse((Path(d) / CATALOG_PATH).exists())

    def test_targets_shaped_local_catalog_is_not_used(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / CATALOG_PATH
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps({"calories": 2200, "protein_g": 180}))
            out = load_catalog_and_goals(_offline_client(d, True))
        src = out["sources"]["catalog"]
        self.assertEqual(src["kind"], "bundled")
        self.assertIn(ID, {e["id"] for e in out["catalog"]["exercises"]})


class FreeWeightRow(unittest.TestCase):
    def test_both_catalog_copies_are_identical(self):
        self.assertEqual(APP_CATALOG.read_bytes(), REPO_CATALOG.read_bytes())

    def test_dashboard_catalog_row(self):
        catalog, _ = load_workspace_catalog()
        # Same chain the dashboard payload uses: overlay, then goal caps.
        built = apply_goals_volume_caps(
            apply_library_overlay(catalog, {"enabled": [], "disabled": []}),
            {"default_hard_sets": 2},
        )
        row = _row(built)
        self.assertEqual(row["name"], NAME)
        self.assertIs(row["available"], True)
        self.assertTrue({"pull", "legs"} <= set(row["session_types"]))
        self.assertEqual(row["load_step_lbs"], 5)
        self.assertEqual(row["equipment"], [])
        self.assertEqual(row["equipment_any"], ["dumbbells", "barbell"])
        self.assertEqual(row["rep_range"], [10, 15])
        self.assertIs(row["rep_band_locked"], True)
        self.assertIs(row["starting_load"], False)
        self.assertEqual(row["aliases"], list(OLD_NAMES))
        self.assertEqual(
            sum(1 for e in built["exercises"] if e["id"].startswith("back-extension")), 2
        )  # machine + free weight; no third id

    def test_selectorized_machine_row_stays(self):
        catalog, _ = load_workspace_catalog()
        machine = next(e for e in catalog["exercises"] if e["id"] == "back-extension")
        self.assertEqual(machine["name"], "Back Extension Machine")

    def test_step_is_five_pounds(self):
        row = _row(load_workspace_catalog()[0])
        self.assertEqual(load_step_lbs(row, 20.0), 5.0)

    def test_feasible_with_dumbbells_or_barbell_not_neither(self):
        row = _row(load_workspace_catalog()[0])

        def eq(*tags):
            return {
                "items": [
                    {"id": t, "name": t, "tag": t, "max_weight_lbs": 50} for t in tags
                ]
            }

        self.assertTrue(movement_feasible(row, eq("dumbbells")))
        self.assertTrue(movement_feasible(row, eq("barbell")))
        self.assertFalse(movement_feasible(row, eq("cable")))

    def test_name_aliases_resolve_to_the_same_id(self):
        for key in ALIAS_KEYS:
            self.assertEqual(NAME_ALIASES.get(key), ID, key)
        catalog, _ = load_workspace_catalog()
        for name in (NAME, *OLD_NAMES):
            self.assertEqual(resolve_catalog_id(name, catalog), ID, name)
        self.assertEqual(resolve_catalog_id("Back Extension Machine", catalog), "back-extension")

    def test_app_js_alias_keys_match_the_planner(self):
        src = (ROOT / "static" / "app.js").read_text()
        for key in ALIAS_KEYS:
            self.assertIn(f'"{key}": "{ID}"', src, key)


if __name__ == "__main__":
    unittest.main()
