"""Unit tests for calorie pacing + in/out delta helpers (shipped functions)."""

from __future__ import annotations

import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rt_dashboard.calorie_bars import (
    apply_phase_aware_delta_color,
    build_calorie_bars_payload,
    calorie_in_out_delta,
    calorie_pacing,
    civil_day_macros,
    eating_window_fraction,
    micro_pace_vs_expected,
    pace_clock_copy,
    pace_vs_expected,
    present_micro,
    sum_intake_in_window,
)
from rt_dashboard.models import FoodLogEntry


class TestCalorieBars(unittest.TestCase):
    def test_mid_window_paced_budget(self):
        # 50% through eating window, target 2000 → paced ~1000
        win = eating_window_fraction(
            now=datetime(2026, 7, 26, 15, 0, 0, tzinfo=timezone.utc),
            last_wake_at=datetime(2026, 7, 26, 7, 0, 0, tzinfo=timezone.utc),
            empty_at=datetime(2026, 7, 26, 23, 0, 0, tzinfo=timezone.utc),
            awake_budget_hours=16.0,
        )
        self.assertAlmostEqual(win["fraction"], 0.5, places=2)
        pac = calorie_pacing(
            consumed=1000, target=2000, window_fraction=win["fraction"]
        )
        self.assertAlmostEqual(pac["paced_budget"], 1000.0, delta=20.0)
        self.assertAlmostEqual(pac["fill_pct"], 50.0, places=0)
        self.assertAlmostEqual(pac["expected_pct"], 50.0, delta=1.0)
        self.assertEqual(pac["status"], "on_pace")

    def test_half_window_half_target_explicit(self):
        pac = calorie_pacing(consumed=1000, target=2000, window_fraction=0.5)
        self.assertEqual(pac["paced_budget"], 1000.0)
        self.assertEqual(pac["fill_pct"], 50.0)
        self.assertEqual(pac["expected_pct"], 50.0)

    def test_deficit_left_red(self):
        d = calorie_in_out_delta(intake=1500, burned=2000)
        self.assertEqual(d["delta"], -500.0)
        self.assertEqual(d["side"], "deficit")
        self.assertEqual(d["color"], "red")
        self.assertGreater(d["bar_pct"], 0)
        # 0.5×burned = 1000 → 500/1000 = 50% (not forced to 100%)
        self.assertAlmostEqual(d["bar_pct"], 50.0, places=0)
        self.assertIn("Deficit 500", d["summary"])
        self.assertNotIn("Deficit -", d["summary"])

    def test_surplus_right_green(self):
        d = calorie_in_out_delta(intake=2200, burned=1800)
        self.assertEqual(d["delta"], 400.0)
        self.assertEqual(d["side"], "surplus")
        self.assertEqual(d["color"], "green")
        self.assertGreater(d["bar_pct"], 0)
        self.assertLess(d["bar_pct"], 100.0)
        self.assertIn("Surplus +400", d["summary"])

    def test_larger_delta_larger_bar_until_cap(self):
        """bar_pct must grow with |delta|; scale must not absorb |delta|."""
        small = calorie_in_out_delta(intake=1500, burned=2000)  # −500
        mid = calorie_in_out_delta(intake=1000, burned=2000)  # −1000
        huge = calorie_in_out_delta(intake=0, burned=2500)  # −2500
        self.assertEqual(small["side"], "deficit")
        self.assertEqual(mid["side"], "deficit")
        self.assertEqual(huge["side"], "deficit")
        self.assertLess(small["bar_pct"], mid["bar_pct"])
        # mid at −1000 on scale 1000 → 100%; huge also capped at 100
        self.assertAlmostEqual(mid["bar_pct"], 100.0, places=0)
        self.assertEqual(huge["bar_pct"], 100.0)
        # With explicit larger scale, huge stays strictly above mid
        mid_s = calorie_in_out_delta(intake=1000, burned=2000, scale_kcal=3000)
        huge_s = calorie_in_out_delta(intake=0, burned=2500, scale_kcal=3000)
        self.assertLess(mid_s["bar_pct"], huge_s["bar_pct"])
        self.assertLess(huge_s["bar_pct"], 100.0)

    def test_partial_morning_deficit_sits_left_of_center(self):
        """#885: in 215 / out 302 is a deficit cue, not the center tick.

        CSS maps bar_pct (0–100 of the half-track) onto half of that percent
        of the full track. Under ~8% of the full track the fill sits on the
        midpoint mark. Signed delta stays on the number; the label does not
        repeat the minus.
        """
        d = calorie_in_out_delta(intake=215, burned=302)
        self.assertEqual(d["delta"], -87.0)
        self.assertEqual(d["burned"], 302.0)
        self.assertEqual(d["intake"], 215.0)
        self.assertEqual(d["side"], "deficit")
        self.assertIn("Deficit 87", d["summary"])
        self.assertNotIn("-87", d["summary"])
        self.assertNotIn("Deficit -", d["summary"])
        full_track_pct = d["bar_pct"] * 0.5
        self.assertGreaterEqual(full_track_pct, 18.0)
        self.assertLess(full_track_pct, 50.0)
        bigger = calorie_in_out_delta(intake=100, burned=302)
        self.assertGreater(bigger["bar_pct"], d["bar_pct"])
        self.assertLessEqual(bigger["bar_pct"], 100.0)
        # Full-size day still uses ≥1000 via 0.5×energy, so −87 stays a small mark.
        full_day = calorie_in_out_delta(intake=2413, burned=2500)
        self.assertAlmostEqual(full_day["bar_pct"], 7.0, delta=0.5)
        self.assertLess(full_day["bar_pct"], d["bar_pct"])

    def test_missing_burned(self):
        d = calorie_in_out_delta(intake=1500, burned=None)
        self.assertIsNone(d["delta"])
        self.assertEqual(d["side"], "none")
        self.assertEqual(d["status"], "no_burned")

    def test_cut_moderate_deficit_is_green(self):
        """AC #763: cut + moderate deficit (~−300) → green, still labeled deficit."""
        d = calorie_in_out_delta(intake=1700, burned=2000, phase="cut")
        self.assertEqual(d["delta"], -300.0)
        self.assertEqual(d["side"], "deficit")
        self.assertEqual(d["target_delta"], -300.0)
        self.assertEqual(d["color"], "green")
        self.assertEqual(d["color_source"], "phase")
        self.assertIn("Deficit 300", d["summary"])
        self.assertNotIn("-300", d["summary"])
        self.assertNotIn("Deficit -", d["summary"])

    def test_cut_extreme_deficit_is_red(self):
        """AC #763: cut + −1500 is undereating, not success."""
        d = calorie_in_out_delta(intake=500, burned=2000, phase="cut")
        self.assertEqual(d["delta"], -1500.0)
        self.assertEqual(d["side"], "deficit")
        self.assertEqual(d["color"], "red")
        self.assertEqual(d["color_source"], "phase")
        self.assertIn("Deficit", d["summary"])

    def test_bulk_moderate_surplus_is_green(self):
        """AC #763: bulk + moderate surplus (~+200) → green."""
        d = calorie_in_out_delta(intake=2200, burned=2000, phase="slow_bulk")
        self.assertEqual(d["delta"], 200.0)
        self.assertEqual(d["side"], "surplus")
        self.assertEqual(d["target_delta"], 200.0)
        self.assertEqual(d["color"], "green")
        self.assertEqual(d["color_source"], "phase")
        self.assertIn("Surplus", d["summary"])

    def test_bulk_extreme_surplus_is_red(self):
        """AC #763: bulk +1500 is a dirty bulk, not success."""
        d = calorie_in_out_delta(intake=3500, burned=2000, phase="slow_bulk")
        self.assertEqual(d["delta"], 1500.0)
        self.assertEqual(d["side"], "surplus")
        self.assertEqual(d["color"], "red")
        self.assertEqual(d["color_source"], "phase")

    def test_no_phase_keeps_sign_coloring(self):
        """AC #763 fallback: unset phase → deficit red / surplus green."""
        deficit = calorie_in_out_delta(intake=1500, burned=2000)
        surplus = calorie_in_out_delta(intake=2200, burned=1800)
        self.assertEqual(deficit["color"], "red")
        self.assertEqual(deficit["color_source"], "sign")
        self.assertIsNone(deficit["phase"])
        self.assertEqual(surplus["color"], "green")
        self.assertEqual(surplus["color_source"], "sign")

    def test_cut_surplus_and_bulk_deficit_are_not_green(self):
        cut_surplus = calorie_in_out_delta(intake=2500, burned=2000, phase="cut")
        bulk_deficit = calorie_in_out_delta(intake=1500, burned=2000, phase="slow_bulk")
        self.assertEqual(cut_surplus["side"], "surplus")
        self.assertNotEqual(cut_surplus["color"], "green")
        self.assertEqual(bulk_deficit["side"], "deficit")
        self.assertNotEqual(bulk_deficit["color"], "green")

    def test_maintain_near_zero_green_large_drift_red(self):
        near = calorie_in_out_delta(intake=2000, burned=2000, phase="maintain")
        far = calorie_in_out_delta(intake=2800, burned=2000, phase="maintain")
        self.assertEqual(near["color"], "green")
        self.assertEqual(far["color"], "red")

    def test_applied_vs_tdee_overrides_landmark(self):
        # Applied 200 kcal surplus on a bulk → target +200 still, but a −300
        # day is off that applied target.
        on = calorie_in_out_delta(
            intake=2600, burned=2400, phase="slow_bulk", tdee_kcal=2400, applied_calories=2600
        )
        self.assertEqual(on["target_delta"], 200.0)
        self.assertEqual(on["color"], "green")
        cut_applied = calorie_in_out_delta(
            intake=2100, burned=2400, phase="cut", deficit_kcal=400
        )
        self.assertEqual(cut_applied["target_delta"], -400.0)
        self.assertEqual(cut_applied["color"], "green")

    def test_baro_recolor_uses_phase_barometer(self):
        payload = {
            "calorie_bars": {
                "delta": calorie_in_out_delta(intake=1700, burned=2000),
            },
            "phase_barometer": {
                "available": True,
                "phase": "cut",
                "kpis": {},
            },
        }
        self.assertEqual(payload["calorie_bars"]["delta"]["color"], "red")
        apply_phase_aware_delta_color(payload)
        d = payload["calorie_bars"]["delta"]
        self.assertEqual(d["color"], "green")
        self.assertEqual(d["color_source"], "phase")
        self.assertEqual(d["phase"], "cut")
        self.assertEqual(d["target_delta"], -300.0)
        self.assertIn("Deficit", d["summary"])

    def test_baro_unavailable_keeps_sign_color(self):
        payload = {
            "calorie_bars": {
                "delta": calorie_in_out_delta(intake=1700, burned=2000),
            },
            "phase_barometer": {"available": False, "phase": "cut"},
        }
        apply_phase_aware_delta_color(payload)
        self.assertEqual(payload["calorie_bars"]["delta"]["color"], "red")
        self.assertEqual(payload["calorie_bars"]["delta"]["color_source"], "sign")

    def test_civil_day_fallback_without_wake(self):
        now = datetime(2026, 7, 26, 12, 0, 0, tzinfo=timezone.utc).astimezone()
        win = eating_window_fraction(now=now, last_wake_at=None, empty_at=None)
        self.assertEqual(win["source"], "civil_day_fallback")
        self.assertGreaterEqual(win["fraction"], 0.0)
        self.assertLessEqual(win["fraction"], 1.0)

    def test_future_wake_uses_civil_day_not_7am_window(self):
        now = datetime(2026, 8, 28, 2, 51, 0, tzinfo=timezone.utc)
        future_wake = datetime(2026, 8, 28, 7, 0, 0, tzinfo=timezone.utc)
        win = eating_window_fraction(
            now=now,
            last_wake_at=future_wake,
            empty_at=future_wake + timedelta(hours=15),
        )
        self.assertEqual(win["source"], "civil_day_before_wake")
        self.assertTrue(win["window_start"].startswith("2026-08-28T00:00:00"))

    def test_payload_builder(self):
        wake = datetime(2026, 7, 26, 8, 0, 0, tzinfo=timezone.utc)
        now = wake + timedelta(hours=8)
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 1100},
            targets={"calories": 2000},
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": (wake + timedelta(hours=16)).isoformat(),
                "awake_budget_hours": 16,
            },
            calories_burned_today=1600,
            now=now,
        )
        self.assertIn("pacing", payload)
        self.assertIn("delta", payload)
        # Fixed 7:00 AM–11:00 PM window on the clock (16:00 → 9 of 16 h),
        # not wake + 8h of a 16h wake window.
        self.assertAlmostEqual(payload["pacing"]["window_fraction"], 9 / 16, places=3)
        self.assertEqual(payload["pacing"]["window"]["source"], "calendar_day_window")
        self.assertEqual(payload["delta"]["side"], "deficit")
        self.assertEqual(payload["delta"]["color"], "red")
        self.assertEqual(payload["delta"]["color_source"], "sign")

    def test_payload_builder_honors_targets_phase(self):
        wake = datetime(2026, 7, 26, 8, 0, 0, tzinfo=timezone.utc)
        now = wake + timedelta(hours=8)
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 1700},
            targets={"calories": 2100, "phase": "cut"},
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": (wake + timedelta(hours=16)).isoformat(),
                "awake_budget_hours": 16,
            },
            calories_burned_today=2000,
            now=now,
        )
        self.assertEqual(payload["delta"]["delta"], -300.0)
        self.assertEqual(payload["delta"]["color"], "green")
        self.assertEqual(payload["delta"]["color_source"], "phase")
        self.assertEqual(payload["delta"]["phase"], "cut")

    def test_sum_intake_spans_midnight_window(self):
        """Logs on wake day still count after civil midnight if inside wake→bed."""
        # Use the process local TZ so FoodLog HH:MM aligns with window bounds.
        local = datetime.now().astimezone().tzinfo or timezone.utc
        wake = datetime(2026, 7, 29, 12, 7, 0, tzinfo=local)
        bed = wake + timedelta(hours=16)
        now = datetime(2026, 7, 30, 0, 14, 0, tzinfo=local)
        logs = [
            FoodLogEntry(
                date="2026-07-29",
                name="Lunch",
                calories=800,
                protein_g=50,
                carbs_g=60,
                fat_g=20,
                time="14:00",
            ),
            FoodLogEntry(
                date="2026-07-29",
                name="Dinner",
                calories=600,
                protein_g=40,
                carbs_g=40,
                fat_g=25,
                time="21:13",
            ),
            # Outside window (before wake)
            FoodLogEntry(
                date="2026-07-29",
                name="Early snack",
                calories=200,
                protein_g=5,
                carbs_g=20,
                fat_g=10,
                time="08:00",
            ),
        ]
        got = sum_intake_in_window(
            logs, window_start=wake, window_end=bed, now=now
        )
        self.assertEqual(got["log_count"], 2)
        self.assertEqual(got["calories"], 1400.0)
        self.assertEqual(got["source"], "eating_window_logs")

        # Today pacing is the calendar day: at 00:14 last night's meals are
        # on yesterday's date, so pacing, Logged today and in-vs-out all read 0.
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 0},
            targets={"calories": 2000},
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": bed.isoformat(),
                "awake_budget_hours": 16,
            },
            food_logs=logs,
            now=now,
        )
        self.assertEqual(payload["pacing"]["intake_source"], "none")
        self.assertEqual(payload["pacing"]["consumed"], 0.0)
        # now is the next civil date. In/out does not keep yesterday's meals (#892).
        self.assertEqual(payload["delta"]["intake"], 0.0)
        self.assertEqual(payload["pacing"]["consumed"], payload["delta"]["intake"])
        self.assertEqual(payload["pacing"]["window_state"], "before")
        self.assertTrue(payload["pacing"]["pace_clock"].startswith("calendar day · window 7:00 AM–11:00 PM"))

    def test_aware_utc_now_without_tz_name_keeps_dinner(self):
        """#886: aware now and no tz_name is not rewritten to Eastern.

        CI sets TZ=UTC. 00:14 UTC must stay 00:14 — a new calendar date —
        so the 21:13 dinner is on yesterday's date for every Today card.
        Rewriting to 20:14 ET would wrongly pull it back onto "today".
        """
        wake = datetime(2026, 7, 29, 12, 7, 0, tzinfo=timezone.utc)
        now = datetime(2026, 7, 30, 0, 14, 0, tzinfo=timezone.utc)
        logs = [
            FoodLogEntry(
                date="2026-07-29",
                name="Lunch",
                calories=800,
                protein_g=50,
                carbs_g=60,
                fat_g=20,
                time="14:00",
            ),
            FoodLogEntry(
                date="2026-07-29",
                name="Dinner",
                calories=600,
                protein_g=40,
                carbs_g=40,
                fat_g=25,
                time="21:13",
            ),
        ]
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 0},
            targets={"calories": 2000},
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": (wake + timedelta(hours=16)).isoformat(),
                "awake_budget_hours": 16,
            },
            food_logs=logs,
            now=now,
        )
        self.assertEqual(payload["pacing"]["intake_source"], "none")
        self.assertEqual(payload["pacing"]["consumed"], 0.0)
        # 00:14 UTC is a new civil date: dinner is off every Today card.
        self.assertEqual(payload["delta"]["intake"], 0.0)
        self.assertEqual(payload["pacing"]["window"]["date"], "2026-07-30")

    def test_expired_wake_window_falls_back_to_civil_day(self):
        """After empty_at, pacing must not stay pinned to the finished cycle."""
        local = datetime.now().astimezone().tzinfo or timezone.utc
        wake = datetime(2026, 7, 29, 12, 7, 0, tzinfo=local)
        empty = wake + timedelta(hours=16)  # ~04:07 next day
        # Noon next day — well past empty
        now = datetime(2026, 7, 30, 12, 0, 0, tzinfo=local)
        win = eating_window_fraction(
            now=now,
            last_wake_at=wake,
            empty_at=empty,
            awake_budget_hours=16.0,
        )
        self.assertEqual(win["source"], "civil_day_after_empty")
        self.assertLess(win["fraction"], 1.0)
        # Window is today's midnight→midnight, not yesterday's wake
        self.assertTrue(str(win["window_start"]).startswith("2026-07-30"))

        logs = [
            FoodLogEntry(
                date="2026-07-29",
                name="Yesterday dinner",
                calories=2000,
                protein_g=100,
                carbs_g=100,
                fat_g=50,
                time="21:00",
            ),
        ]
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 0},
            targets={"calories": 2000},
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": empty.isoformat(),
                "awake_budget_hours": 16,
            },
            food_logs=logs,
            now=now,
        )
        # 20h backstop rolled a new waking day; yesterday's meals stay off it.
        self.assertEqual(payload["pacing"]["consumed"], 0.0)
        self.assertNotEqual(payload["pacing"]["intake_source"], "eating_window_logs")
        nd = payload.get("nutrition_day") or {}
        self.assertEqual(nd.get("backstop"), "wake_plus_20h")

        hydro_win = eating_window_fraction(
            now=now,
            last_wake_at=wake,
            empty_at=empty,
            awake_budget_hours=16.0,
            mode="hydration",
        )
        self.assertEqual(hydro_win["source"], "sleep_battery_after_empty")
        self.assertEqual(hydro_win["fraction"], 1.0)
        self.assertTrue(str(hydro_win["window_start"]).startswith("2026-07-29"))

    def test_pace_vs_expected_green_yellow_red(self):
        # Mid-window, day target 2000 → paced 1000
        on = pace_vs_expected(
            consumed=1000, target=2000, window_fraction=0.5, kind="calories"
        )
        self.assertEqual(on["band"], "green")
        self.assertEqual(on["side"], "on")
        self.assertAlmostEqual(on["paced_expected"], 1000.0, places=0)

        # 12% ahead of paced → yellow (between 10% and 20%)
        yel = pace_vs_expected(
            consumed=1120, target=2000, window_fraction=0.5, kind="calories"
        )
        self.assertEqual(yel["band"], "yellow")
        self.assertEqual(yel["side"], "ahead")

        # 25% behind → red
        red = pace_vs_expected(
            consumed=750, target=2000, window_fraction=0.5, kind="calories"
        )
        self.assertEqual(red["band"], "red")
        self.assertEqual(red["side"], "behind")

    def test_protein_over_looser_than_calories(self):
        # +12% over paced protein stays green; same relative over on cals is yellow
        p = pace_vs_expected(
            consumed=112, target=200, window_fraction=0.5, kind="protein"
        )
        c = pace_vs_expected(
            consumed=1120, target=2000, window_fraction=0.5, kind="calories"
        )
        self.assertEqual(p["band"], "green")
        self.assertEqual(c["band"], "yellow")
        # Under protein still tight
        under = pace_vs_expected(
            consumed=750, target=2000, window_fraction=0.5, kind="protein"
        )
        # paced 1000, consumed 750 → 25% under → red
        self.assertEqual(under["band"], "red")

    def test_payload_includes_macro_pace(self):
        wake = datetime(2026, 7, 26, 8, 0, 0, tzinfo=timezone.utc)
        # 3:00 PM on the clock = 8 of 16 h of the 7:00 AM–11:00 PM window.
        now = datetime(2026, 7, 26, 15, 0, 0, tzinfo=timezone.utc)
        payload = build_calorie_bars_payload(
            today_consumed={
                "calories": 1000,
                "protein_g": 100,
                "carbs_g": 90,
                "fat_g": 30,
            },
            targets={
                "calories": 2000,
                "protein_g": 200,
                "carbs_g": 180,
                "fat_g": 55,
            },
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": (wake + timedelta(hours=16)).isoformat(),
                "awake_budget_hours": 16,
            },
            now=now,
        )
        self.assertIn("macro_pace", payload)
        mp = payload["macro_pace"]
        self.assertIn("calories", mp)
        self.assertIn("protein_g", mp)
        self.assertEqual(mp["calories"]["band"], "green")
        self.assertEqual(payload["pacing"].get("band"), "green")
        self.assertEqual(mp["civil_day"]["calories"], 1000.0)
        self.assertEqual(mp["window_macros"]["calories"], 1000.0)
        self.assertEqual(payload["pacing"]["civil_day"]["protein_g"], 100.0)
        self.assertTrue(
            payload["pacing"]["pace_clock"].startswith(
                "calendar day · window 7:00 AM–11:00 PM"
            )
        )
        self.assertEqual(mp["pace_clock"], payload["pacing"]["pace_clock"])
        self.assertEqual(mp["window_state"], "open")


class TestPaceVsExpectedDirection(unittest.TestCase):
    """Direction-aware ladder: floor (hydration/fiber) vs limit (sugar/sodium).

    Shared primitive for #573 and #571 — one kind parameter, not two forks.
    Mid-window day target 2000 → paced 1000 unless noted.
    """

    def test_hydration_ahead_is_green_not_red(self):
        # 21% ahead of pace used to paint the bar red while copy said "+ahead"
        ahead = pace_vs_expected(
            consumed=1210, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(ahead["direction"], "floor")
        self.assertEqual(ahead["kind"], "hydration")
        self.assertEqual(ahead["side"], "ahead")
        self.assertEqual(ahead["band"], "green")
        self.assertIn("ahead", ahead["summary"])

        # 12% ahead was yellow on the symmetric ladder; floor stays green
        mild = pace_vs_expected(
            consumed=1120, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(mild["side"], "ahead")
        self.assertEqual(mild["band"], "green")

    def test_hydration_on_and_behind_bands(self):
        on = pace_vs_expected(
            consumed=1000, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(on["side"], "on")
        self.assertEqual(on["band"], "green")
        self.assertIn("on pace", on["summary"])

        # 5% band still green (on-pace window)
        edge = pace_vs_expected(
            consumed=1050, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(edge["band"], "green")

        yel = pace_vs_expected(
            consumed=880, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(yel["side"], "behind")
        self.assertEqual(yel["band"], "yellow")
        self.assertIn("behind", yel["summary"])

        red = pace_vs_expected(
            consumed=750, target=2000, window_fraction=0.5, kind="hydration"
        )
        self.assertEqual(red["side"], "behind")
        self.assertEqual(red["band"], "red")
        self.assertIn("behind", red["summary"])

    def test_floor_kind_aliases_match_hydration(self):
        kwargs = dict(consumed=1210, target=2000, window_fraction=0.5)
        hydro = pace_vs_expected(kind="hydration", **kwargs)
        fiber = pace_vs_expected(kind="fiber", **kwargs)
        floor = pace_vs_expected(kind="floor", **kwargs)
        self.assertEqual(fiber["direction"], "floor")
        self.assertEqual(floor["direction"], "floor")
        self.assertEqual(hydro["band"], "green")
        self.assertEqual(fiber["band"], "green")
        self.assertEqual(floor["band"], "green")

    def test_limit_kind_ahead_warns_behind_stays_green(self):
        # Sugar/sodium: over pace is the problem; under is fine.
        over = pace_vs_expected(
            consumed=1210, target=2000, window_fraction=0.5, kind="limit"
        )
        self.assertEqual(over["direction"], "limit")
        self.assertEqual(over["side"], "ahead")
        self.assertEqual(over["band"], "red")

        yel = pace_vs_expected(
            consumed=1120, target=2000, window_fraction=0.5, kind="sugar"
        )
        self.assertEqual(yel["direction"], "limit")
        self.assertEqual(yel["kind"], "sugar")
        self.assertEqual(yel["band"], "yellow")

        under = pace_vs_expected(
            consumed=750, target=2000, window_fraction=0.5, kind="sodium"
        )
        self.assertEqual(under["direction"], "limit")
        self.assertEqual(under["kind"], "sodium")
        self.assertEqual(under["side"], "behind")
        self.assertEqual(under["band"], "green")

        on = pace_vs_expected(
            consumed=1000, target=2000, window_fraction=0.5, kind="sodium_mg"
        )
        self.assertEqual(on["kind"], "sodium")
        self.assertEqual(on["band"], "green")

    def test_calories_stay_symmetric_protein_over_stays_looser(self):
        cal_ahead = pace_vs_expected(
            consumed=1210, target=2000, window_fraction=0.5, kind="calories"
        )
        self.assertEqual(cal_ahead["direction"], "symmetric")
        self.assertEqual(cal_ahead["band"], "red")

        cal_behind = pace_vs_expected(
            consumed=750, target=2000, window_fraction=0.5, kind="carbs"
        )
        self.assertEqual(cal_behind["direction"], "symmetric")
        self.assertEqual(cal_behind["band"], "red")

        p_over = pace_vs_expected(
            consumed=112, target=200, window_fraction=0.5, kind="protein"
        )
        self.assertEqual(p_over["direction"], "symmetric")
        self.assertEqual(p_over["band"], "green")


class TestMicroPaceBars(unittest.TestCase):
    """#571: fiber floor / sugar+sodium limit bars; missing logged stays muted."""

    def test_present_micro_never_invents(self):
        self.assertIsNone(present_micro({}, "fiber_g"))
        self.assertIsNone(present_micro({"calories": 900}, "sugar_g"))
        self.assertEqual(
            present_micro({"micros": {"fiber_g": 12, "sodium_mg": 800}}, "fiber_g"),
            12,
        )
        self.assertEqual(
            present_micro({"micros": {"sodium_g": 2.3}}, "sodium_mg"),
            2300,
        )
        self.assertEqual(present_micro({"fiber_g": 0}, "fiber_g"), 0.0)

    def test_ac_end_of_window_bands(self):
        sugar = pace_vs_expected(
            consumed=75, target=50, window_fraction=1.0, kind="sugar"
        )
        self.assertEqual(sugar["band"], "red")
        self.assertEqual(sugar["side"], "ahead")
        fiber = pace_vs_expected(
            consumed=15, target=30, window_fraction=1.0, kind="fiber"
        )
        self.assertEqual(fiber["band"], "red")
        self.assertEqual(fiber["side"], "behind")
        sodium = pace_vs_expected(
            consumed=3000, target=2300, window_fraction=1.0, kind="sodium"
        )
        self.assertEqual(sodium["band"], "red")
        under_sugar = pace_vs_expected(
            consumed=20, target=50, window_fraction=1.0, kind="sugar"
        )
        self.assertEqual(under_sugar["band"], "green")
        under_na = pace_vs_expected(
            consumed=1000, target=2300, window_fraction=1.0, kind="sodium"
        )
        self.assertEqual(under_na["band"], "green")

    def test_missing_logged_is_muted_not_zero(self):
        muted = micro_pace_vs_expected(
            consumed=None, target=30, window_fraction=0.5, kind="fiber"
        )
        self.assertEqual(muted["status"], "no_data")
        self.assertEqual(muted["band"], "muted")
        self.assertIsNone(muted["consumed"])
        no_tgt = micro_pace_vs_expected(
            consumed=None, target=None, window_fraction=0.5, kind="sugar"
        )
        self.assertEqual(no_tgt["status"], "no_target")
        logged_zero = micro_pace_vs_expected(
            consumed=0, target=30, window_fraction=1.0, kind="fiber"
        )
        self.assertEqual(logged_zero["consumed"], 0)
        self.assertEqual(logged_zero["side"], "behind")
        self.assertEqual(logged_zero["band"], "red")

    def test_payload_includes_micro_pace(self):
        wake = datetime(2026, 7, 26, 8, 0, 0, tzinfo=timezone.utc)
        # 11:30 PM: after the window closes, expected = full day target.
        now = datetime(2026, 7, 26, 23, 30, 0, tzinfo=timezone.utc)
        payload = build_calorie_bars_payload(
            today_consumed={
                "calories": 2000,
                "protein_g": 200,
                "carbs_g": 180,
                "fat_g": 55,
                "micros": {"fiber_g": 15, "sugar_g": 75, "sodium_mg": 3000},
            },
            targets={
                "calories": 2000,
                "protein_g": 200,
                "carbs_g": 180,
                "fat_g": 55,
                "fiber_g": 30,
                "sugar_g": 50,
                "sodium_mg": 2300,
            },
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": (wake + timedelta(hours=16)).isoformat(),
                "awake_budget_hours": 16,
            },
            now=now,
        )
        mp = payload["macro_pace"]
        self.assertEqual(mp["fiber_g"]["direction"], "floor")
        self.assertEqual(mp["fiber_g"]["band"], "red")
        self.assertEqual(mp["sugar_g"]["direction"], "limit")
        self.assertEqual(mp["sugar_g"]["band"], "red")
        self.assertEqual(mp["sodium_mg"]["direction"], "limit")
        self.assertEqual(mp["sodium_mg"]["band"], "red")
        self.assertEqual(mp["fiber_g"]["consumed"], 15)
        self.assertEqual(mp["window_macros"]["fiber_g"], 15)

    def test_payload_omits_fabricated_micros(self):
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 900, "protein_g": 80, "carbs_g": 60, "fat_g": 20},
            targets={"calories": 2100, "protein_g": 210, "fiber_g": 30},
        )
        fiber = payload["macro_pace"]["fiber_g"]
        self.assertEqual(fiber["status"], "no_data")
        self.assertEqual(fiber["band"], "muted")
        self.assertNotIn("fiber_g", payload["macro_pace"]["window_macros"])

    def test_micro_target_falls_back_to_recommended(self):
        payload = build_calorie_bars_payload(
            today_consumed={
                "calories": 900,
                "protein_g": 80,
                "micros": {"fiber_g": 15},
            },
            targets={"calories": 2100, "protein_g": 210},
            recommended_targets={"fiber_g": 30, "sugar_g": 50, "sodium_mg": 2300},
        )
        fiber = payload["macro_pace"]["fiber_g"]
        self.assertEqual(fiber["target"], 30)
        self.assertNotEqual(fiber["status"], "no_target")
        sugar = payload["macro_pace"]["sugar_g"]
        self.assertEqual(sugar["target"], 50)
        self.assertEqual(sugar["status"], "no_data")

    def test_applied_micro_wins_over_recommended(self):
        payload = build_calorie_bars_payload(
            today_consumed={"calories": 900, "micros": {"fiber_g": 10}},
            targets={"calories": 2100, "fiber_g": 40},
            recommended_targets={"fiber_g": 30},
        )
        self.assertEqual(payload["macro_pace"]["fiber_g"]["target"], 40)


class TestCivilDayVsPaceClocks(unittest.TestCase):
    def test_civil_day_macros_zero_missing_never_invent(self):
        self.assertEqual(
            civil_day_macros(None),
            {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0},
        )
        self.assertEqual(civil_day_macros({"calories": 800})["protein_g"], 0.0)
        self.assertEqual(civil_day_macros({"calories": "bad"})["calories"], 0.0)

    def test_pace_clock_copy_after_empty_and_fallbacks(self):
        self.assertEqual(
            pace_clock_copy("civil_day_after_empty"),
            "pace clock = calendar day (after bedtime)",
        )
        self.assertEqual(
            pace_clock_copy("civil_day_fallback"),
            "pace clock = calendar day (no wake yet)",
        )
        self.assertEqual(
            pace_clock_copy("civil_day_before_wake"),
            "pace clock = calendar day (no wake yet)",
        )
        self.assertEqual(pace_clock_copy("sleep_battery"), "pace clock = wake window")
        self.assertEqual(pace_clock_copy(""), "")

    def test_window_macros_match_civil_day_and_delta_stays_civil(self):
        """Pace, macros and in/out all use the civil date of now (t368u)."""
        local = datetime.now().astimezone().tzinfo or timezone.utc
        wake = datetime(2026, 7, 29, 12, 7, 0, tzinfo=local)
        bed = wake + timedelta(hours=16)
        now = datetime(2026, 7, 30, 0, 14, 0, tzinfo=local)
        logs = [
            FoodLogEntry(
                date="2026-07-29",
                name="Dinner",
                calories=900,
                protein_g=60,
                carbs_g=50,
                fat_g=30,
                time="21:00",
            ),
        ]
        payload = build_calorie_bars_payload(
            today_consumed={
                "calories": 200,
                "protein_g": 10,
                "carbs_g": 20,
                "fat_g": 5,
            },
            targets={
                "calories": 2000,
                "protein_g": 200,
                "carbs_g": 180,
                "fat_g": 55,
            },
            sleep_battery={
                "last_wake_at": wake.isoformat(),
                "empty_at": bed.isoformat(),
                "awake_budget_hours": 16,
            },
            calories_burned_today=1600,
            food_logs=logs,
            now=now,
        )
        mp = payload["macro_pace"]
        self.assertEqual(mp["intake_source"], "none")
        # July 30 00:14 has no logs. Yesterday's 21:00 dinner and the caller
        # 200 are not today's calendar-day intake.
        self.assertEqual(mp["window_macros"]["calories"], 0.0)
        self.assertEqual(mp["civil_day"]["calories"], 0.0)
        self.assertEqual(mp["civil_day"]["protein_g"], 0.0)
        self.assertEqual(mp["calories"]["consumed"], 0.0)
        self.assertEqual(mp["window_macros"]["calories"], mp["civil_day"]["calories"])
        self.assertEqual(payload["delta"]["intake"], 0.0)
        self.assertEqual(payload["delta"]["burned"], 1600.0)
        self.assertEqual(payload["pacing"]["consumed"], 0.0)
        self.assertEqual(mp["window_state"], "before")


class TestCalorieBarCardLayout(unittest.TestCase):
    def test_pacing_and_delta_meta_are_card_footers(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        css = (root / "static" / "styles.css").read_text(encoding="utf-8")

        pace = html[
            html.find('id="calorie-pacing-section"') : html.find(
                'id="calorie-delta-section"'
            )
        ]
        delta = html[
            html.find('id="calorie-delta-section"') : html.find('id="nutrition-stats"')
        ]
        pace_header = pace[pace.find("calorie-bar-header") : pace.find("pace-track")]
        delta_header = delta[delta.find("calorie-bar-header") : delta.find("delta-track")]

        self.assertNotIn("calorie-pacing-meta", pace_header)
        self.assertNotIn("calorie-delta-meta", delta_header)
        self.assertGreater(
            pace.find('id="calorie-pacing-meta"'),
            pace.find('id="calorie-pacing-summary"'),
        )
        self.assertGreater(
            delta.find('id="calorie-delta-meta"'),
            delta.find('id="calorie-delta-summary"'),
        )
        self.assertIn("calorie-bar-footer", pace)
        self.assertIn("calorie-bar-footer", delta)
        self.assertIn(".calorie-bar-footer", css)
        # Hydration footer still last in its own card.
        self.assertGreater(
            html.find('id="hydration-pacing-meta"'),
            html.find('id="hydration-pacing-summary"'),
        )

    def test_today_so_far_copy_separates_pace_from_calendar_day(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        so_far = html[
            html.find('id="today-so-far-card"') : html.find('id="meal-plan-card"')
        ]
        tiles = html[
            html.find('id="nutrition-stats"') : html.find('id="nutrition-micros"')
        ]
        delta = html[
            html.find('id="calorie-delta-section"') : html.find('id="nutrition-stats"')
        ]
        self.assertIn("Logged this calendar day", so_far)
        self.assertIn("midnight → midnight", so_far)
        self.assertIn("7:00 AM–11:00 PM ET", so_far)
        self.assertNotIn("waking day", so_far)
        self.assertNotIn("wake → sleep", so_far)
        self.assertNotIn("eating window", so_far)
        self.assertIn("target hit %", so_far)
        self.assertIn("Logged today · calendar day", delta)
        self.assertNotIn("waking day", tiles)
        self.assertNotIn('macro-split-k">Today<', tiles)
        self.assertIn("calendar day", delta)
        self.assertNotIn("waking day", delta)
        self.assertIn("paceRowIntake", js)
        self.assertIn("formatLoggedTodayCalendarLine", js)
        self.assertIn("logged this calendar day", js)
        self.assertNotIn("logged this waking day", js)
        self.assertIn("target hit", js)
        # Pace rows paint pace.consumed (calendar day, same as Logged today)
        progress = js.split("function progressRow", 1)[1].split(
            "function fillMacroSplit", 1
        )[0]
        self.assertIn("paceRowIntake(pace, consumed)", progress)
        self.assertIn("fmtNum(intake)", progress)
        self.assertNotIn("fmtNum(consumed)", progress)
        self.assertIn("target hit", progress)

    def test_delta_bar_paints_phase_tone_from_server_color(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        css = (root / "static" / "styles.css").read_text(encoding="utf-8")
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        block = js.split("// —— In/out delta bar", 1)[1].split(
            "function hydrateTargetsForm", 1
        )[0]
        self.assertIn("applyDeltaTone", block)
        self.assertIn("delta.color", block)
        self.assertIn("band-${", block)
        self.assertIn("target_delta", block)
        self.assertIn("data-tone", block)
        # Raw delta stays in the summary; color is the judgment layer.
        self.assertIn("delta.summary", block)
        self.assertIn(".delta-fill.delta-left.band-green", css)
        self.assertIn(".delta-fill.delta-right.band-red", css)
        self.assertIn("band-amber", css)
        self.assertIn("/history-sets.js?v=lift-rx-1", html)
        self.assertIn("recipe-planner-1288-2", html)
        legend = js.split("function renderTargetsAndRemaining", 1)[1].split(
            "function renderFoodLogsToday", 1
        )[0]
        self.assertIn("calendar-day intake", legend)
        self.assertNotIn("waking-day intake", legend)
        self.assertNotIn("wake → sleep", legend)
        self.assertIn("Window opens 7:00 AM ET", legend)
        self.assertIn("7:00 AM–11:00 PM window", legend)
        self.assertIn("formatLoggedTodayCalendarLine", legend)
        self.assertIn("civil_day", legend)
        # In/out delta stays civil day and is labeled as such
        bars = js.split("function renderCalorieBars", 1)[1].split(
            "function renderTargetsAndRemaining", 1
        )[0]
        self.assertIn("calendarDayPaceBits(win)", bars)
        self.assertIn("delta.intake", bars)
        self.assertNotIn("waking_day_consumed", bars)
        self.assertNotIn("bed ~", bars)

    def test_today_so_far_renders_micro_pace_rows(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        html = (root / "static" / "index.html").read_text(encoding="utf-8")
        legend = js.split("function renderTargetsAndRemaining", 1)[1].split(
            "function renderFoodLogsToday", 1
        )[0]
        self.assertIn('progressRow("Fiber"', legend)
        self.assertIn('progressRow("Sugar"', legend)
        self.assertIn('progressRow("Salt (sodium)"', legend)
        row = js.split("function progressRow", 1)[1]
        self.assertIn('kind === "sodium"', row)
        self.assertIn("if (resolved == null) return \"\"", row)
        so_far = html[
            html.find('id="today-so-far-card"') : html.find('id="meal-plan-card"')
        ]
        self.assertIn('id="macro-pace-bars"', so_far)
        micros = html[
            html.find('id="nutrition-micros"') : html.find('id="today-so-far-card"')
        ]
        self.assertIn("nutrition-micros", micros)

    def test_js_helpers_keep_window_intake_off_civil_totals(self):
        root = Path(__file__).resolve().parents[1]
        script = root / "tests" / "pace_civil_day_labels.js"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(root),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok pace-civil-day-labels", proc.stdout)


if __name__ == "__main__":
    unittest.main()
