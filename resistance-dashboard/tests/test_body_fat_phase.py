"""Body-fat median phase flip. Auto-apply goes through the real target writers."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import body_fat_phase as bf
from rt_dashboard.coach_steps import clear_rules_cache
from rt_dashboard.cut_coach import agent_coach_card_body, agent_phase_body, coach_card_for_payload

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
APP = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
PHASE_SRC = (ROOT / "body_fat_phase.py").read_text(encoding="utf-8")
SERVER = (ROOT / "server.py").read_text(encoding="utf-8")

# 11/6–11/9 snapshot. Twins share a whole second and differ only in the fraction.
NOV_FIXTURE = [
    {"date": "2026-11-06", "percentage": 10.4, "recorded_at": "2026-11-06T12:00:00.100Z"},
    {"date": "2026-11-06", "percentage": 10.4, "recorded_at": "2026-11-06T12:00:00.900Z"},
    {"date": "2026-11-07", "percentage": 10.6, "recorded_at": "2026-11-07T08:00:00.100Z"},
    {"date": "2026-11-07", "percentage": 10.6, "recorded_at": "2026-11-07T08:00:00.400Z"},
    {"date": "2026-11-07", "percentage": 10.6, "recorded_at": "2026-11-07T15:00:00Z"},
    {"date": "2026-11-07", "percentage": 10.2, "recorded_at": "2026-11-07T18:00:00.100Z"},
    {"date": "2026-11-07", "percentage": 10.2, "recorded_at": "2026-11-07T18:00:00.200Z"},
    {"date": "2026-11-07", "percentage": 10.2, "recorded_at": "2026-11-07T18:00:00.300Z"},
    {"date": "2026-11-08", "percentage": 9.9, "recorded_at": "2026-11-08T12:00:00Z"},
    {"date": "2026-11-09", "percentage": 10.3, "recorded_at": "2026-11-09T12:00:00Z"},
]

CUT_LIVE = {"phase": "cut", "calories": 1875, "protein_g": 160, "carbs_g": 180, "fat_g": 55}


def _days(start: str, n: int) -> list[str]:
    d0 = datetime.strptime(start, "%Y-%m-%d")
    return [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]


def _series(start: str, n: int, value: float) -> list[dict]:
    return [
        {"date": day, "percentage": value, "recorded_at": f"{day}T12:00:00Z"}
        for day in _days(start, n)
    ]


def _readings(day: str, n: int, value: float) -> list[dict]:
    return [
        {"date": day, "percentage": value, "recorded_at": f"{day}T12:00:{i:02d}Z"}
        for i in range(n)
    ]


class WindowMath(unittest.TestCase):
    def test_same_day_readings_both_count(self):
        rows = [
            {"date": "2026-11-08", "percentage": 8, "recorded_at": "2026-11-08T08:00:00Z"},
            {"date": "2026-11-08", "percentage": 12, "recorded_at": "2026-11-08T18:00:00Z"},
        ]
        stats = bf.window_stats(rows, "2026-11-08")
        self.assertEqual(stats["n_readings"], 2)
        self.assertAlmostEqual(stats["median"], 10.0)

    def test_twins_count_once(self):
        rows = [
            {"date": "2026-11-08", "percentage": 10.4, "recorded_at": "2026-11-08T12:00:00.100Z"},
            {"date": "2026-11-08", "percentage": 10.4, "recorded_at": "2026-11-08T12:00:00.900Z"},
            {"date": "2026-11-08", "percentage": 12, "recorded_at": "2026-11-08T18:00:00Z"},
        ]
        stats = bf.window_stats(rows, "2026-11-08")
        self.assertEqual(stats["n_readings"], 2)
        self.assertAlmostEqual(stats["median"], 11.2)

    def test_empty_window_is_not_zero(self):
        stats = bf.window_stats([], "2026-11-08")
        self.assertIsNone(stats["median"])
        self.assertNotEqual(stats["median"], 0)
        self.assertTrue(stats["thin"])

    def test_missing_days_are_not_zero_filled(self):
        rows = [
            {"date": "2026-11-02", "percentage": 10, "recorded_at": "2026-11-02T12:00:00Z"},
            {"date": "2026-11-08", "percentage": 20, "recorded_at": "2026-11-08T12:00:00Z"},
        ]
        stats = bf.window_stats(rows, "2026-11-08")
        self.assertAlmostEqual(stats["median"], 15.0)
        self.assertEqual(stats["n_readings"], 2)
        self.assertEqual(stats["n_days"], 2)
        self.assertTrue(stats["thin"])

    def test_four_readings_on_one_day_are_countable(self):
        rows = _readings("2026-11-08", 4, 10.0)
        stats = bf.window_stats(rows, "2026-11-08")
        self.assertEqual(stats["n_readings"], 4)
        self.assertEqual(stats["n_days"], 1)
        self.assertFalse(stats["thin"])
        self.assertTrue(bf.window_stats(_readings("2026-11-08", 3, 10.0), "2026-11-08")["thin"])

    def test_logged_zero_counts_and_out_of_range_does_not(self):
        rows = [
            {"date": "2026-11-08", "percentage": 0, "recorded_at": "2026-11-08T08:00:00Z"},
            {"date": "2026-11-08", "percentage": 20, "recorded_at": "2026-11-08T18:00:00Z"},
            {"date": "2026-11-08", "percentage": -1, "recorded_at": "2026-11-08T09:00:00Z"},
            {"date": "2026-11-08", "percentage": 140, "recorded_at": "2026-11-08T10:00:00Z"},
        ]
        stats = bf.window_stats(rows, "2026-11-08")
        self.assertEqual(stats["n_readings"], 2)
        self.assertAlmostEqual(stats["median"], 10.0)

    def test_dst_window_is_seven_civil_days(self):
        stats = bf.window_stats(
            [{"date": "2026-10-27", "percentage": 14, "recorded_at": "2026-10-27T12:00:00Z"}],
            "2026-11-02",
        )
        self.assertEqual(stats["window_start"], "2026-10-27")
        self.assertEqual(stats["window_end"], "2026-11-02")
        self.assertEqual(stats["n_readings"], 1)


class CountedRule(unittest.TestCase):
    def test_fourteen_counted_days_flip_and_thirteen_hold(self):
        rows = _series("2026-10-01", 40, 7.0)
        end = rows[-1]["date"]
        flipped = bf.evaluate(rows, as_of=end, phase="cut")
        self.assertEqual(flipped["counted"], 14)
        self.assertEqual(flipped["hits"], 14)
        self.assertEqual(flipped["hits_needed"], 12)
        self.assertTrue(flipped["should_flip"])
        self.assertEqual(flipped["status"], "flip")
        self.assertAlmostEqual(flipped["median_7d"], 7.0)
        self.assertAlmostEqual(flipped["median_14d"], 7.0)
        self.assertEqual(flipped["phase"], "cut")
        short = _series("2026-10-29", 16, 7.0)
        held = bf.evaluate(short, as_of=short[-1]["date"], phase="cut")
        self.assertEqual(held["counted"], 13)
        self.assertEqual(held["hits"], 13)
        self.assertFalse(held["should_flip"])
        self.assertEqual(held["status"], "hold")
        self.assertIsNone(held["median_14d"])

    def test_day_13_outlier_does_not_reset(self):
        """One counted day above 7.5% is a miss. The other 13 still count, and 13 >= 12 flips."""
        today = "2026-11-20"
        hist_end = bf.add_days(today, -7)
        rows = _series(bf.add_days(hist_end, -40), 41, 7.0) + _readings(today, 4, 12.0)
        self.assertEqual(rows[-5]["date"], hist_end)
        out = bf.evaluate(rows, as_of=today, phase="cut")
        self.assertEqual(out["counted"], 14)
        self.assertEqual(out["hits"], 13)
        self.assertNotEqual(out["hits"], 0)
        misses = [row for row in out["counted_days"] if not row["past"]]
        self.assertEqual([row["date"] for row in misses], [today])
        self.assertAlmostEqual(misses[0]["median"], 12.0)
        self.assertAlmostEqual(out["median_14d"], 7.0)
        self.assertTrue(out["should_flip"])
        self.assertEqual(out["status"], "flip")

    def test_eleven_hits_hold_without_resetting(self):
        end = "2026-11-20"
        low_end = bf.add_days(end, -10)
        rows = _series(bf.add_days(low_end, -30), 31, 7.0)
        for day in (bf.add_days(end, -2), bf.add_days(end, -1), end):
            rows.extend(_readings(day, 4, 12.0))
        out = bf.evaluate(rows, as_of=end, phase="cut")
        self.assertEqual(out["counted"], 14)
        self.assertEqual(out["hits"], 11)
        self.assertGreater(out["hits"], 0)
        self.assertFalse(out["should_flip"])
        self.assertEqual(out["status"], "hold")

    def test_thin_day_pauses_and_the_window_stretches(self):
        rows = [row for row in _series("2026-09-01", 70, 7.0) if row["date"] not in set(_days("2026-10-10", 8))]
        out = bf.evaluate(rows, as_of="2026-10-30", phase="cut")
        dates = [row["date"] for row in out["counted_days"]]
        self.assertTrue(bf.window_stats(rows, "2026-10-17")["thin"])
        self.assertNotIn("2026-10-17", dates)
        self.assertEqual(out["counted"], 14)
        self.assertEqual(out["hits"], 14)
        self.assertLess(dates[0], "2026-10-17")
        self.assertGreater(dates[-1], "2026-10-17")
        self.assertTrue(out["should_flip"])
        after_pause = [day for day in dates if day > "2026-10-20"]
        self.assertLess(len(after_pause), 14)

    def test_bulk_bound_is_twelve_point_five(self):
        rows = _series("2026-10-01", 40, 12.5)
        out = bf.evaluate(rows, as_of=rows[-1]["date"], phase="slow_bulk")
        self.assertEqual(out["phase"], "bulk")
        self.assertEqual(out["threshold_label"], bf.threshold_label("bulk"))
        self.assertEqual(out["threshold_label"], "Cut at >=12.5%")
        self.assertEqual(out["hits"], 14)
        self.assertTrue(out["should_flip"])
        flat = bf.evaluate(_series("2026-10-01", 40, 12.4), as_of=_days("2026-10-01", 40)[-1], phase="bulk")
        self.assertEqual(flat["hits"], 0)
        self.assertFalse(flat["should_flip"])
        self.assertEqual(flat["phase"], "bulk")

    def test_cut_bound_is_seven_point_five(self):
        self.assertEqual(bf.CUT_AT, 7.5)
        self.assertEqual(bf.BULK_AT, 12.5)
        self.assertEqual(bf.threshold_label("cut"), f"Bulk at <={bf.CUT_AT:.1f}%")
        self.assertEqual(bf.threshold_label("bulk"), f"Cut at >={bf.BULK_AT:.1f}%")
        self.assertEqual(bf.threshold_label("cut"), "Bulk at <=7.5%")
        self.assertEqual(bf.threshold_label("bulk"), "Cut at >=12.5%")
        rows = _series("2026-10-01", 40, 7.5)
        out = bf.evaluate(rows, as_of=rows[-1]["date"], phase="cut")
        self.assertEqual(out["threshold_label"], bf.threshold_label("cut"))
        self.assertEqual(out["threshold_label"], "Bulk at <=7.5%")
        self.assertEqual(out["hits"], 14)
        self.assertTrue(out["should_flip"])
        for value in (7.6, 9.5, 10.0):
            miss = bf.evaluate(_series("2026-10-01", 40, value), as_of=_days("2026-10-01", 40)[-1], phase="cut")
            self.assertEqual(miss["hits"], 0, value)
            self.assertFalse(miss["should_flip"], value)
            self.assertEqual(miss["phase"], "cut")

    def test_anchor_drops_days_on_and_before_the_flip(self):
        rows = _series("2026-10-01", 40, 7.0)
        end = rows[-1]["date"]
        out = bf.evaluate(rows, as_of=end, phase="cut", anchor=end)
        self.assertEqual(out["counted"], 0)
        self.assertFalse(out["should_flip"])
        nxt = bf.add_days(end, 1)
        later = bf.evaluate(rows + _series(nxt, 1, 7.0), as_of=nxt, phase="bulk", anchor=end)
        self.assertTrue(all(row["date"] > end for row in later["counted_days"]))
        self.assertLess(later["counted"], 14)
        self.assertFalse(later["should_flip"])


class _WriterCase(unittest.TestCase):
    def setUp(self):
        clear_rules_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {
                "FITDASH_COACH_STATE_DIR": self.tmp.name,
                "LOCAL_WORKSPACE_DIR": self.tmp.name,
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
            },
        )
        self.env.start()
        import rt_dashboard.nutrition_store as ns

        self.ns = ns
        self.write_calls = []
        self.persist_calls = []
        real_write = ns.applied_targets_write
        real_persist = ns.persist_targets

        def spy_write(*args, **kwargs):
            self.write_calls.append(kwargs.get("message"))
            return real_write(*args, **kwargs)

        def spy_persist(*args, **kwargs):
            self.persist_calls.append(kwargs.get("message"))
            return real_persist(*args, **kwargs)

        self.patches = [
            mock.patch.object(ns, "applied_targets_write", spy_write),
            mock.patch.object(ns, "persist_targets", spy_persist),
            mock.patch("rt_dashboard.turso_http.connect", side_effect=AssertionError("turso")),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.env.stop()
        self.tmp.cleanup()
        clear_rules_cache()

    def _targets(self) -> dict:
        path = Path(self.tmp.name) / "fitness" / "nutrition" / "targets.json"
        self.assertTrue(path.is_file(), "applied_targets_write did not land a targets file")
        return json.loads(path.read_text(encoding="utf-8"))


class AutoApply(_WriterCase):
    def test_module_calls_the_real_target_writers(self):
        self.assertIn("applied_targets_write", PHASE_SRC)
        self.assertIn("persist_targets", PHASE_SRC)
        self.assertIn("update_targets", PHASE_SRC)
        self.assertIn("record_manual_flip", SERVER)
        self.assertIn('base["phase"] = raw_phase', SERVER)

    def test_cut_to_bulk_writes_maintenance_then_plus_200_on_day_14(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        first = bf.run_phase(
            rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True
        )
        self.assertEqual(first["status"], "flipped")
        self.assertEqual(first["phase_label"], "BULK")
        report = first["phase_report"]
        self.assertEqual(report["phase"], "bulk")
        self.assertTrue(report["flip_applied"])
        self.assertEqual(report["flip_date"], as_of)
        self.assertEqual(report["flip_trigger"], "auto")
        self.assertFalse(report["thin"])
        self.assertFalse(report["paused"])
        self.assertGreaterEqual(report["hits"], 12)
        self.assertEqual(report["hits_needed"], 12)
        self.assertEqual(report["counted"], 14)
        self.assertEqual(report["counted_needed"], 14)
        self.assertEqual(report["targets"]["calories"], 2318)
        self.assertEqual(report["targets"]["protein_g"], 170)
        self.assertEqual(report["targets"]["carbs_g"], 263)
        self.assertEqual(report["targets"]["fat_g"], 65)
        self.assertEqual(report["targets"]["phase"], "slow_bulk")
        self.assertEqual(first["banner"]["text"], f"Phase switched to BULK on {as_of}")
        written = self._targets()
        self.assertEqual(written["phase"], "slow_bulk")
        self.assertEqual(written["calories"], 2318)
        self.assertEqual(written["protein_g"], 170)
        self.assertEqual(written["fat_g"], 65)
        self.assertEqual(written["carbs_g"], 263)
        self.assertEqual(len(self.write_calls), 1)
        self.assertEqual(len(self.persist_calls), 1)
        self.assertIn("cut to bulk", self.write_calls[0])

        again = bf.run_phase(
            rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True
        )
        self.assertFalse(again["applied"])
        self.assertEqual(len(self.write_calls), 1)
        self.assertEqual(again["anchor"], as_of)

        nxt = bf.add_days(as_of, 1)
        nxt_rows = rows + _series(nxt, 1, 7.0)
        following = bf.run_phase(
            nxt_rows,
            as_of=nxt,
            phase="slow_bulk",
            tdee=2318,
            applied={"phase": "slow_bulk", "calories": 2318, "protein_g": 170, "carbs_g": 263, "fat_g": 65},
            user_id="u",
            apply=True,
        )
        self.assertEqual(following["phase"], "bulk")
        self.assertFalse(following["should_flip"])
        self.assertFalse(following["applied"])
        self.assertEqual(len(self.write_calls), 1)
        self.assertTrue(all(row["date"] > as_of for row in following["counted_days"]))

        day14 = bf.add_days(as_of, 14)
        ramped = bf.run_phase(
            rows,
            as_of=day14,
            phase="slow_bulk",
            tdee=3000,
            applied={"phase": "slow_bulk", "calories": 2318, "protein_g": 170, "carbs_g": 263, "fat_g": 65},
            user_id="u",
            apply=True,
        )
        self.assertEqual(ramped["status"], "ramp")
        self.assertTrue(ramped["applied"])
        stepped = self._targets()
        self.assertEqual(stepped["calories"], 2500)
        self.assertEqual(stepped["protein_g"], 170)
        self.assertEqual(stepped["fat_g"], 65)
        self.assertEqual(stepped["carbs_g"], 309)
        self.assertEqual(stepped["phase"], "slow_bulk")
        self.assertEqual(len(self.write_calls), 2)
        self.assertIn("TDEE+200", self.write_calls[1])

        repeat = bf.run_phase(
            rows,
            as_of=day14,
            phase="slow_bulk",
            tdee=3000,
            applied=stepped,
            user_id="u",
            apply=True,
        )
        self.assertFalse(repeat["applied"])
        self.assertEqual(len(self.write_calls), 2)
        self.assertEqual(self._targets()["calories"], 2500)

    def test_bulk_to_cut_restores_stored_cut_targets(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        bf.run_phase(rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True)
        high = _series(bf.add_days(as_of, 1), 30, 16.0)
        end = high[-1]["date"]
        back = bf.run_phase(
            rows + high,
            as_of=end,
            phase="slow_bulk",
            tdee=2318,
            applied={"phase": "slow_bulk", "calories": 2318, "protein_g": 170, "carbs_g": 263, "fat_g": 65},
            user_id="u",
            apply=True,
        )
        self.assertEqual(back["status"], "flipped")
        self.assertEqual(back["phase"], "cut")
        self.assertEqual(back["banner"]["text"], f"Phase switched to CUT on {end}")
        restored = self._targets()
        self.assertEqual(restored["phase"], "cut")
        self.assertEqual(restored["calories"], 1875)
        self.assertEqual(restored["protein_g"], 160)
        self.assertEqual(restored["carbs_g"], 180)
        self.assertEqual(restored["fat_g"], 55)

    def test_two_requests_same_day_write_once(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        barrier = threading.Barrier(2)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                bf.run_phase(
                    rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="race", apply=True
                )
            except Exception as exc:  # noqa: BLE001 - fail the assertion below
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        phase_events = [
            row for row in bf._file_load() if row.get("kind") == "phase" and row.get("user_id") == "race"
        ]
        self.assertEqual(len(phase_events), 1)
        self.assertEqual(phase_events[0]["trigger"], "auto")
        self.assertEqual(len(self.write_calls), 1)
        self.assertEqual(self._targets()["phase"], "slow_bulk")
        self.assertEqual(self._targets()["calories"], 2318)

    def test_manual_override_logs_and_resets_the_count(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        event = bf.record_manual_flip(
            previous=dict(CUT_LIVE),
            updated={"phase": "slow_bulk", "calories": 2200, "protein_g": 170, "carbs_g": 230, "fat_g": 60},
            user_id="u",
            as_of=as_of,
        )
        self.assertEqual(event["trigger"], "manual")
        self.assertEqual(event["old_phase"], "cut")
        self.assertEqual(event["date"], as_of)
        self.assertEqual(self.write_calls, [])
        self.assertEqual(self.persist_calls, [])
        view = bf.run_phase(
            rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True
        )
        self.assertEqual(view["anchor"], as_of)
        self.assertEqual(view["counted"], 0)
        self.assertFalse(view["applied"])
        self.assertEqual(self.write_calls, [])
        logged = bf.load_events("u")
        self.assertEqual([row["trigger"] for row in logged], ["manual"])

    def test_disable_flag_blocks_the_write(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        with mock.patch.object(bf, "auto_flip_enabled", return_value=False):
            view = bf.run_phase(
                rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True
            )
        self.assertEqual(view["status"], "disabled")
        self.assertTrue(view["should_flip"])
        self.assertFalse(view["applied"])
        self.assertEqual(self.write_calls, [])
        self.assertFalse((Path(self.tmp.name) / "fitness" / "nutrition" / "targets.json").exists())

    def test_missing_tdee_does_not_invent_calories(self):
        rows = _series("2026-10-01", 40, 7.0)
        view = bf.run_phase(
            rows, as_of=rows[-1]["date"], phase="cut", tdee=None, applied=dict(CUT_LIVE), user_id="u", apply=True
        )
        self.assertEqual(view["status"], "hold")
        self.assertIn("TDEE", view["note"])
        self.assertEqual(self.write_calls, [])

    def test_banner_lasts_seven_days_and_can_be_dismissed(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        bf.run_phase(rows, as_of=as_of, phase="cut", tdee=2318, applied=dict(CUT_LIVE), user_id="u", apply=True)
        shown = bf.run_phase(
            rows, as_of=bf.add_days(as_of, 7), phase="slow_bulk", tdee=2318, applied={"phase": "slow_bulk"}, user_id="u", apply=False
        )
        self.assertEqual(shown["banner"]["text"], f"Phase switched to BULK on {as_of}")
        self.assertEqual(shown["last_flip"]["trigger"], "auto")
        hidden = bf.run_phase(
            rows, as_of=bf.add_days(as_of, 8), phase="slow_bulk", tdee=2318, applied={"phase": "slow_bulk"}, user_id="u", apply=False
        )
        self.assertIsNone(hidden["banner"])
        self.assertEqual(bf.dismiss_bf_banner(user_id="u", as_of=as_of)["dismissed"], True)
        dismissed = bf.run_phase(
            rows, as_of=as_of, phase="slow_bulk", tdee=2318, applied={"phase": "slow_bulk"}, user_id="u", apply=False
        )
        self.assertIsNone(dismissed["banner"])
        self.assertEqual(dismissed["last_flip"]["date"], as_of)

    def test_dry_run_on_november_fixture_holds_and_writes_nothing(self):
        deduped = bf.dedupe_twins(bf.measurements(NOV_FIXTURE))
        self.assertEqual(len(deduped), 6)
        self.assertEqual(len({row["date"] for row in deduped}), 4)
        values = sorted(row["percentage"] for row in deduped)
        self.assertAlmostEqual(bf._median(values), 10.35)
        for day in ("2026-11-09", "2026-11-10"):
            view = bf.run_phase(
                NOV_FIXTURE,
                as_of=day,
                phase="cut",
                tdee=2318,
                applied={"phase": "cut", "calories": 2000, "protein_g": 170, "carbs_g": 195, "fat_g": 60},
                user_id="dry",
                apply=True,
            )
            self.assertEqual(view["phase"], "cut")
            self.assertEqual(view["status"], "hold")
            self.assertFalse(view["thin"])
            self.assertEqual(view["n_readings_7d"], 6)
            self.assertEqual(view["n_days_7d"], 4)
            self.assertAlmostEqual(view["median_7d"], 10.35)
            self.assertEqual(view["hits"], 0)
            self.assertFalse(view["should_flip"])
            self.assertFalse(view["applied"])
            self.assertIsNone(view["new_targets"])
        self.assertEqual(self.write_calls, [])
        self.assertEqual(self.persist_calls, [])
        self.assertFalse((Path(self.tmp.name) / "fitness" / "nutrition" / "targets.json").exists())
        self.assertFalse(bf._log_path().is_file())


class _Cursor:
    def __init__(self, rows):
        self._rows = list(rows)
        self._i = 0

    def fetchone(self):
        if self._i >= len(self._rows):
            return None
        row = self._rows[self._i]
        self._i += 1
        return row

    def fetchall(self):
        rows = self._rows[self._i :]
        self._i = len(self._rows)
        return rows


class _FakeTurso:
    """In-memory bf_phase_flips table. No network."""

    def __init__(self):
        self.rows = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=()):
        text = " ".join(str(sql).split()).lower()
        if text.startswith("create"):
            return _Cursor([])
        if text.startswith("insert"):
            uid, key, payload, created = params
            self.rows.setdefault((uid, key), {"payload": payload, "created_at": created})
            return _Cursor([])
        if text.startswith("update"):
            payload, uid, key = params
            if (uid, key) in self.rows:
                self.rows[(uid, key)]["payload"] = payload
            return _Cursor([])
        if text.startswith("delete"):
            uid, key = params
            self.rows.pop((uid, key), None)
            return _Cursor([])
        if text.startswith("select") and "flip_key = ?" in text:
            uid, key = params
            row = self.rows.get((uid, key))
            return _Cursor([] if row is None else [{"payload": row["payload"]}])
        if text.startswith("select"):
            uid = params[0]
            found = [row for (user, _key), row in self.rows.items() if user == uid]
            found.sort(key=lambda row: row["created_at"])
            return _Cursor([{"payload": row["payload"]} for row in found])
        raise AssertionError(sql)


class ManualFlipTurso(_WriterCase):
    def setUp(self):
        super().setUp()
        self.turso = _FakeTurso()
        # The base case empties Turso and forbids connect(). This test turns
        # the live path on and serves it from memory.
        os.environ["TURSO_DATABASE_URL"] = "libsql://bf-phase.test"
        os.environ["TURSO_AUTH_TOKEN"] = "test-token"
        self.patches[2].stop()
        self.patches.pop(2)
        self._connect = mock.patch(
            "rt_dashboard.turso_http.connect",
            side_effect=lambda: self.turso,
        )
        self._connect.start()

    def tearDown(self):
        self._connect.stop()
        super().tearDown()

    def test_manual_flip_persists_a_turso_row_that_anchors_auto(self):
        rows = _series("2026-10-01", 40, 7.0)
        as_of = rows[-1]["date"]
        event = bf.record_manual_flip(
            previous=dict(CUT_LIVE),
            updated={"phase": "slow_bulk", "calories": 2200, "protein_g": 170, "carbs_g": 230, "fat_g": 60},
            user_id="manual-user",
            as_of=as_of,
        )
        self.assertEqual(len(self.turso.rows), 1)
        stored = json.loads(next(iter(self.turso.rows.values()))["payload"])
        self.assertEqual(stored["trigger"], "manual")
        self.assertEqual(stored["date"], as_of)
        self.assertEqual(stored["old_phase"], "cut")
        self.assertTrue(stored.get("claim_token"))
        self.assertEqual(event.get("claim_token"), stored["claim_token"])
        # Drop the local file. load_events must still see the Turso row.
        bf._log_path().unlink()
        loaded = bf.load_events("manual-user")
        self.assertEqual([row.get("trigger") for row in loaded], ["manual"])
        self.assertEqual(loaded[0]["date"], as_of)
        view = bf.run_phase(
            rows,
            as_of=as_of,
            phase="cut",
            tdee=2318,
            applied=dict(CUT_LIVE),
            user_id="manual-user",
            apply=True,
        )
        self.assertEqual(view["anchor"], as_of)
        self.assertEqual(view["counted"], 0)
        self.assertFalse(view["applied"])
        self.assertEqual(self.write_calls, [])


class RulesFlag(unittest.TestCase):
    def test_auto_flip_defaults_on_and_reads_the_json_flag(self):
        for path in (
            ROOT / "fitness" / "coach" / "coach_rules.json",
            REPO / "fitness" / "coach" / "coach_rules.json",
        ):
            self.assertTrue(json.loads(path.read_text(encoding="utf-8"))["bf_auto_flip"])
        self.assertTrue(bf.auto_flip_enabled())
        with mock.patch("rt_dashboard.coach_steps.read_json", return_value={"bf_auto_flip": False}):
            self.assertFalse(bf.auto_flip_enabled())
        with mock.patch("rt_dashboard.coach_steps.read_json", return_value={}):
            self.assertTrue(bf.auto_flip_enabled())
        with mock.patch("rt_dashboard.coach_steps.read_json", return_value=None):
            self.assertTrue(bf.auto_flip_enabled())


class CoachCardPayload(_WriterCase):
    def test_hold_fixture_is_on_the_card_and_writes_nothing(self):
        payload = {
            "meta": {"local_today": "2026-11-10", "user_id": "card"},
            "health": {"body_fat": NOV_FIXTURE, "weight": [], "nutrition": [], "steps": []},
            "nutrition_store": {
                "targets": {"phase": "cut", "calories": 2000, "protein_g": 170, "carbs_g": 195, "fat_g": 60}
            },
        }
        card = coach_card_for_payload(payload, as_of="2026-11-10")
        phase = card["bf_phase"]
        self.assertEqual(phase["status"], "hold")
        self.assertEqual(phase["phase"], "cut")
        self.assertEqual(phase["phase_label"], "CUT")
        self.assertAlmostEqual(phase["median_7d"], 10.35)
        self.assertFalse(phase["thin"])
        self.assertEqual(phase["hits"], 0)
        self.assertEqual(phase["hits_needed"], 12)
        self.assertIsNone(phase["median_14d"])
        report = phase["phase_report"]
        self.assertEqual(report["phase"], "cut")
        self.assertAlmostEqual(report["median_7d"], 10.35)
        self.assertEqual(report["hits"], 0)
        self.assertEqual(report["counted"], 4)
        self.assertIsNone(report["median_14d"])
        self.assertFalse(report["thin"])
        self.assertFalse(report["paused"])
        self.assertFalse(report["flip_applied"])
        self.assertIsNone(report["flip_date"])
        self.assertEqual(report["targets"]["calories"], 2000)
        self.assertEqual(report["targets"]["protein_g"], 170)
        self.assertEqual(report["targets"]["carbs_g"], 195)
        self.assertEqual(report["targets"]["fat_g"], 60)
        self.assertEqual(card["phase_report"], report)
        api = agent_phase_body(payload, as_of="2026-11-10")
        card_api = agent_coach_card_body(payload, as_of="2026-11-10")
        for key in (
            "phase", "median_7d", "hits", "hits_needed", "counted", "counted_needed",
            "median_14d", "thin", "paused", "flip_applied", "flip_date", "targets",
        ):
            self.assertEqual(api[key], report[key], key)
            self.assertEqual(card_api["phase_report"][key], report[key], key)
            self.assertEqual(card_api["coach_card"]["phase_report"][key], report[key], key)
        self.assertIn("<=7.5%", phase["threshold_label"])
        self.assertIsNone(phase["last_flip"])
        self.assertEqual(self.write_calls, [])
        self.assertEqual(payload["nutrition_store"]["targets"]["calories"], 2000)
        self.assertEqual(payload["nutrition_store"]["targets"]["phase"], "cut")

    def test_flip_updates_the_payload_targets_from_the_live_tdee(self):
        payload = {
            "meta": {"local_today": "2026-11-09", "user_id": "card"},
            "health": {"body_fat": _series("2026-10-01", 40, 7.0), "weight": [], "nutrition": [], "steps": []},
            "nutrition_store": {"targets": dict(CUT_LIVE)},
        }
        as_of = payload["health"]["body_fat"][-1]["date"]
        self.assertEqual(as_of, "2026-11-09")
        # No weigh-ins: the coach card has no live TDEE, so it must not invent calories.
        held = coach_card_for_payload(payload, as_of=as_of)
        self.assertEqual(held["bf_phase"]["status"], "hold")
        self.assertIn("TDEE", held["bf_phase"]["note"])
        self.assertEqual(self.write_calls, [])
        self.assertEqual(payload["nutrition_store"]["targets"]["calories"], 1875)
        # The card passes weekly tdee into the same helper. 2318 is that live value.
        self.assertIn('tdee_block.get("tdee")', (ROOT / "rt_dashboard" / "cut_coach.py").read_text(encoding="utf-8"))
        view = bf.bf_phase_for_payload(payload, as_of=as_of, tdee=2318, user_id="card")
        self.assertEqual(view["status"], "flipped")
        self.assertEqual(payload["nutrition_store"]["targets"]["phase"], "slow_bulk")
        self.assertEqual(payload["nutrition_store"]["targets"]["calories"], 2318)
        self.assertEqual(payload["nutrition_store"]["targets"]["carbs_g"], 263)


class PhaseReportThin(_WriterCase):
    def test_thin_day_is_paused_and_records_no_flip(self):
        payload = {
            "meta": {"local_today": "2026-11-09", "user_id": "thin"},
            "health": {
                "body_fat": [
                    {"date": "2026-11-09", "percentage": 10.0, "recorded_at": "2026-11-09T08:00:00Z"},
                    {"date": "2026-11-09", "percentage": 10.2, "recorded_at": "2026-11-09T18:00:00Z"},
                ]
            },
            "nutrition_store": {
                "targets": {"phase": "cut", "calories": 1875, "protein_g": 160, "carbs_g": 180, "fat_g": 55}
            },
        }
        body = agent_phase_body(payload, as_of="2026-11-09")
        self.assertEqual(body["phase"], "cut")
        self.assertTrue(body["thin"])
        self.assertTrue(body["paused"])
        self.assertEqual(body["hits"], 0)
        self.assertEqual(body["counted"], 0)
        self.assertIsNone(body["median_14d"])
        self.assertFalse(body["flip_applied"])
        self.assertIsNone(body["flip_date"])
        self.assertEqual(body["targets"]["calories"], 1875)
        self.assertEqual(body["targets"]["protein_g"], 160)
        self.assertEqual(self.write_calls, [])
        card = agent_coach_card_body(payload, as_of="2026-11-09")
        self.assertEqual(card["phase_report"]["paused"], True)
        self.assertEqual(card["coach_card"]["phase_report"]["thin"], True)
        self.assertFalse(card["phase_report"]["flip_applied"])


class CoachCardUi(unittest.TestCase):
    def test_phase_card_shows_median_count_threshold_and_banners(self):
        # FF-4: one Phase check line replaces the avg/threshold/streak/median14/thin lines.
        self.assertIn('id="coach-bf-line"', HTML)
        for gone in ("coach-bf-avg", "coach-bf-threshold", "coach-bf-streak", "coach-bf-median14", "coach-bf-thin"):
            self.assertNotIn(f'id="{gone}"', HTML)
        self.assertIn('id="coach-bf-last"', HTML)
        self.assertIn('id="bf-phase-banner"', HTML)
        self.assertIn('id="bf-phase-banner-coach"', HTML)
        today = HTML[HTML.index('id="today-hub"'): HTML.index('id="today-hub"') + 2500]
        self.assertIn('id="bf-phase-banner"', today)
        self.assertNotIn('id="coach-bf-line"', today)
        proposal = HTML[HTML.index('id="coach-bf-proposal"'): HTML.index('id="coach-bf-proposal"') + 80]
        self.assertNotIn("<button", proposal)
        self.assertIn("api.coachLine(phaseCheck)", APP)
        pc_js = (Path(__file__).resolve().parents[1] / "static" / "phase-check.js").read_text(encoding="utf-8")
        self.assertIn("14-day body fat median", pc_js)
        self.assertIn("7-day median", pc_js)
        self.assertIn(" · held ", pc_js)
        self.assertIn("≤", pc_js)
        self.assertIn("≥", pc_js)
        self.assertIn("dismiss_bf_banner", APP)
        self.assertIn("Last flip:", APP)
        self.assertNotIn("Proposed: switch to BULK", APP)
        self.assertNotIn("Proposed: switch to CUT", APP)
        self.assertNotIn("paused: bulk", APP)
        self.assertNotIn("paused: bulk", HTML)


if __name__ == "__main__":
    unittest.main()
