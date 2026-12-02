"""In-vs-out ``in`` counts recipe-card logs like Logged today (Chris t371u).

Follow-up to #1446 (t368u). Before this change Logged today added FitDash
recipe-card logs (``add_recipe_logs_to_consumed``) but the calories-in-vs-out
card summed Health food logs only, so a recipe log made the two differ.
Now both use the same calendar-day Health total plus the same recipe logs.
Only ``in`` (and the deficit/surplus built from it) moves. ``out``, targets and
phase do not. Fixtures only: no Turso, food or recipe rows are written.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_today_calendar_day_t368u as t368u  # noqa: E402
from rt_dashboard.calorie_bars import build_calorie_bars_payload, calorie_in_out_delta  # noqa: E402
from rt_dashboard.models import HydrationDay, WeightSample  # noqa: E402
from rt_dashboard.nutrition_day import compose_civil_today  # noqa: E402
from rt_dashboard.recipe_store import add_recipe_logs_to_consumed  # noqa: E402

RECIPE_LOG = {
    "recipe_id": "chicken-rice-bowl",
    "name": "Chicken rice bowl",
    "date": "2026-12-02",
    "servings": 1,
    "macros": {"calories": 620.0, "protein_g": 45.0, "carbs_g": 66.0, "fat_g": 18.0},
}


def _bars(recipe_logs=None, **kw):
    return build_calorie_bars_payload(
        targets=dict(t368u.TARGETS),
        sleep_battery=dict(t368u.BATTERY),
        food_logs=t368u._logs(),
        calories_burned=t368u.BURNED,
        now=t368u.NOW_307,
        tz_name="America/New_York",
        phase="slow_bulk",
        recipe_logs=recipe_logs,
        **kw,
    )


def _tile_kcal(recipe_logs):
    """The Logged today tile: calendar-day logs + recipe logs (server wiring)."""
    civil = compose_civil_today(t368u._logs(), now=t368u.NOW_307, tz_name="America/New_York")
    return add_recipe_logs_to_consumed(civil["today_consumed"], recipe_logs)["calories"]


class RecipeLogCountsInInVsOut(unittest.TestCase):
    def test_in_equals_logged_today_with_a_recipe_log(self):
        tile = _tile_kcal([RECIPE_LOG])
        self.assertEqual(tile, 1070.0)
        delta = _bars([RECIPE_LOG])["delta"]
        self.assertEqual(delta["intake"], tile)
        self.assertIn("in 1070", delta["summary"])

    def test_deficit_surplus_recomputed_from_the_new_in(self):
        before = _bars(None)["delta"]
        after = _bars([RECIPE_LOG])["delta"]
        self.assertEqual(before["intake"], 450.0)
        self.assertEqual(before["side"], "deficit")
        self.assertAlmostEqual(before["delta"], 450.0 - 575.9, places=1)
        self.assertEqual(after["side"], "surplus")
        self.assertAlmostEqual(after["delta"], 1070.0 - 575.9, places=1)
        self.assertIn("Surplus +494", after["summary"])
        want = calorie_in_out_delta(
            intake=1070.0, burned=575.9, phase="slow_bulk",
            applied_calories=t368u.TARGETS["calories"],
        )
        for key in ("delta", "side", "bar_pct", "scale_kcal", "target_delta", "drift_kcal"):
            self.assertEqual(after[key], want[key], key)

    def test_multiple_recipe_logs_sum(self):
        second = dict(RECIPE_LOG, macros={"calories": 200.5, "protein_g": 10, "carbs_g": 20, "fat_g": 5})
        self.assertEqual(_bars([RECIPE_LOG, second])["delta"]["intake"], _tile_kcal([RECIPE_LOG, second]))
        self.assertEqual(_bars([RECIPE_LOG, second])["delta"]["intake"], 1270.5)

    def test_no_recipe_logs_changes_nothing(self):
        a, b, c = _bars(None), _bars([]), build_calorie_bars_payload(
            targets=dict(t368u.TARGETS), sleep_battery=dict(t368u.BATTERY),
            food_logs=t368u._logs(), calories_burned=t368u.BURNED,
            now=t368u.NOW_307, tz_name="America/New_York", phase="slow_bulk",
        )
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        self.assertEqual(a["delta"]["intake"], 450.0)

    def test_out_targets_and_phase_unchanged(self):
        base, with_recipe = _bars(None), _bars([RECIPE_LOG])
        for key in ("burned", "phase", "target_delta", "color_source", "clock", "status"):
            self.assertEqual(base["delta"][key], with_recipe["delta"][key], key)
        self.assertEqual(with_recipe["delta"]["burned"], 575.9)
        self.assertEqual(with_recipe["delta"]["phase"], "slow_bulk")
        self.assertEqual(base["pacing"]["target"], with_recipe["pacing"]["target"])

    def test_calendar_day_boundary_untouched(self):
        # The Dec 1 waking-day meals still do not count; the 12:30 AM meal does.
        self.assertEqual(_bars(None)["delta"]["intake"], 450.0)

    def test_caller_total_path_is_not_double_counted(self):
        """No food_logs: the caller's total (already overlaid) is used as is."""
        consumed = add_recipe_logs_to_consumed({"calories": 450.0, "protein_g": 24, "carbs_g": 39, "fat_g": 22}, [RECIPE_LOG])
        bars = build_calorie_bars_payload(
            today_consumed=consumed,
            targets=dict(t368u.TARGETS),
            sleep_battery=dict(t368u.BATTERY),
            calories_burned=t368u.BURNED,
            now=t368u.NOW_307,
            tz_name="America/New_York",
            phase="slow_bulk",
            recipe_logs=[RECIPE_LOG],
        )
        self.assertEqual(bars["delta"]["intake"], 1070.0)


class PiDashboardEndToEnd(unittest.TestCase):
    """Whole dashboard build with a recipe-card log: tile == in-vs-out in."""

    def _build(self, recipe_logs):
        import server
        from rt_dashboard.models import HealthSnapshot, SleepSample

        snap = HealthSnapshot(
            food_logs=t368u._logs(),
            calories_burned=t368u.BURNED,
            sleep=[SleepSample(date="2026-12-01", sleep_hours=7.0)],
            hydration=[HydrationDay(date="2026-12-02", water_ml=180, source="hidrate")],
            weight=[WeightSample(date="2026-11-30", weight_lbs=180)],
        )
        with tempfile.TemporaryDirectory(prefix="fitdash-t371u-") as td:
            root = Path(td)
            env = {
                "FITDASH_BUILD_PARALLEL": "0",
                "FITDASH_COACH_STATE_DIR": str(root / "coach"),
                "RESISTANCE_DASHBOARD_CONFIG_DIR": str(root / "config"),
                "FITDASH_PHASE_BAROMETER_DIR": str(root / "phase"),
                "FITDASH_HSA_DIR": str(root / "hsa"),
                "FITDASH_LABS_DIR": str(root / "labs"),
                "FITDASH_DB_PATH": str(root / "workouts.sqlite3"),
                "DASHBOARD_CACHE_DIR": str(root / "cache"),
                "LOCAL_WORKSPACE_DIR": str(root / "workspace"),
                "FITDASH_QUEST_GT_SYNC": "0",
                "GITHUB_PREFER_LOCAL": "1",
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
            }
            now = t368u.NOW_307
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(server, "local_now", return_value=now), \
                 mock.patch("rt_dashboard.timeutil.local_now", return_value=now), \
                 mock.patch.object(server, "load_health_cache", return_value=(snap, time.time(), {"hit": True, "fresh": True, "age_sec": 1})), \
                 mock.patch.object(server, "hidrate_credentials_present", return_value=False), \
                 mock.patch.object(server, "maybe_schedule_background_refresh", return_value=False), \
                 mock.patch.object(server, "save_health_cache", return_value=None), \
                 mock.patch("rt_dashboard.recipe_store.list_recipe_logs", return_value=list(recipe_logs)):
                return server.build_dashboard_data(force_refresh=False, user_id="t371u-user")

    def test_recipe_card_log_counts_in_both(self):
        payload = self._build([RECIPE_LOG])
        store, bars = payload["nutrition_store"], payload["calorie_bars"]
        self.assertEqual(store["today_consumed"]["calories"], 1070.0)
        self.assertEqual(bars["delta"]["intake"], store["today_consumed"]["calories"])
        self.assertEqual(bars["delta"]["burned"], 575.9)
        self.assertAlmostEqual(bars["delta"]["delta"], 1070.0 - 575.9, places=1)
        self.assertEqual(bars["delta"]["side"], "surplus")
        self.assertEqual(len(store["recipe_logs_today"]), 1)

    def test_without_recipe_logs_is_the_1446_baseline(self):
        payload = self._build([])
        store, bars = payload["nutrition_store"], payload["calorie_bars"]
        self.assertEqual(store["today_consumed"]["calories"], 450.0)
        self.assertEqual(bars["delta"]["intake"], 450.0)
        self.assertEqual(bars["delta"]["side"], "deficit")


if __name__ == "__main__":
    unittest.main()
