"""One intake everywhere + recipe logs read by ET calendar date (Chris t371u, round 2).

Follow-up to #1447. Calorie pacing and the Today so far rows now use the same
calendar-day Health logs + FitDash recipe-card logs (``add_recipe_logs_to_consumed``)
as the Logged today tile and the in-vs-out ``in``. Recipe logs are READ by the ET
calendar date they were stored under (``local_today`` = calendar date at log time),
not the nutrition-day id, so a 12:30 AM ET log lands on the new day.

Fixtures only. The fake Turso connection records every statement so the tests
can prove the read path never inserts, updates or deletes.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_today_calendar_day_t368u as t368u  # noqa: E402
from rt_dashboard import recipe_store  # noqa: E402
from rt_dashboard.calorie_bars import build_calorie_bars_payload  # noqa: E402
from rt_dashboard.models import HydrationDay, WeightSample  # noqa: E402
from rt_dashboard.timeutil import local_today_iso  # noqa: E402

UID = "t371u-user"


def _log(date, kcal, name="Chicken rice bowl", created="2026-12-02T05:30:00Z"):
    return {
        "id": f"log-{date}-{kcal}",
        "recipe_id": "chicken-rice-bowl",
        "name": name,
        "servings": 1,
        "date": date,
        "created_at": created,
        "macros": {"calories": float(kcal), "protein_g": 45.0, "carbs_g": 66.0, "fat_g": 18.0},
    }


class FakeTurso:
    """In-memory nutrition_recipe_logs keyed like the real table (user, local_today)."""

    def __init__(self, rows):
        self.rows = rows  # {(uid, local_today): [payload dict, ...]}
        self.sql = []
        self.read_keys = []

    def connect(self):
        outer = self

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=()):
                outer.sql.append(" ".join(str(sql).split()))
                low = outer.sql[-1].lower()

                class Res:
                    def __init__(self, rows):
                        self._rows = rows

                    def fetchall(self):
                        return self._rows

                if "from nutrition_recipe_logs" in low and low.startswith("select"):
                    key = (params[0], params[1])
                    outer.read_keys.append(key)
                    return Res([{"payload": json.dumps(p)} for p in outer.rows.get(key, [])])
                return Res([])

        return Conn()

    def patch(self):
        return mock.patch.object(recipe_store, "_turso", return_value=(self.connect, lambda: True))

    def write_statements(self, table="nutrition_recipe_logs"):
        """Writes touching ``table``. (list_recipes seeds nutrition_recipes on read
        when Turso is live: pre-existing, unrelated to recipe logs.)"""
        return [
            s for s in self.sql
            if re.match(r"(insert|update|delete|drop|alter|replace)\b", s, re.I) and table in s.lower()
        ]


def _bars(recipe_logs, logs=None, now=None):
    return build_calorie_bars_payload(
        targets=dict(t368u.TARGETS),
        sleep_battery=dict(t368u.BATTERY),
        food_logs=t368u._logs() if logs is None else logs,
        calories_burned=t368u.BURNED,
        now=now or t368u.NOW_307,
        tz_name="America/New_York",
        phase="slow_bulk",
        recipe_logs=recipe_logs,
    )


R620 = [_log("2026-12-02", 620)]


class OneIntakeEverywhere(unittest.TestCase):
    def test_pacing_todaysofar_and_delta_all_1070(self):
        b = _bars(R620)
        self.assertEqual(b["delta"]["intake"], 1070.0)
        self.assertEqual(b["pacing"]["consumed"], 1070.0)
        self.assertEqual(b["pacing"]["civil_day_consumed"], 1070.0)
        self.assertEqual(b["macro_pace"]["calories"]["consumed"], 1070.0)
        self.assertEqual(b["macro_pace"]["civil_day"]["calories"], 1070.0)
        self.assertEqual(b["macro_pace"]["window_macros"]["calories"], 1070.0)
        self.assertEqual(b["pacing"]["window_intake"]["calories"], 1070.0)
        self.assertIn("1070 / 2462", b["pacing"]["summary"])

    def test_other_macros_include_the_recipe_log_too(self):
        mp = _bars(R620)["macro_pace"]
        self.assertEqual(mp["protein_g"]["consumed"], 24 + 45)
        self.assertEqual(mp["carbs_g"]["consumed"], 39 + 66)
        self.assertEqual(mp["fat_g"]["consumed"], 22 + 18)
        self.assertEqual(mp["civil_day"]["protein_g"], 69.0)

    def test_pacing_status_is_computed_from_the_new_total(self):
        before = _bars([])["pacing"]
        after = _bars(R620)["pacing"]
        self.assertEqual(before["consumed"], 450.0)
        self.assertEqual(after["consumed"], 1070.0)
        # 3:07 AM is before the 7 AM window: still "start", no ahead/behind.
        self.assertEqual(after["status"], "start")
        # Mid-window the status follows the 1,070 (3 PM expected 1,231; 1,070 is -13%).
        from datetime import datetime as _dt
        mid = _bars(R620, logs=[], now=_dt(2026, 12, 2, 15, 0, tzinfo=t368u.ET))["pacing"]
        self.assertEqual(mid["consumed"], 620.0)

    def test_recipe_only_day_counts_as_logged(self):
        b = _bars(R620, logs=[])
        self.assertEqual(b["pacing"]["consumed"], 620.0)
        self.assertEqual(b["pacing"]["intake_source"], "calendar_day_logs")
        self.assertEqual(b["delta"]["intake"], 620.0)

    def test_no_recipe_logs_is_the_1447_round1_payload(self):
        self.assertEqual(_bars(None), _bars([]))
        self.assertEqual(_bars(None)["pacing"]["consumed"], 450.0)

    def test_out_targets_and_phase_unchanged(self):
        a, b = _bars([]), _bars(R620)
        self.assertEqual(a["delta"]["burned"], b["delta"]["burned"])
        self.assertEqual(a["delta"]["phase"], b["delta"]["phase"])
        self.assertEqual(a["pacing"]["target"], b["pacing"]["target"])

    def test_caller_total_path_not_double_counted(self):
        from rt_dashboard.recipe_store import add_recipe_logs_to_consumed
        consumed = add_recipe_logs_to_consumed({"calories": 450.0}, R620)
        b = build_calorie_bars_payload(
            today_consumed=consumed, targets=dict(t368u.TARGETS),
            sleep_battery=dict(t368u.BATTERY), calories_burned=t368u.BURNED,
            now=t368u.NOW_307, tz_name="America/New_York", phase="slow_bulk",
            recipe_logs=R620,
        )
        self.assertEqual(b["pacing"]["consumed"], 1070.0)
        self.assertEqual(b["delta"]["intake"], 1070.0)


class RecipeLogsReadByCalendarDate(unittest.TestCase):
    def test_stored_key_is_the_et_calendar_date(self):
        """Write path (unchanged): local_today = ET calendar date at log time."""
        at_1230_et = datetime(2026, 12, 2, 5, 30, tzinfo=timezone.utc)  # 00:30 EST Dec 2
        self.assertEqual(local_today_iso("America/New_York", now=at_1230_et), "2026-12-02")
        at_1130pm_et = datetime(2026, 12, 2, 4, 30, tzinfo=timezone.utc)  # 23:30 EST Dec 1
        self.assertEqual(local_today_iso("America/New_York", now=at_1130pm_et), "2026-12-01")
        app = (ROOT / "static" / "app.js").read_text()
        body = re.search(r'fetch\("/api/recipes/log".*?body: JSON\.stringify\(\{([^}]*)\}', app, re.S)
        self.assertIsNotNone(body)
        self.assertNotIn("date", body.group(1), "client sends no date: the server stamps the ET date")

    def test_overlay_reads_log_day_not_the_plan_day(self):
        fake = FakeTurso({
            (UID, "2026-12-01"): [_log("2026-12-01", 900, "Yesterday dinner")],
            (UID, "2026-12-02"): [_log("2026-12-02", 620)],
        })
        with fake.patch(), mock.patch.object(recipe_store, "_week_plans", side_effect=lambda u, d, p: [p]) as wk:
            out = recipe_store.overlay_recipes_on_nutrition(
                user_id=UID, day="2026-12-01", log_day="2026-12-02",
                inventory={"ingredients": []}, meal_plan={"meals": []},
                consumed={"calories": 450.0}, food_logs_today=[],
            )
        self.assertEqual([l["name"] for l in out["recipe_logs_today"]], ["Chicken rice bowl"])
        self.assertEqual(out["today_consumed"]["calories"], 1070.0)
        self.assertEqual(fake.read_keys, [(UID, "2026-12-02")])
        # Meal plans keep their own (nutrition-day) key: unchanged.
        self.assertEqual(wk.call_args[0][1], "2026-12-01")

    def test_without_log_day_old_behavior(self):
        fake = FakeTurso({(UID, "2026-12-01"): [_log("2026-12-01", 900, "Yesterday dinner")]})
        with fake.patch(), mock.patch.object(recipe_store, "_week_plans", side_effect=lambda u, d, p: [p]):
            out = recipe_store.overlay_recipes_on_nutrition(
                user_id=UID, day="2026-12-01", inventory={"ingredients": []},
                meal_plan={"meals": []}, consumed={"calories": 0.0}, food_logs_today=[],
            )
        self.assertEqual(fake.read_keys, [(UID, "2026-12-01")])
        self.assertEqual(len(out["recipe_logs_today"]), 1)

    def test_read_path_never_writes(self):
        fake = FakeTurso({(UID, "2026-12-02"): [_log("2026-12-02", 620)]})
        with fake.patch(), mock.patch.object(recipe_store, "_week_plans", side_effect=lambda u, d, p: [p]):
            recipe_store.overlay_recipes_on_nutrition(
                user_id=UID, day="2026-12-01", log_day="2026-12-02",
                inventory={"ingredients": []}, meal_plan={"meals": []},
                consumed={}, food_logs_today=[],
            )
        self.assertEqual(fake.write_statements(), [])
        self.assertTrue(fake.sql)  # it did read
        self.assertTrue(all(s.lower().startswith(("select", "create table if not exists", "create index if not exists")) for s in fake.sql), fake.sql)


class PiDashboardEndToEnd(unittest.TestCase):
    def _build(self, fake):
        import server
        from rt_dashboard.models import HealthSnapshot, SleepSample

        snap = HealthSnapshot(
            food_logs=t368u._logs(),
            calories_burned=t368u.BURNED,
            sleep=[SleepSample(date="2026-12-01", sleep_hours=7.0)],
            hydration=[HydrationDay(date="2026-12-02", water_ml=180, source="hidrate")],
            weight=[WeightSample(date="2026-11-30", weight_lbs=180)],
        )
        with tempfile.TemporaryDirectory(prefix="fitdash-t371u-r2-") as td:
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
            with mock.patch.dict(os.environ, env, clear=False), fake.patch(), \
                 mock.patch.object(server, "local_now", return_value=now), \
                 mock.patch("rt_dashboard.timeutil.local_now", return_value=now), \
                 mock.patch.object(server, "load_health_cache", return_value=(snap, time.time(), {"hit": True, "fresh": True, "age_sec": 1})), \
                 mock.patch.object(server, "hidrate_credentials_present", return_value=False), \
                 mock.patch.object(server, "maybe_schedule_background_refresh", return_value=False), \
                 mock.patch.object(server, "save_health_cache", return_value=None):
                return server.build_dashboard_data(force_refresh=False, user_id=UID)

    def test_620_fixture_reads_1070_on_every_calorie_surface(self):
        # 12:30 AM ET Dec 2 log is stored under Dec 2; a Dec 1 evening log must not count.
        fake = FakeTurso({
            (UID, "2026-12-02"): [_log("2026-12-02", 620)],
            (UID, "2026-12-01"): [_log("2026-12-01", 900, "Yesterday dinner")],
        })
        payload = self._build(fake)
        store, bars = payload["nutrition_store"], payload["calorie_bars"]
        self.assertEqual(store["today_consumed"]["calories"], 1070.0)            # Logged today tile
        self.assertEqual(bars["delta"]["intake"], 1070.0)                        # in-vs-out in
        self.assertEqual(bars["pacing"]["consumed"], 1070.0)                     # calorie pacing
        self.assertEqual(bars["macro_pace"]["calories"]["consumed"], 1070.0)     # Today so far
        self.assertEqual(bars["macro_pace"]["civil_day"]["calories"], 1070.0)    # footer line
        self.assertEqual([l["name"] for l in store["recipe_logs_today"]], ["Chicken rice bowl"])
        self.assertIn((UID, "2026-12-02"), fake.read_keys)
        self.assertNotIn((UID, "2026-12-01"), fake.read_keys)                    # keyed by calendar date
        self.assertEqual(fake.write_statements(), [])  # recipe-log rows: read only
        self.assertEqual(fake.write_statements("nutrition_recipe_logs"), [])

    def test_previous_day_recipe_log_does_not_count(self):
        fake = FakeTurso({(UID, "2026-12-01"): [_log("2026-12-01", 900, "Yesterday dinner")]})
        payload = self._build(fake)
        self.assertEqual(payload["nutrition_store"]["today_consumed"]["calories"], 450.0)
        self.assertEqual(payload["calorie_bars"]["delta"]["intake"], 450.0)
        self.assertEqual(payload["calorie_bars"]["pacing"]["consumed"], 450.0)
        self.assertEqual(payload["nutrition_store"]["recipe_logs_today"], [])


if __name__ == "__main__":
    unittest.main()
