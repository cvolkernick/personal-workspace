"""Cable Crunch is retired. Plans, quests, and swaps cannot select it.

History logs still resolve to the catalog row and still credit abs.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from rt_dashboard.catalog_guard import find_substitute, guard_plan
from rt_dashboard.daily_plan_tasks import plan_preview
from rt_dashboard.library_groom import suggest_library_additions
from rt_dashboard.models import ExerciseEntry, Session, SetEntry
from rt_dashboard.muscle_suggestions import _suggest_for_group, apply_pins
from rt_dashboard.workout_planner import (
    NAME_ALIASES,
    available_exercises,
    catalog_exercises,
    default_catalog,
    generate_workout_plan,
    match_catalog_id,
    postshape_ai_workout,
    weekly_set_tally,
)

RAMP = {
    "rotation": ["push", "pull", "legs"],
    "exercises_per_session": 5,
    "prefer_compounds_first": True,
    "auto_focus_muscles": True,
    "focus_muscles": [],
    "default_hard_sets": 2,
    "sets_per_muscle_week_min": 4,
    "sets_per_muscle_week_max": 8,
    "sets_per_muscle_week_priority_max": 10,
    "maintenance_sets_per_muscle_week": 3,
    "session_working_set_cap": 14,
    "secondary_set_fraction": 0.5,
    "volume_sets_target": 10,
    "volume_ramp_increment": 2,
    "volume_ramp_started_on": "2026-11-09",
    "volume_ramp_equal": True,
    "pinned_lifts": {},
}

GEAR = {
    "items": [
        {"id": "cable", "name": "Cable", "tag": "cable"},
        {"id": "machine", "name": "Machine", "tag": "machine"},
        {"id": "dumbbells", "name": "Dumbbells", "tag": "dumbbells"},
        {"id": "bench", "name": "Bench", "tag": "bench"},
    ]
}


def _names(plan):
    return [row.get("name") for row in (plan.get("exercises") or [])]


class RetiredCableCrunch(unittest.TestCase):
    def setUp(self):
        self.catalog = default_catalog()
        self.by_id = {
            ex["id"]: ex
            for ex in catalog_exercises(self.catalog, available_only=False)
        }

    def test_catalog_row_stays_and_is_not_selectable(self):
        row = self.by_id["cable-crunch"]
        self.assertEqual(row["name"], "Cable Crunch")
        self.assertTrue(row["retired"])
        self.assertFalse(row["selectable"])
        self.assertFalse(row["available"])
        self.assertEqual(row["replaced_by"], "ab-crunch-machine")
        self.assertEqual(row["primary_muscles"], ["abs"])
        picker = [ex["id"] for ex in available_exercises(self.catalog)]
        self.assertNotIn("cable-crunch", picker)
        self.assertIn("ab-crunch-machine", picker)
        self.assertEqual(NAME_ALIASES["cable crunch"], "ab-crunch-machine")
        self.assertEqual(NAME_ALIASES["cable crunches"], "ab-crunch-machine")

    def test_history_still_resolves_and_credits_abs(self):
        self.assertEqual(match_catalog_id("Cable Crunch", self.by_id), "cable-crunch")
        self.assertEqual(match_catalog_id("Cable Crunches", self.by_id), "cable-crunch")
        tally = weekly_set_tally(
            [
                Session(
                    date="2026-11-12",
                    session_type="push",
                    exercises=[
                        ExerciseEntry(
                            name="Cable Crunch",
                            sets=[SetEntry(weight_lbs=50, sets=2, reps=12)],
                        )
                    ],
                )
            ],
            self.catalog,
            as_of="2026-11-12",
        )
        self.assertGreater(tally["by_muscle"]["abs"], 0)
        self.assertEqual(tally["logged_exercise_entries"], 1)

    def test_push_after_a_machine_log_does_not_rotate_to_cable(self):
        """The old second abs slot picked Cable Crunch on its own."""
        history = [
            Session(
                date="2026-11-09",
                session_type="push",
                exercises=[
                    ExerciseEntry(
                        name="Ab Crunch Machine",
                        sets=[SetEntry(weight_lbs=40, sets=2, reps=12)],
                    )
                ],
            )
        ]
        plan = generate_workout_plan(
            self.catalog,
            dict(RAMP),
            history,
            recovery_score=80,
            session_type="push",
            as_of="2026-11-12",
        )
        self.assertNotIn("Cable Crunch", _names(plan))
        self.assertIn("Ab Crunch Machine", _names(plan))

    def test_guard_and_postshape_replace_cable_with_the_machine(self):
        raw = {
            "source": "grok",
            "session_type": "push",
            "is_rest_day": False,
            "exercises": [
                {"name": "DB Flat Press", "id": "db-flat-press", "prescription": {"sets": 2, "reps": 8, "weight_lbs": 40}},
                {"name": "Cable Crunch", "id": "cable-crunch", "prescription": {"sets": 2, "reps": 12}},
            ],
        }
        shaped = postshape_ai_workout(
            raw, self.catalog, [], goals=dict(RAMP), as_of="2026-11-12"
        )
        self.assertNotIn("Cable Crunch", _names(shaped))
        self.assertIn("Ab Crunch Machine", _names(shaped))
        guarded = guard_plan(
            {
                "session_type": "push",
                "exercises": [
                    {
                        "name": "Cable Crunch",
                        "id": "cable-crunch",
                        "sets": 2,
                        "reps": 12,
                        "prescription": {"sets": 2, "reps": 12},
                    }
                ],
            },
            self.catalog,
            [],
            as_of="2026-11-12",
        )
        self.assertEqual(guarded["exercises"][0]["id"], "ab-crunch-machine")
        self.assertEqual(guarded["exercises"][0]["name"], "Ab Crunch Machine")
        self.assertNotIn("cable-crunch", [row["id"] for row in guarded["exercises"]])

    def test_swap_and_library_add_skip_cable_crunch(self):
        sub = find_substitute(
            {
                "name": "Kneeling Crunch",
                "movement": "isolation",
                "primary_muscles": ["abs"],
                "movement_pattern": "trunk_flexion",
            },
            self.catalog,
            [],
            equipment=GEAR,
        )
        if sub is not None:
            self.assertNotEqual(sub["id"], "cable-crunch")
            self.assertNotEqual(sub["name"], "Cable Crunch")
        group = {"id": "abs", "label": "Abs", "tags": ["abs"]}
        suggestions = _suggest_for_group(
            group,
            list(self.by_id.values()),
            GEAR,
            {"dismissed": {}, "last_suggested": {}},
            date(2026, 11, 12),
            set(),
        )
        self.assertNotIn("cable-crunch", [row["id"] for row in suggestions])
        pinned, _replaced = apply_pins(
            {
                "session_type": "push",
                "exercises": [
                    {
                        "id": "lateral-raises",
                        "name": "Lateral Raises",
                        "movement": "isolation",
                        "primary_muscles": ["side_delts"],
                    }
                ],
            },
            {
                "pins": [
                    {
                        "session_type": "push",
                        "exercise_id": "cable-crunch",
                        "until": "2099-01-01",
                    }
                ]
            },
            self.catalog,
            [],
            GEAR,
            dict(RAMP),
            as_of="2026-11-12",
        )
        self.assertNotIn("Cable Crunch", _names(pinned))
        self.assertNotIn("cable-crunch", [row.get("id") for row in pinned["exercises"]])
        added = suggest_library_additions(self.catalog, GEAR, sessions=[])
        self.assertNotIn("cable-crunch", [row["id"] for row in added["suggestions"]])

    def test_quest_follows_the_plan_and_drops_a_frozen_cable_crunch(self):
        board = {
            "date": "2026-11-12",
            "workout": {
                "session_type": "push",
                "exercises": [
                    {"name": "DB Flat Press", "sets": 2, "reps": 8, "weight_lbs": 40},
                    {"name": "Ab Crunch Machine", "sets": 2, "reps": 12},
                ],
            },
        }
        cache = {
            "2026-11-12": {
                "local_completed": {"training|ex-cable-crunch": True},
                "training_objective": {
                    "frozen": True,
                    "session_type": "push",
                    "target_n": 1,
                    "leaves": [
                        {
                            "slug": "ex-cable-crunch",
                            "title": "Cable Crunch (2×12)",
                            "sets": 2,
                            "reps": 12,
                        }
                    ],
                },
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "daily_quest_cache.json").write_text(
                json.dumps(cache), encoding="utf-8"
            )
            with mock.patch.dict(
                "os.environ", {"RESISTANCE_DASHBOARD_CONFIG_DIR": tmp}
            ):
                preview = plan_preview(board, day="2026-11-12")
        train = [g for g in preview["groups"] if g["group"] == "training"][0]
        titles = [item["title"] for item in train["items"]]
        blob = " | ".join(titles)
        self.assertNotIn("Cable Crunch", blob)
        self.assertIn("Ab Crunch Machine", blob)
        self.assertIn("DB Flat Press", blob)


if __name__ == "__main__":
    unittest.main()
