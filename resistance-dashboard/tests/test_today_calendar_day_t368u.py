"""Today cards run on the ET calendar day (approved 2026-12-02, Chris t368u).

Spec: /workspace/specs/fitdash-today-calendar-day-revert-2026-12-02.md §4.
Fixture = the 3:07 AM ET Dec 2 screen: calendar day 450 kcal / 24 P / 39 C /
22 F, out 575.9, while the waking day (wake Dec 1 11:24 AM, bed ~1:24 AM)
held 2,851.3 kcal. Every Today card must show 450 — the in-vs-out "in".
Pace runs on a fixed 7:00 AM–11:00 PM ET window and ignores last_wake_at.
Fixtures only: no live food, sip, target or phase rows are written.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard.calorie_bars import (  # noqa: E402
    build_calorie_bars_payload,
    calendar_day_pace_window,
)
from rt_dashboard.hydration_bars import build_hydration_bars_payload  # noqa: E402
from rt_dashboard.models import (  # noqa: E402
    CaloriesBurnedDay,
    FoodLogEntry,
    HydrationDay,
    WeightSample,
)
from rt_dashboard.nutrition_day import compose_civil_today  # noqa: E402
from rt_dashboard.nutrition_planner import generate_meal_plan  # noqa: E402

ET = ZoneInfo("America/New_York")
NOW_307 = datetime(2026, 12, 2, 3, 7, tzinfo=ET)
TARGETS = {
    "calories": 2462,
    "protein_g": 170,
    "carbs_g": 299,
    "fat_g": 65,
    "fiber_g": 35,
    "sugar_g": 50,
    "sodium_mg": 2300,
}
WAKE = datetime(2026, 12, 1, 11, 24, tzinfo=ET)
BED = datetime(2026, 12, 2, 1, 24, tzinfo=ET)
BATTERY = {
    "last_wake_at": WAKE.isoformat(),
    "empty_at": BED.isoformat(),
    "awake_budget_hours": 14,
}
STOCKED = {
    "ingredients": [
        {"id": "chicken", "name": "Chicken breast", "status": "in", "calories": 165,
         "protein_g": 31, "carbs_g": 0, "fat_g": 3.6, "serving_g": 100},
        {"id": "rice", "name": "White rice", "status": "in", "calories": 130,
         "protein_g": 2.7, "carbs_g": 28, "fat_g": 0.3, "serving_g": 100},
        {"id": "oil", "name": "Olive oil", "status": "in", "calories": 119,
         "protein_g": 0, "carbs_g": 0, "fat_g": 13.5, "serving_g": 13.5},
    ]
}


def _logs():
    """Dec 1 waking-day meals (2,401.3) + a 12:30 AM Dec 2 meal (450)."""
    return [
        FoodLogEntry(date="2026-12-01", name="Lunch", calories=1000, protein_g=80,
                     carbs_g=120, fat_g=20, time="12:00"),
        FoodLogEntry(date="2026-12-01", name="Dinner", calories=1401.3, protein_g=92,
                     carbs_g=163, fat_g=37, time="19:00"),
        FoodLogEntry(date="2026-12-02", name="Late bowl", calories=450, protein_g=24,
                     carbs_g=39, fat_g=22, time="00:30"),
    ]


BURNED = [
    CaloriesBurnedDay(date="2026-12-01", calories=2900),
    CaloriesBurnedDay(date="2026-12-02", calories=575.9),
]


def _bars(now=NOW_307, battery=None, logs=None):
    return build_calorie_bars_payload(
        targets=dict(TARGETS),
        sleep_battery=dict(BATTERY if battery is None else battery),
        food_logs=_logs() if logs is None else logs,
        calories_burned=BURNED,
        now=now,
        tz_name="America/New_York",
        phase="slow_bulk",
    )


def _sips():
    return [
        {"logged_at": datetime(2026, 12, 1, 15, 0, tzinfo=ET).isoformat(),
         "water_ml": 1000, "source": "hidrate"},
        {"logged_at": datetime(2026, 12, 1, 22, 30, tzinfo=ET).isoformat(),
         "water_ml": 823.1, "source": "hidrate"},
        {"logged_at": datetime(2026, 12, 2, 0, 40, tzinfo=ET).isoformat(),
         "water_ml": 180, "source": "hidrate"},
    ]


def _hydration(now=NOW_307, battery=None, **kw):
    kw.setdefault("target_ml_override", 3000)
    return build_hydration_bars_payload(
        hydration=[HydrationDay(date="2026-12-02", water_ml=180, source="hidrate")],
        samples=_sips(),
        weight=[WeightSample(date="2026-11-30", weight_lbs=180)],
        sleep_battery=dict(BATTERY if battery is None else battery),
        as_of=now.strftime("%Y-%m-%d"),
        now=now,
        tz_name="America/New_York",
        **kw,
    )


_WAKE_COPY = re.compile(r"wake|waking|bed ~|bedtime|eating window", re.IGNORECASE)


class T1_HalfPastMidnightIsTheNewDay(unittest.TestCase):
    def test_1230am_log_is_on_dec_2_everywhere(self):
        civil = compose_civil_today(_logs(), now=NOW_307)
        self.assertEqual(civil["date"], "2026-12-02")
        self.assertEqual(civil["today_consumed"]["calories"], 450.0)
        self.assertEqual([r["name"] for r in civil["food_logs_today"]], ["Late bowl"])
        bars = _bars()
        self.assertEqual(bars["pacing"]["consumed"], 450.0)
        self.assertEqual(bars["macro_pace"]["calories"]["consumed"], 450.0)
        self.assertEqual(bars["macro_pace"]["civil_day"]["calories"], 450.0)
        self.assertEqual(bars["delta"]["intake"], 450.0)

    def test_1230am_log_is_not_on_dec_1(self):
        late_dec_1 = datetime(2026, 12, 1, 23, 59, tzinfo=ET)
        civil = compose_civil_today(_logs(), now=late_dec_1)
        self.assertEqual(civil["date"], "2026-12-01")
        self.assertEqual(civil["today_consumed"]["calories"], 2401.3)
        self.assertNotIn("Late bowl", [r["name"] for r in civil["food_logs_today"]])


class T2_LoggedTodayEqualsInVsOutIn(unittest.TestCase):
    def test_450_not_2851_at_307am(self):
        bars = _bars()
        delta = bars["delta"]
        self.assertEqual(delta["intake"], 450.0)
        self.assertAlmostEqual(delta["burned"], 575.9, places=1)
        self.assertAlmostEqual(delta["delta"], -125.9, places=1)
        self.assertEqual(delta["clock"], "civil_day")
        for got in (
            bars["pacing"]["consumed"],
            bars["pacing"]["civil_day_consumed"],
            bars["macro_pace"]["calories"]["consumed"],
            bars["macro_pace"]["window_macros"]["calories"],
            bars["macro_pace"]["civil_day"]["calories"],
            compose_civil_today(_logs(), now=NOW_307)["today_consumed"]["calories"],
        ):
            self.assertEqual(got, delta["intake"])
            self.assertNotEqual(got, 2851.3)
        self.assertNotIn("waking_day_consumed", bars["pacing"])

    def test_kicker_still_says_calendar_day(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Logged today · calendar day", html)


class T3_TilesBarsFooterAgree(unittest.TestCase):
    def test_same_three_numbers_everywhere(self):
        tiles = compose_civil_today(_logs(), now=NOW_307)["today_consumed"]
        mp = _bars()["macro_pace"]
        want = {"calories": 450.0, "protein_g": 24.0, "carbs_g": 39.0, "fat_g": 22.0}
        for key, val in want.items():
            self.assertEqual(tiles[key], val, key)
            self.assertEqual(mp["civil_day"][key], val, key)
            self.assertEqual(mp["window_macros"][key], val, key)
            self.assertEqual(mp[key]["consumed"], val, key)

    def test_footer_line_and_single_calorie_total(self):
        mp = _bars()["macro_pace"]
        script = r"""
const fs = require("fs");
const SRC = fs.readFileSync(process.argv[1], "utf8");
function extractFn(name) {
  const start = SRC.indexOf(`function ${name}`);
  const brace = SRC.indexOf("{", start);
  let depth = 0;
  for (let i = brace; i < SRC.length; i++) {
    if (SRC[i] === "{") depth += 1;
    else if (SRC[i] === "}") { depth -= 1; if (depth === 0) return SRC.slice(start, i + 1); }
  }
}
const fmt = new Function(`${extractFn("fmtNum")}; ${extractFn("formatLoggedTodayCalendarLine")}; return formatLoggedTodayCalendarLine;`)();
process.stdout.write(fmt(JSON.parse(process.argv[2])));
"""
        proc = subprocess.run(
            ["node", "-e", script, str(ROOT / "static" / "app.js"), json.dumps(mp["civil_day"])],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            proc.stdout, "Logged this calendar day: 450 kcal · 24g P · 39g C · 22g F"
        )
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        cal = js.split("function renderCalorieBars", 1)[1].split("// —— In/out delta bar", 1)[0]
        # Calorie pacing footer prints no second total.
        self.assertNotIn("civil_day_consumed", cal)
        self.assertNotIn("waking_day_consumed", cal)


class T4_NoWakeCopyOnTheFiveCards(unittest.TestCase):
    def _section(self, html, start_marker, end_marker):
        a = html.find(start_marker)
        b = html.find(end_marker, a + 1)
        self.assertGreater(a, -1, start_marker)
        self.assertGreater(b, a, end_marker)
        return html[a:b]

    def test_index_html_titles_aria_and_help(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        cards = [
            self._section(html, 'id="hydration-pacing-section"', "</section>"),
            self._section(html, 'id="calorie-pacing-section"', "</section>"),
            self._section(html, 'id="calorie-delta-section"', "</section>"),
            self._section(html, 'id="nutrition-stats-kicker"', "</p>"),
            self._section(html, 'id="today-so-far-card"', "</article>"),
        ]
        for card in cards:
            self.assertIsNone(_WAKE_COPY.search(card), card[:160])
        self.assertIn("Hydration pacing · calendar day", cards[0])
        self.assertIn("Calorie pacing · calendar day", cards[1])
        self.assertIn('aria-label="Hydration pacing for the calendar day"', html)
        self.assertIn('aria-label="Calorie pacing for the calendar day"', html)
        # Recovery sleep battery keeps its wake/bed clock.
        self.assertIn("100% at wake", html)

    def test_app_js_card_renderers(self):
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        for name, end in (
            ("function calendarDayPaceBits", "function renderHydrationBars"),
            ("function renderHydrationBars", "function renderCalorieBars"),
            ("function renderCalorieBars", "function hydrateTargetsForm"),
            ("function renderTargetsAndRemaining", "function renderFoodLogsToday"),
            ("function progressRow", "function fillMacroSplit"),
            ("function loggedTodayCalendarLabel", "function progressRow"),
        ):
            body = js.split(name, 1)[1].split(end, 1)[0]
            self.assertIsNone(_WAKE_COPY.search(body), f"{name}: {(_WAKE_COPY.search(body) or [''])[0]}")
        # Recovery / sleep-battery JS still reads the wake clock.
        self.assertIn("data.today.wake_window", js)

    def test_server_summaries_and_agent_feed(self):
        bars = _bars()
        hyd = _hydration()["pacing"]
        texts = [
            bars["pacing"]["summary"],
            bars["pacing"]["pace_clock"],
            bars["macro_pace"]["pace_clock"],
            hyd["summary"],
        ] + [
            bars["macro_pace"][k]["summary"]
            for k in ("calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g", "sodium_mg")
        ]
        for txt in texts:
            self.assertIsNone(_WAKE_COPY.search(str(txt)), txt)
        from rt_dashboard.agent_today import _hydration_wake

        agent = _hydration_wake({"hydration_bars": {"pacing": hyd}})
        self.assertEqual(agent["clock"], "calendar_day")
        self.assertEqual(agent["consumed"], 180.0)
        self.assertIsNone(_WAKE_COPY.search(json.dumps(agent)))


class T5_PaceIgnoresLastWake(unittest.TestCase):
    def test_moving_wake_or_past_empty_does_not_move_pace(self):
        for now in (NOW_307, datetime(2026, 12, 2, 15, 0, tzinfo=ET)):
            base = _bars(now=now)["pacing"]["window_fraction"]
            later_wake = dict(BATTERY, last_wake_at=datetime(2026, 12, 1, 13, 0, tzinfo=ET).isoformat())
            past_empty = dict(BATTERY, empty_at=datetime(2026, 12, 1, 20, 0, tzinfo=ET).isoformat())
            no_battery = {}
            for bat in (later_wake, past_empty, no_battery):
                self.assertEqual(_bars(now=now, battery=bat)["pacing"]["window_fraction"], base)
                hyd = _hydration(now=now, battery=bat)["pacing"]
                self.assertEqual(hyd["window_fraction"], base)
                self.assertNotEqual(hyd["status"], "closed")
        self.assertEqual(
            calendar_day_pace_window(now=datetime(2026, 12, 2, 15, 0, tzinfo=ET))["fraction"], 0.5
        )

    def test_after_bedtime_hydration_is_not_window_closed(self):
        hyd = _hydration()["pacing"]
        self.assertEqual(hyd["window"]["source"], "calendar_day_window")
        self.assertNotEqual(hyd["status"], "closed")
        self.assertNotIn("window closed", hyd["summary"])


class T6_BeforeSevenAm(unittest.TestCase):
    def test_307am_shows_totals_and_window_opens(self):
        bars = _bars()
        pac = bars["pacing"]
        self.assertEqual(pac["status"], "start")
        self.assertEqual(pac["window_state"], "before")
        self.assertEqual(pac["expected_pct"], 0.0)
        self.assertEqual(pac["window_fraction"], 0.0)
        self.assertEqual(pac["consumed"], 450.0)
        self.assertEqual(pac["summary"], "450 / 2462 kcal · window opens 7:00 AM")
        self.assertNotIn("ahead", pac["summary"])
        self.assertNotIn("behind", pac["summary"])
        self.assertIsNone(pac["band"])
        for key in ("calories", "protein_g", "carbs_g", "fat_g"):
            row = bars["macro_pace"][key]
            self.assertEqual(row["status"], "start", key)
            self.assertEqual(row["side"], "start", key)
            self.assertEqual(row["band"], "muted", key)
            self.assertEqual(row["bar_pct"], 0.0, key)
        hyd = _hydration()["pacing"]
        self.assertEqual(hyd["status"], "start")
        self.assertEqual(hyd["expected_pct"], 0.0)
        self.assertEqual(hyd["consumed_ml"], 180.0)
        self.assertEqual(hyd["summary"], "180 / 3000 ml · window opens 7:00 AM")
        self.assertNotIn("closed", hyd["summary"])

    def test_window_state_edges(self):
        w = calendar_day_pace_window
        self.assertEqual(w(now=datetime(2026, 12, 2, 6, 59, tzinfo=ET))["state"], "before")
        self.assertEqual(w(now=datetime(2026, 12, 2, 7, 0, tzinfo=ET))["state"], "open")
        self.assertEqual(w(now=datetime(2026, 12, 2, 7, 0, tzinfo=ET))["fraction"], 0.0)
        self.assertEqual(w(now=datetime(2026, 12, 2, 22, 59, tzinfo=ET))["state"], "open")
        self.assertEqual(w(now=datetime(2026, 12, 2, 23, 0, tzinfo=ET))["state"], "after")
        label = w(now=NOW_307)["label"]
        self.assertEqual(label, "window 7:00 AM–11:00 PM ET")


class T7_MidWindow(unittest.TestCase):
    def _bars_with(self, kcal):
        logs = [FoodLogEntry(date="2026-12-02", name="Day", calories=kcal, time="09:00")]
        return _bars(now=datetime(2026, 12, 2, 15, 0, tzinfo=ET), logs=logs)

    def test_3pm_is_half_the_target(self):
        pac = self._bars_with(1231)["pacing"]
        self.assertEqual(pac["window_fraction"], 0.5)
        self.assertAlmostEqual(pac["paced_budget"], 1231.0, places=1)
        self.assertEqual(pac["status"], "on_pace")
        self.assertEqual(pac["band"], "green")

    def test_plus_minus_ten_percent_is_green(self):
        for kcal in (1231 * 0.91, 1231 * 1.09):
            self.assertEqual(self._bars_with(round(kcal, 1))["pacing"]["band"], "green", kcal)
        self.assertNotEqual(self._bars_with(1231 * 1.15)["pacing"]["band"], "green")


class T8_AfterElevenPm(unittest.TestCase):
    def test_1130pm_expected_is_full_target(self):
        now = datetime(2026, 12, 2, 23, 30, tzinfo=ET)
        pac = _bars(now=now)["pacing"]
        self.assertEqual(pac["window_fraction"], 1.0)
        self.assertEqual(pac["window_state"], "after")
        self.assertEqual(pac["expected_pct"], 100.0)
        self.assertAlmostEqual(pac["paced_budget"], 2462.0, places=1)
        hyd = _hydration(now=now)["pacing"]
        self.assertEqual(hyd["window_fraction"], 1.0)
        self.assertAlmostEqual(hyd["paced_budget_ml"], 3000.0, places=1)

    def test_1215am_log_sits_on_next_date(self):
        logs = _logs() + [
            FoodLogEntry(date="2026-12-03", name="Midnight snack", calories=200, time="00:15")
        ]
        at_2330 = _bars(now=datetime(2026, 12, 2, 23, 30, tzinfo=ET), logs=logs)
        self.assertEqual(at_2330["pacing"]["consumed"], 450.0)
        at_0020 = _bars(now=datetime(2026, 12, 3, 0, 20, tzinfo=ET), logs=logs)
        self.assertEqual(at_0020["pacing"]["consumed"], 200.0)
        self.assertEqual(at_0020["delta"]["intake"], 200.0)


class T9_HydrationTargetUnchanged(unittest.TestCase):
    def test_coach_rule_weight_and_default(self):
        self.assertEqual(_hydration()["target_ml"], 3000.0)
        self.assertEqual(_hydration()["target_source"], "override")
        by_weight = _hydration(target_ml_override=None)
        self.assertEqual(by_weight["target_source"], "weight_35ml_kg")
        self.assertAlmostEqual(by_weight["target_ml"], round(180 / 2.2046226218 * 35.0), places=0)
        fallback = build_hydration_bars_payload(
            hydration=[], samples=_sips(), weight=[], sleep_battery={},
            as_of="2026-12-02", now=NOW_307, tz_name="America/New_York",
        )
        self.assertEqual(fallback["target_ml"], 2500.0)
        # Battery moves neither target nor fraction.
        self.assertEqual(_hydration(battery={})["target_ml"], 3000.0)


class T10_PlannerLeftoversAreCivil(unittest.TestCase):
    def _plan(self, now):
        civil = compose_civil_today(_logs(), now=now)
        return generate_meal_plan(
            STOCKED,
            dict(TARGETS),
            civil["today_consumed"],
            food_logs_today=civil["food_logs_today"],
            now=now,
            tz_name="America/New_York",
            sleep_battery=dict(BATTERY),
            food_logs=_logs(),
        )

    def test_307am_leftovers_use_450_not_2851(self):
        plan = self._plan(NOW_307)
        rem = plan["remaining_before_plan"]
        self.assertAlmostEqual(float(rem["calories"]), 2462 - 450, places=0)
        self.assertAlmostEqual(float(rem["protein_g"]), 170 - 24, places=0)
        self.assertAlmostEqual(float(rem["carbs_g"]), 299 - 39, places=0)
        self.assertAlmostEqual(float(rem["fat_g"]), 65 - 22, places=0)
        self.assertEqual(plan["nutrition_day"]["consumed_clock"], "calendar_day")

    def test_caller_waking_total_is_overridden_by_civil(self):
        waking = {"calories": 2851.3, "protein_g": 196, "carbs_g": 322, "fat_g": 79}
        plan = generate_meal_plan(
            STOCKED, dict(TARGETS), waking, now=NOW_307, tz_name="America/New_York",
            sleep_battery=dict(BATTERY), food_logs=_logs(),
        )
        self.assertAlmostEqual(float(plan["remaining_before_plan"]["calories"]), 2012, places=0)


class T2_T10_PiDashboardEndToEnd(unittest.TestCase):
    """Whole Pi build at the 3:07 AM fixture: one number on every card."""

    def test_pi_payload_cards_and_planner_agree(self):
        import server
        from rt_dashboard.models import HealthSnapshot, SleepSample

        snap = HealthSnapshot(
            food_logs=_logs(),
            calories_burned=BURNED,
            sleep=[SleepSample(date="2026-12-01", sleep_hours=7.0)],
            hydration=[HydrationDay(date="2026-12-02", water_ml=180, source="hidrate")],
            weight=[WeightSample(date="2026-11-30", weight_lbs=180)],
        )
        with tempfile.TemporaryDirectory(prefix="fitdash-t368u-") as td:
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
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(server, "local_now", return_value=NOW_307), \
                 mock.patch("rt_dashboard.timeutil.local_now", return_value=NOW_307), \
                 mock.patch.object(server, "load_health_cache", return_value=(snap, time.time(), {"hit": True, "fresh": True, "age_sec": 1})), \
                 mock.patch.object(server, "hidrate_credentials_present", return_value=False), \
                 mock.patch.object(server, "maybe_schedule_background_refresh", return_value=False), \
                 mock.patch.object(server, "save_health_cache", return_value=None):
                payload = server.build_dashboard_data(force_refresh=False, user_id="t368u-user")
        store = payload["nutrition_store"]
        bars = payload["calorie_bars"]
        tiles = store["today_consumed"]
        self.assertEqual(tiles["calories"], 450.0)
        self.assertEqual(tiles["clock"], "calendar_day")
        self.assertEqual(bars["delta"]["intake"], tiles["calories"])
        self.assertEqual(bars["pacing"]["consumed"], tiles["calories"])
        for key in ("calories", "protein_g", "carbs_g", "fat_g"):
            self.assertEqual(bars["macro_pace"]["civil_day"][key], tiles[key], key)
            self.assertEqual(bars["macro_pace"][key]["consumed"], tiles[key], key)
        self.assertEqual([r["name"] for r in store["food_logs_today"]], ["Late bowl"])
        self.assertEqual(bars["pacing"]["status"], "start")
        plan = store["meal_plan"] or {}
        rem = plan.get("remaining_before_plan") or {}
        self.assertTrue(rem, "planner published remaining_before_plan")
        tgt = float((store.get("targets") or {}).get("calories") or 0)
        self.assertGreater(tgt, 0)
        # Leftovers = daily target − the same 450 (not − 2,851.3).
        self.assertAlmostEqual(float(rem["calories"]), tgt - 450, places=0)


class T11_AuthAndHealthUnchanged(unittest.TestCase):
    def test_cookieless_dashboard_401_and_health_200(self):
        import server as fitdash_server

        saved = {k: os.environ.get(k) for k in ("FITDASH_REQUIRE_AUTH", "FITDASH_SERVICE_TOKEN", "FITDASH_SERVICE_LOOPBACK")}
        os.environ["FITDASH_REQUIRE_AUTH"] = "1"
        os.environ.pop("FITDASH_SERVICE_TOKEN", None)
        os.environ["FITDASH_SERVICE_LOOPBACK"] = "0"
        load = mock.patch.object(
            fitdash_server, "load_dashboard_data",
            side_effect=AssertionError("cookie-less /api/dashboard must not build"),
        )
        load.start()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), fitdash_server.DashboardHandler)
        port = int(httpd.server_address[1])
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def get(path):
            try:
                with urlopen(Request(f"http://127.0.0.1:{port}{path}"), timeout=5) as resp:
                    return int(resp.status), resp.read().decode("utf-8")
            except HTTPError as exc:
                return int(exc.code), exc.read().decode("utf-8")

        try:
            status, raw = get("/api/dashboard")
            self.assertEqual(status, 401, raw)
            self.assertEqual(json.loads(raw).get("error"), "auth_required")
            status, raw = get("/api/health")
            self.assertEqual(status, 200, raw)
        finally:
            httpd.shutdown()
            httpd.server_close()
            load.stop()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
