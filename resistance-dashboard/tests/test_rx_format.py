"""Explicit lift prescriptions parse the same as the legacy sets×reps titles."""

from __future__ import annotations

import unittest

from rt_dashboard.daily_plan_tasks import (
    PlannedItem,
    _leaf_record,
    plan_from_today_board,
    plan_preview,
)
from rt_dashboard.models import SetEntry
from rt_dashboard.quest_workout_log import apply_quest_to_session, parse_quest_title
from rt_dashboard.rx_format import format_rx, lift_task_title, parse_rx, split_lift_title
from rt_dashboard.training_day import leaf_target


class FormatRx(unittest.TestCase):
    def test_explicit_lines(self):
        self.assertEqual(format_rx(75.0, 5, 3), "75 lb × 5 reps × 3 sets")
        self.assertEqual(format_rx(42.5, 13, 2), "42.5 lb × 13 reps × 2 sets")
        self.assertEqual(format_rx(None, 12, 2), "12 reps × 2 sets")
        self.assertEqual(format_rx(50, 8, 1), "50 lb × 8 reps × 1 set")
        self.assertEqual(format_rx(0, 8, 3), "8 reps × 3 sets")
        self.assertEqual(
            lift_task_title("Smith Flat Bench", "75 lb × 5 reps × 3 sets"),
            "Smith Flat Bench — 75 lb × 5 reps × 3 sets",
        )


class ParseBothFormats(unittest.TestCase):
    def test_new_and_legacy_share_sets_reps_and_load(self):
        self.assertEqual(parse_rx("75 lb × 5 reps × 3 sets"), (75.0, 5, 3))
        self.assertEqual(parse_rx("12 reps × 2 sets"), (None, 12, 2))
        self.assertEqual(parse_rx("75.0 lb 3×5"), (75.0, 5, 3))
        self.assertEqual(parse_rx("2×7 · Find a working weight"), (None, 7, 2))
        self.assertEqual(parse_rx("50 lb 3×10"), parse_rx("50 lb × 10 reps × 3 sets"))
        self.assertEqual(parse_rx("2×12"), parse_rx("12 reps × 2 sets"))

    def test_split_keeps_a_parenthetical_name(self):
        self.assertEqual(
            split_lift_title("Tricep Pushdowns (T-Bar) — 42.5 lb × 13 reps × 2 sets"),
            ("Tricep Pushdowns (T-Bar)", "42.5 lb × 13 reps × 2 sets"),
        )
        name, detail = split_lift_title("Tricep Pushdowns (T-Bar) (42.5 lb 2×13)")
        self.assertEqual(name, "Tricep Pushdowns (T-Bar)")
        self.assertEqual(parse_rx(detail), (42.5, 13, 2))
        self.assertEqual(
            split_lift_title("Sleep — 7.8h / 8.0h last night"),
            ("Sleep — 7.8h / 8.0h last night", ""),
        )

    def test_quest_titles_and_leaf_targets_agree(self):
        old = parse_quest_title("DB Flat Press (50 lb 3×10)")
        new = parse_quest_title("DB Flat Press — 50 lb × 10 reps × 3 sets")
        self.assertEqual(new["name"], "DB Flat Press")
        self.assertEqual(new["weight_lbs"], 50.0)
        self.assertEqual(new["reps"], 10)
        self.assertEqual(new["sets"], 3)
        self.assertEqual(
            (old["weight_lbs"], old["reps"], old["sets"]),
            (new["weight_lbs"], new["reps"], new["sets"]),
        )
        bare_old = parse_quest_title("Ab Crunch Machine (2×12)")
        bare_new = parse_quest_title("Ab Crunch Machine — 12 reps × 2 sets")
        self.assertIsNone(bare_new["weight_lbs"])
        self.assertEqual(bare_new["sets"], 2)
        self.assertEqual(bare_new["reps"], 12)
        self.assertEqual(
            (bare_old["weight_lbs"], bare_old["reps"], bare_old["sets"]),
            (bare_new["weight_lbs"], bare_new["reps"], bare_new["sets"]),
        )
        legacy = leaf_target({"slug": "ex-rdl", "title": "RDL (40 lb 2×7)"})
        explicit = leaf_target({"slug": "ex-rdl", "title": "RDL — 40 lb × 7 reps × 2 sets"})
        self.assertEqual(legacy["sets"], 2)
        self.assertEqual(legacy["reps"], 7)
        self.assertEqual(legacy["volume"], 560)
        self.assertEqual(
            (explicit["sets"], explicit["reps"], explicit["weight_lbs"], explicit["volume"]),
            (legacy["sets"], legacy["reps"], legacy["weight_lbs"], legacy["volume"]),
        )


class TickLogsPrescribedSets(unittest.TestCase):
    def test_explicit_title_logs_three_sets_of_five(self):
        session, info = apply_quest_to_session(
            completed=True,
            group="training",
            title="Smith Flat Bench — 75 lb × 5 reps × 3 sets",
            slug="ex-smith-flat-bench",
            session_type="push",
            today_workout={
                "session_type": "push",
                "exercises": [{"name": "Smith Flat Bench"}],
            },
            sessions=[],
            today="2026-12-15",
        )
        self.assertTrue(info["wrote"])
        seeded = session.exercises[0].sets[0]
        self.assertIsInstance(seeded, SetEntry)
        self.assertEqual(seeded.weight_lbs, 75.0)
        self.assertEqual(seeded.sets, 3)
        self.assertEqual(seeded.reps, 5)

    def test_legacy_title_logs_the_same_triple(self):
        session, _info = apply_quest_to_session(
            completed=True,
            group="training",
            title="Smith Flat Bench (75.0 lb 3×5)",
            slug="ex-smith-flat-bench",
            session_type="push",
            today_workout={"session_type": "push", "exercises": [{"name": "Smith Flat Bench"}]},
            sessions=[],
            today="2026-12-15",
        )
        seeded = session.exercises[0].sets[0]
        self.assertEqual((seeded.weight_lbs, seeded.sets, seeded.reps), (75.0, 3, 5))


class PlanFields(unittest.TestCase):
    def test_plan_title_leaf_volume_and_api_fields(self):
        today = {
            "date": "2026-12-15",
            "workout": {
                "session_type": "push",
                "is_rest_day": False,
                "exercises": [
                    {"name": "Smith Flat Bench", "weight_lbs": 75.0, "sets": 3, "reps": 5},
                ],
            },
        }
        groups = plan_from_today_board(today, day="2026-12-15")
        item = next(i for g in groups for i in g.items if i.slug.startswith("ex-"))
        self.assertEqual(item.title, "Smith Flat Bench — 75 lb × 5 reps × 3 sets")
        self.assertEqual(item.name, "Smith Flat Bench")
        self.assertEqual(item.sets, 3)
        self.assertEqual(item.reps, 5)
        self.assertEqual(item.weight_lbs, 75.0)
        record = _leaf_record(item)
        self.assertEqual(record["sets"], 3)
        self.assertEqual(record["reps"], 5)
        self.assertEqual(record["volume"], 1125)

        old = _leaf_record(PlannedItem(group="training", slug="ex-rdl", title="RDL (40 lb 2×7)"))
        self.assertEqual(old["sets"], 2)
        self.assertEqual(old["reps"], 7)
        self.assertEqual(old["volume"], 560)
        fresh = _leaf_record(
            PlannedItem(group="training", slug="ex-rdl", title="RDL — 40 lb × 7 reps × 2 sets")
        )
        self.assertEqual((fresh["sets"], fresh["reps"], fresh["volume"]), (2, 7, 560))

        preview = plan_preview(today, day="2026-12-15")
        api = next(
            row
            for group in preview["groups"]
            for row in group["items"]
            if str(row.get("slug") or "").startswith("ex-")
        )
        self.assertEqual(api["name"], "Smith Flat Bench")
        self.assertEqual(api["rx"], {"weight_lbs": 75.0, "reps": 5, "sets": 3})
        self.assertEqual(api["rx_text"], "75 lb × 5 reps × 3 sets")
        self.assertEqual(api["title"], "Smith Flat Bench — 75 lb × 5 reps × 3 sets")


if __name__ == "__main__":
    unittest.main()
