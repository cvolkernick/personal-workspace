"""Meal-planner leftovers include recipe-card logs (Fixes #1448; Chris t371u).

Follow-up to #1447. Leftovers (``remaining_before_plan`` / ``remaining_after_plan``
and the rest-of-day meals sized to them) used the Health-only calendar-day total
(450 kcal on the fixture) while Logged today, in-vs-out and pacing read 1,070
(450 + a 620 kcal recipe-card log). The planner now adds the same recipe logs
with ``add_recipe_logs_to_consumed``.

Fixtures only. The fake Turso records every SQL statement so the tests can
prove nothing new is written.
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
import test_recipe_calendar_key_t371u_r2 as r2  # noqa: E402
from rt_dashboard import recipe_store  # noqa: E402
from rt_dashboard.models import HydrationDay, WeightSample  # noqa: E402
from rt_dashboard.nutrition_day import compose_civil_today  # noqa: E402
from rt_dashboard.nutrition_planner import generate_meal_plan  # noqa: E402

UID = r2.UID
R620 = [r2._log("2026-12-02", 620)]  # 620 kcal / 45 P / 66 C / 18 F


def _plan(recipe_logs=None, now=None, logs=None, **extra):
    now = now or t368u.NOW_307
    hl = t368u._logs() if logs is None else logs
    civil = compose_civil_today(hl, now=now)
    kw = {} if recipe_logs is None else {"recipe_logs": recipe_logs}
    kw.update(extra)
    return generate_meal_plan(
        t368u.STOCKED,
        dict(t368u.TARGETS),
        civil["today_consumed"],
        food_logs_today=civil["food_logs_today"],
        now=now,
        tz_name="America/New_York",
        sleep_battery=dict(t368u.BATTERY),
        food_logs=hl,
        **kw,
    )


class LeftoversUseRecipeLogs(unittest.TestCase):
    def test_620_recipe_log_leftovers_computed_from_1070(self):
        rem = _plan(R620)["remaining_before_plan"]
        self.assertEqual(float(rem["calories"]), 2462 - 1070)
        self.assertEqual(float(rem["protein_g"]), 170 - (24 + 45))
        self.assertEqual(float(rem["carbs_g"]), 299 - (39 + 66))
        self.assertEqual(float(rem["fat_g"]), 65 - (22 + 18))

    def test_plan_consumed_and_clock(self):
        plan = _plan(R620)
        self.assertEqual(plan["consumed"]["calories"], 1070.0)
        self.assertEqual(plan["consumed"]["protein_g"], 69.0)
        self.assertEqual(plan["nutrition_day"]["consumed_clock"], "calendar_day")

    def test_same_total_as_logged_today_tile(self):
        civil = compose_civil_today(t368u._logs(), now=t368u.NOW_307)["today_consumed"]
        tile = recipe_store.add_recipe_logs_to_consumed(civil, R620)
        rem = _plan(R620)["remaining_before_plan"]
        for k in ("calories", "protein_g", "carbs_g", "fat_g"):
            self.assertEqual(float(rem[k]), float(t368u.TARGETS[k]) - float(tile[k]), k)

    def test_remaining_after_plan_follows_the_new_remaining(self):
        a, b = _plan([]), _plan(R620)
        self.assertEqual(
            float(a["remaining_before_plan"]["calories"]) - float(b["remaining_before_plan"]["calories"]), 620.0
        )
        planned_a = sum(float(m.get("calories") or 0) for m in a.get("meals") or [])
        planned_b = sum(float(m.get("calories") or 0) for m in b.get("meals") or [])
        self.assertLessEqual(planned_b, planned_a + 1e-6)  # smaller leftovers never plan more food
        if "remaining_after_plan" in b:
            self.assertLessEqual(
                float(b["remaining_after_plan"]["calories"]), float(b["remaining_before_plan"]["calories"])
            )

    def test_recipe_only_day_counts(self):
        plan = _plan(R620, logs=[])
        self.assertEqual(float(plan["remaining_before_plan"]["calories"]), 2462 - 620)
        self.assertEqual(plan["nutrition_day"]["consumed_clock"], "calendar_day")

    def test_micros_untouched(self):
        a, b = _plan([]), _plan(R620)
        for k, v in (a["consumed"] or {}).items():
            if k not in ("calories", "protein_g", "carbs_g", "fat_g", "recipe_log_count"):
                self.assertEqual(b["consumed"].get(k), v, k)


class BaselineUnchanged(unittest.TestCase):
    def test_no_recipe_logs_is_the_1446_payload(self):
        base = _plan(None)
        again = _plan([])
        for d in (base, again):
            d.pop("generated_at", None)
        self.assertEqual(again, base)
        self.assertEqual(float(base["remaining_before_plan"]["calories"]), 2462 - 450)

    def test_caller_total_is_still_overridden_by_calendar_day_total(self):
        waking = {"calories": 2851.3, "protein_g": 196, "carbs_g": 322, "fat_g": 79}
        plan = generate_meal_plan(
            t368u.STOCKED, dict(t368u.TARGETS), waking, now=t368u.NOW_307,
            tz_name="America/New_York", sleep_battery=dict(t368u.BATTERY),
            food_logs=t368u._logs(), recipe_logs=R620,
        )
        self.assertEqual(float(plan["remaining_before_plan"]["calories"]), 2462 - 1070)

    def test_recipe_logs_not_double_counted_when_overlaid_after(self):
        # overlay() still adds the same logs to the displayed tile exactly once.
        plan_consumed = _plan(R620)["consumed"]["calories"]
        civil = compose_civil_today(t368u._logs(), now=t368u.NOW_307)["today_consumed"]
        out = recipe_store.add_recipe_logs_to_consumed(civil, R620)
        self.assertEqual(plan_consumed, out["calories"])


class OverlayPreloadedLogs(unittest.TestCase):
    def test_preloaded_logs_skip_the_second_select(self):
        fake = r2.FakeTurso({(UID, "2026-12-02"): R620})
        with fake.patch(), mock.patch.object(recipe_store, "_week_plans", side_effect=lambda u, d, p: [p]):
            out = recipe_store.overlay_recipes_on_nutrition(
                user_id=UID, day="2026-12-01", log_day="2026-12-02", recipe_logs=R620,
                inventory={"ingredients": []}, meal_plan={"meals": []},
                consumed={"calories": 450.0}, food_logs_today=[],
            )
        self.assertEqual(out["today_consumed"]["calories"], 1070.0)
        self.assertEqual(fake.read_keys, [])
        self.assertEqual(fake.write_statements(), [])

    def test_none_keeps_the_1447_read(self):
        fake = r2.FakeTurso({(UID, "2026-12-02"): R620})
        with fake.patch(), mock.patch.object(recipe_store, "_week_plans", side_effect=lambda u, d, p: [p]):
            out = recipe_store.overlay_recipes_on_nutrition(
                user_id=UID, day="2026-12-01", log_day="2026-12-02",
                inventory={"ingredients": []}, meal_plan={"meals": []},
                consumed={"calories": 450.0}, food_logs_today=[],
            )
        self.assertEqual(out["today_consumed"]["calories"], 1070.0)
        self.assertEqual(fake.read_keys, [(UID, "2026-12-02")])


class PersistedPlanKeyUnchanged(unittest.TestCase):
    """The existing last-good plan save keeps its key; only the values inside change."""

    def _resolve(self, recipe_logs):
        from datetime import datetime
        from rt_dashboard import meal_plan_store

        noon = datetime(2026, 12, 2, 12, 0, tzinfo=t368u.ET)
        plan = _plan(recipe_logs, now=noon, logs=[])
        calls = []
        with mock.patch.object(
            meal_plan_store, "save_last_good_meal_plan",
            side_effect=lambda u, d, p: calls.append((u, d, p)) or {"saved": False},
        ):
            out = meal_plan_store.resolve_dashboard_meal_plan(UID, "2026-12-02", plan, t368u.STOCKED)
        return calls, out

    def test_same_save_key_and_count_values_differ(self):
        c0, _ = self._resolve([])
        c1, _ = self._resolve(R620)
        self.assertEqual([(u, d) for u, d, _ in c0], [(u, d) for u, d, _ in c1])
        self.assertEqual(len(c1), 1)
        self.assertEqual(float(c1[0][2]["remaining_before_plan"]["calories"]), 2462 - 620)
        self.assertEqual(float(c0[0][2]["remaining_before_plan"]["calories"]), 2462)


class PiDashboardEndToEnd(unittest.TestCase):
    def _build(self, fake, spy):
        import server
        from rt_dashboard import meal_plan_store
        from rt_dashboard.models import HealthSnapshot, SleepSample

        snap = HealthSnapshot(
            food_logs=t368u._logs(),
            calories_burned=t368u.BURNED,
            sleep=[SleepSample(date="2026-12-01", sleep_hours=7.0)],
            hydration=[HydrationDay(date="2026-12-02", water_ml=180, source="hidrate")],
            weight=[WeightSample(date="2026-11-30", weight_lbs=180)],
        )
        real_save = meal_plan_store.save_last_good_meal_plan
        with tempfile.TemporaryDirectory(prefix="fitdash-t371u-1448-") as td:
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

            def save_spy(uid, day, plan, *a, **k):
                spy.append((uid, day))
                return None  # the spy swallows the save: no write at all in tests

            with mock.patch.dict(os.environ, env, clear=False), fake.patch(), \
                 mock.patch.object(meal_plan_store, "save_last_good_meal_plan", side_effect=save_spy), \
                 mock.patch.object(server, "local_now", return_value=now), \
                 mock.patch("rt_dashboard.timeutil.local_now", return_value=now), \
                 mock.patch.object(server, "load_health_cache", return_value=(snap, time.time(), {"hit": True, "fresh": True, "age_sec": 1})), \
                 mock.patch.object(server, "hidrate_credentials_present", return_value=False), \
                 mock.patch.object(server, "maybe_schedule_background_refresh", return_value=False), \
                 mock.patch.object(server, "save_health_cache", return_value=None):
                return server.build_dashboard_data(force_refresh=False, user_id=UID)

    def test_620_fixture_leftovers_from_1070_everywhere(self):
        fake = r2.FakeTurso({
            (UID, "2026-12-02"): R620,
            (UID, "2026-12-01"): [r2._log("2026-12-01", 900, "Yesterday dinner")],
        })
        spy = []
        payload = self._build(fake, spy)
        store, bars = payload["nutrition_store"], payload["calorie_bars"]
        tgt = float((store.get("targets") or {}).get("calories") or 0)
        self.assertGreater(tgt, 0)
        plan = store["meal_plan"] or {}
        rem = plan.get("remaining_before_plan") or {}
        self.assertTrue(rem, "planner published remaining_before_plan")
        # Same 1,070 on every surface, leftovers included.
        self.assertEqual(store["today_consumed"]["calories"], 1070.0)
        self.assertEqual(bars["delta"]["intake"], 1070.0)
        self.assertEqual(bars["pacing"]["consumed"], 1070.0)
        self.assertAlmostEqual(float(rem["calories"]), tgt - 1070, places=0)
        self.assertAlmostEqual(float(rem["protein_g"]), float(store["targets"]["protein_g"]) - 69, places=0)
        self.assertEqual(plan["consumed"]["calories"], 1070.0)
        # Recipe logs read by calendar date, once, never written.
        self.assertEqual(fake.read_keys.count((UID, "2026-12-02")), 1)
        self.assertNotIn((UID, "2026-12-01"), fake.read_keys)
        self.assertEqual(fake.write_statements(), [])
        # No extra plan save versus a day with no recipe logs (same cadence).
        spy0 = []
        self._build(r2.FakeTurso({}), spy0)
        self.assertEqual(len(spy), len(spy0))

    def test_without_recipe_logs_leftovers_stay_450(self):
        fake = r2.FakeTurso({})
        payload = self._build(fake, [])
        store = payload["nutrition_store"]
        tgt = float(store["targets"]["calories"])
        self.assertAlmostEqual(float(store["meal_plan"]["remaining_before_plan"]["calories"]), tgt - 450, places=0)
        self.assertEqual(store["today_consumed"]["calories"], 450.0)


if __name__ == "__main__":
    unittest.main()
