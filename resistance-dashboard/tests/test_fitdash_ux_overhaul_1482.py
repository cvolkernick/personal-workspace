"""FitDash UX overhaul (#1482) acceptance tests."""

from __future__ import annotations

import unittest
from pathlib import Path

from rt_dashboard.catalog_guard import guard_plan
from rt_dashboard.muscle_sets import build_muscle_set_report
from rt_dashboard.nutrition_planner import normalize_prior_targets, normalize_targets
from rt_dashboard.nutrition_store import _with_prior_targets
from rt_dashboard.rx_format import catalog_unit_hint

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
APP = (ROOT / "static" / "app.js").read_text(encoding="utf-8")


class TestTargetPriorPersistence1482(unittest.TestCase):
    def test_with_prior_targets_records_shift(self):
        prev = {
            "calories": 2400,
            "protein_g": 190,
            "carbs_g": 240,
            "fat_g": 75,
            "phase": "maintain",
            "applied_at": "2026-12-01T12:00:00Z",
        }
        incoming = {
            "calories": 2650,
            "protein_g": 200,
            "carbs_g": 280,
            "fat_g": 81,
            "phase": "slow_bulk",
        }
        out = _with_prior_targets(prev, incoming, "2026-12-14T15:00:00Z")
        self.assertIn("prior_targets", out)
        prior = out["prior_targets"]
        self.assertEqual(prior["calories"], 2400.0)
        self.assertEqual(prior["protein_g"], 190.0)
        self.assertEqual(prior["carbs_g"], 240.0)
        self.assertEqual(prior["fat_g"], 75.0)
        self.assertEqual(prior["phase"], "maintain")
        self.assertEqual(prior["changed_at"], "2026-12-14T15:00:00Z")
        self.assertEqual(prior["updated_at"], "2026-12-01T12:00:00Z")

    def test_with_prior_targets_preserves_prior_on_noop_save(self):
        prev = {
            "calories": 2650,
            "protein_g": 200,
            "carbs_g": 280,
            "fat_g": 81,
            "phase": "slow_bulk",
            "prior_targets": {
                "calories": 2400.0,
                "protein_g": 190.0,
                "carbs_g": 240.0,
                "fat_g": 75.0,
                "phase": "maintain",
                "changed_at": "2026-12-14T15:00:00Z",
            },
        }
        same = {
            "calories": 2650,
            "protein_g": 200,
            "carbs_g": 280,
            "fat_g": 81,
            "phase": "slow_bulk",
            "notes": "updated note only",
        }
        out = _with_prior_targets(prev, same, "2026-12-20T10:00:00Z")
        self.assertEqual(out["prior_targets"]["calories"], 2400.0)
        self.assertEqual(out["prior_targets"]["changed_at"], "2026-12-14T15:00:00Z")

    def test_normalize_targets_preserves_prior_targets_additively(self):
        fresh = normalize_targets({"calories": 2500, "protein_g": 190, "carbs_g": 250, "fat_g": 75})
        self.assertNotIn("prior_targets", fresh)
        with_prior = normalize_targets({
            "calories": 2650,
            "protein_g": 200,
            "carbs_g": 280,
            "fat_g": 81,
            "prior_targets": {"calories": 2400, "protein_g": 190, "carbs_g": 240, "fat_g": 75, "changed_at": "2026-12-14T15:00:00Z"},
        })
        self.assertEqual(with_prior["prior_targets"]["calories"], 2400.0)
        self.assertIsNone(normalize_prior_targets({"not": "valid"}))


class TestCatalogUnitHintAndUnlogged1482(unittest.TestCase):
    def test_catalog_unit_hints(self):
        self.assertEqual(catalog_unit_hint({"name": "DB Flat Press", "equipment": ["dumbbells", "bench"]}), "lbs per dumbbell")
        self.assertEqual(catalog_unit_hint({"name": "Smith Flat Bench", "equipment": ["smith"]}), "lbs (plates + bar)")
        self.assertEqual(catalog_unit_hint({"name": "Leg Press", "equipment": ["plate_loaded"]}), "lbs (plates loaded)")
        self.assertEqual(catalog_unit_hint({"name": "Lat Pulldown", "equipment": ["cable"]}), "lbs (pin stack)")
        self.assertEqual(catalog_unit_hint({"name": "Assisted Pull-Up", "equipment": ["assisted_bodyweight"]}), "lbs counterbalance")
        self.assertEqual(catalog_unit_hint({"name": "Barbell Row", "equipment": ["barbell"]}), "lbs total (bar + plates)")
        self.assertEqual(catalog_unit_hint({"name": "Hanging Leg Raise", "equipment": ["bodyweight"]}), "lbs added (or BW)")

    def test_unlogged_starting_load_false_never_invents_weight(self):
        cat = {
            "exercises": [{
                "id": "db-curl",
                "name": "DB Curl",
                "equipment": ["dumbbells"],
                "primary_muscles": ["biceps"],
                "starting_load": False,
                "available": True,
            }]
        }
        plan = {
            "session_type": "pull",
            "exercises": [{"id": "db-curl", "name": "DB Curl", "sets": 3, "reps": 10}],
        }
        guarded = guard_plan(plan, cat, sessions=[])
        row = guarded["exercises"][0]
        self.assertIsNone(row["weight_lbs"])
        self.assertEqual(row["load_source"], "unlogged")
        self.assertEqual(row["weight_unit_hint"], "lbs per dumbbell")


class TestMuscleSetsWeekWindow1482(unittest.TestCase):
    def test_report_includes_additive_body_map_week(self):
        payload = {"sessions": [], "workout_store": {"catalog": {"exercises": []}, "goals": {}}}
        report = build_muscle_set_report(payload, as_of="2026-12-21")
        self.assertIn("body_map", report)
        self.assertIn("body_map_week", report)
        self.assertEqual(len(report["body_map"]), len(report["body_map_week"]))


class TestTrends13CardsAndToday8Sections1482(unittest.TestCase):
    def test_all_13_trends_cards_grouped_zero_orphan(self):
        g_train = HTML.find('id="trends-group-training"')
        g_body = HTML.find('id="trends-group-body-energy"')
        g_rec = HTML.find('id="trends-group-recovery-activity"')
        self.assertGreater(g_train, -1)
        self.assertLess(g_train, g_body)
        self.assertLess(g_body, g_rec)

        for marker in ('id="guardrail-monitor"', 'id="chart-volume"', 'id="chart-strength"', 'id="muscle-sets-card"'):
            pos = HTML.find(marker)
            self.assertTrue(g_train < pos < g_body, f"{marker} not in Training group")

        for marker in ('id="chart-weight"', 'id="calories-intake-card"', 'id="energy-scale-card"', 'id="macro-split-card"'):
            pos = HTML.find(marker)
            self.assertTrue(g_body < pos < g_rec, f"{marker} not in Body & Energy group")

        for marker in ('id="sleep-trend-card"', 'id="hydration-card"', 'id="steps-trend-card"', 'id="azm-trend-card"', 'id="rhr-trend-card"'):
            pos = HTML.find(marker)
            self.assertGreater(pos, g_rec, f"{marker} not in Recovery & Activity group")

    def test_today_8_sections_and_target_badge_present(self):
        for marker in (
            'id="today-hub"',
            'id="today-target-shift-badge"',
            'id="today-actions"',
            'id="recovery-card"',
            'id="sleep-battery-panel"',
            'id="training-days-slot"',
            'id="hydration-pacing-section"',
            'id="calorie-pacing-section"',
            'id="calorie-delta-section"',
            'id="nutrition-stats"',
            'id="today-so-far-card"',
            'id="meal-plan-card"',
            'id="log-card"',
        ):
            self.assertIn(marker, HTML, f"Missing Today/Log section: {marker}")

    def test_muscle_window_and_zero_set_toggle_markup(self):
        self.assertIn('data-muscle-window="rolling7d"', HTML)
        self.assertIn('data-muscle-window="week"', HTML)
        self.assertIn('id="muscle-sets-zero-bar"', HTML)
        self.assertIn("zero-set muscles", APP)
        self.assertIn("renderTargetShiftBadge", APP)
        self.assertIn("data-inline-start-weight", APP)
        self.assertIn("Derived from remaining macros", APP)


if __name__ == "__main__":
    unittest.main()
