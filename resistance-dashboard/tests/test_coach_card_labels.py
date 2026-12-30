"""Display labels on the weekly coach card match the actual week."""

import copy
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from rt_dashboard import coach_weekly as cw
from rt_dashboard.coach_steps import clear_rules_cache, load_rules
from rt_dashboard.cut_coach import coach_card_for_payload, decide, refresh_bands


class CoachCardLabels(unittest.TestCase):
    def setUp(self):
        clear_rules_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.store = {}
        self.overrides = {}
        patches = [
            mock.patch.dict(os.environ, {"FITDASH_COACH_STATE_DIR": self.tmp.name}),
            mock.patch("rt_dashboard.coaching_targets.load_overrides", side_effect=lambda *a, **k: dict(self.overrides)),
            mock.patch("rt_dashboard.coach_weekly.load_store", side_effect=lambda *a, **k: copy.deepcopy(self.store)),
            mock.patch("rt_dashboard.cut_coach._bf_phase_block", return_value=None),
            mock.patch("rt_dashboard.coach_weekly.save_store", side_effect=AssertionError("unexpected write")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def tearDown(self):
        clear_rules_cache()
        refresh_bands(load_rules())

    def direct(self, changes, *, steps=5003, phase="slow_bulk", target=9000):
        # decide() stores loss-positive rates; test inputs are actual weight changes.
        return decide(
            as_of="2026-12-30",
            state={"phase": phase, "kcal_target": 2000, "step_target": target},
            rules=load_rules(),
            weeks=[
                {"rate_pct": -change, "steps_avg": steps, "counted": True}
                for change in changes
            ],
        )

    def weekly(self, changes, *, steps=5003, incomplete_last=False, travel_last=False):
        start = datetime(2026, 11, 30)
        weights = [200.0]
        for change in changes:
            weights.append(weights[-1] * (1 + change / 100.0))
        weight, nutrition, step_rows = [], [], []
        for i, lbs in enumerate(weights):
            for j in range(7):
                day = (start + timedelta(days=7 * i + j)).strftime("%Y-%m-%d")
                if not (incomplete_last and i == len(weights) - 1 and j >= 3):
                    weight.append({"date": day, "weight_lbs": lbs})
                nutrition.append({"date": day, "calories": 2000, "protein_g": 180})
                # An earlier week exceeded the target in these tests.
                step_rows.append({"date": day, "steps": steps if i == len(weights) - 1 else 10000})
        today = (start + timedelta(days=7 * len(weights))).strftime("%Y-%m-%d")
        if travel_last:
            last = cw.last_completed_week_start(today)
            self.store = {"week_tags": {last: ["travel"]}}
        payload = {
            "meta": {"local_today": today},
            "health": {"weight": weight, "nutrition": nutrition, "steps": step_rows},
            "nutrition_store": {"targets": {"calories": 2000, "phase": "slow_bulk"}},
        }
        before = copy.deepcopy(payload)
        card = coach_card_for_payload(payload, as_of=today)
        self.assertEqual(payload, before)
        self.assertEqual(list(Path(self.tmp.name).iterdir()), [])
        return card

    def assert_no_fast_gain(self, card):
        for label in card["labels"] + card["notes"]:
            self.assertNotIn("gaining faster", label.lower())

    def test_loss_of_0_85_percent_is_below_gain_band(self):
        for card in (
            self.direct([-0.85, -0.85]),
            self.weekly([-0.85, -0.85]),
        ):
            with self.subTest(chip=card["rate_chip"]):
                self.assert_no_fast_gain(card)
                self.assertIn("losing 0.85%/wk, below the 0.25–0.5%/wk gain band", card["labels"])

    def test_weekly_loss_label_agrees_with_below_band_recommendation(self):
        for options in ({}, {"incomplete_last": True}, {"travel_last": True}):
            with self.subTest(**options):
                changes = [-0.85, 0.8, -0.85] if options else [-0.85, -0.85]
                card = self.weekly(changes, **options)
                self.assertIn("Below the gain band", card["recommendation"]["detail"])
                self.assertAlmostEqual(card["weekly"]["rate"]["week_loss_pct"], 0.85, delta=0.01)
                self.assert_no_fast_gain(card)
                self.assertTrue(any(x.startswith("losing 0.85%/wk, below the ") for x in card["labels"]))

    def test_gain_band_boundaries(self):
        cases = [
            (-0.85, "losing 0.85%/wk, below"),
            (0.0, "no weight change, below"),
            (0.249, "gaining 0.25%/wk, below"),
            (0.25, None),
            (0.35, None),
            (0.5, None),
            (0.501, "gaining faster than 0.5%/wk"),
            (0.85, "gaining faster than 0.5%/wk"),
        ]
        for change, expected in cases:
            with self.subTest(change=change):
                card = self.direct([change, change])
                rate_labels = [x for x in card["labels"] if "%/wk" in x]
                if expected is None:
                    self.assertEqual(rate_labels, [])
                else:
                    self.assertEqual(len(rate_labels), 1)
                    self.assertTrue(rate_labels[0].startswith(expected), rate_labels)

    def test_latest_week_takes_precedence_over_two_week_gain(self):
        loss = self.direct([2.0, -0.85])
        self.assert_no_fast_gain(loss)
        self.assertIn("losing 0.85%/wk, below the 0.25–0.5%/wk gain band", loss["labels"])
        inside = self.direct([0.9, 0.4])
        self.assertIn(
            "two-week average gaining faster than 0.5%/wk, flagged to coach",
            inside["labels"],
        )
        self.assertNotIn("gaining faster than 0.5%/wk, flagged to coach", inside["labels"])

    def test_cut_labels_are_unchanged(self):
        card = self.direct([-0.85, -0.85], phase="cut")
        self.assertIn("losing faster than 0.5%/wk, flagged to coach", card["labels"])

    def test_5003_steps_is_below_9000_target(self):
        for card in (
            self.direct([-0.85, -0.85], steps=5003, target=9000),
            self.weekly([-0.85, -0.85], steps=5003),
        ):
            self.assertEqual(card["targets"]["step_target"], 9000)
            self.assertNotIn("Hit the step target", card["labels"])
            self.assertIn("Below the step target", card["labels"])

    def test_step_target_boundaries(self):
        for steps in (5003, 8100, 8999, 9000, 9001, 12000):
            with self.subTest(steps=steps):
                cards = [
                    self.direct([0.35, 0.35], steps=steps, target=9000),
                    self.weekly([0.35, 0.35], steps=steps),
                ]
                for card in cards:
                    if steps >= 9000:
                        self.assertIn("Hit the step target", card["labels"])
                        self.assertNotIn("Below the step target", card["labels"])
                    else:
                        self.assertNotIn("Hit the step target", card["labels"])
                        self.assertIn("Below the step target", card["labels"])

    def test_step_label_uses_last_week_when_excluded_from_decisions(self):
        for options in ({"incomplete_last": True}, {"travel_last": True}):
            for steps in (5003, 9000):
                with self.subTest(steps=steps, **options):
                    card = self.weekly([-0.85, 0.8, -0.85], steps=steps, **options)
                    self.assertEqual(card["weekly"]["averages"]["steps"]["avg"], steps)
                    expected = "Hit the step target" if steps >= 9000 else "Below the step target"
                    other = "Below the step target" if steps >= 9000 else "Hit the step target"
                    self.assertIn(expected, card["labels"])
                    self.assertNotIn(other, card["labels"])

    def test_zero_and_fractional_direct_steps_are_below_target(self):
        for steps in (0, 8999.9):
            with self.subTest(steps=steps):
                card = self.direct([0.35, 0.35], steps=steps)
                self.assertNotIn("Hit the step target", card["labels"])
                self.assertIn("Below the step target", card["labels"])

    def test_missing_steps_do_not_report_a_hit(self):
        for steps in (None, float("nan")):
            with self.subTest(steps=steps):
                card = self.direct([0.35, 0.35], steps=steps)
                self.assertNotIn("Hit the step target", card["labels"])

    def test_step_label_uses_custom_target(self):
        self.overrides = {"steps": 10000}
        card = self.weekly([0.35, 0.35], steps=9500)
        self.assertEqual(card["targets"]["step_target"], 10000)
        self.assertIn("Below the step target", card["labels"])
        self.assertNotIn("Hit the step target", card["labels"])


if __name__ == "__main__":
    unittest.main()
