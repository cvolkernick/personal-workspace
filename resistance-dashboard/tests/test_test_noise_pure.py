"""Pure unit tests for ``rt_dashboard.test_noise`` filters."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard.models import ExerciseEntry, Session, SetEntry  # noqa: E402
from rt_dashboard.test_noise import (  # noqa: E402
    coerce_sessions,
    filter_sessions,
    is_test_exercise_name,
)


def _exercise(
    name: str,
    *,
    weight_lbs: float = 100.0,
    sets: int = 3,
    reps: int = 8,
    warmup: bool = False,
    rir: int | None = None,
    is_pr: bool = False,
    raw: str = "",
    quest_seeded: bool = False,
) -> ExerciseEntry:
    return ExerciseEntry(
        name=name,
        sets=[
            SetEntry(
                weight_lbs=weight_lbs,
                sets=sets,
                reps=reps,
                warmup=warmup,
                rir=rir,
            )
        ],
        is_pr=is_pr,
        raw=raw,
        quest_seeded=quest_seeded,
    )


def _full_metadata_session(
    exercises: list[ExerciseEntry],
    *,
    date: str = "2026-11-10",
    session_type: str = "push",
) -> Session:
    return Session(
        date=date,
        session_type=session_type,
        exercises=list(exercises),
        notes="Felt steady across working sets.",
        source_file="synthetic/2026-11-10-push.md",
        closed_at=f"{date}T08:15:00-05:00",
        status="complete",
        submission_id="sub-synthetic-001",
        plan_objective={
            "frozen": True,
            "session_type": session_type,
            "target_n": 2,
            "leaves": [{"slug": "bench-press", "name": "Bench Press", "sets": 3}],
        },
        skipped=[{"name": "Cable Fly", "slug": "cable-fly", "disposition": "skipped"}],
        substitutions=[
            {
                "planned_name": "Barbell Bench Press",
                "logged_name": "Incline Dumbbell Press",
                "disposition": "substitution",
            }
        ],
    )


class TestIsTestExerciseName(unittest.TestCase):
    def test_matches_synthetic_patterns_case_insensitively(self):
        cases = [
            "skeptic",
            "SKEPTIC",
            "Skeptic Squat",
            "Barbell Skeptic Curl",
            "persist probe",
            "PERSIST PROBE",
            "Persist Probe Row",
            "canary",
            "CANARY",
            "Canary Deadlift",
            "e2e test",
            "E2E TEST",
            "E2e Test Press",
            "probe press",
            "PROBE PRESS",
            "Smith Probe Press",
        ]
        for name in cases:
            with self.subTest(name=name):
                self.assertTrue(is_test_exercise_name(name))

    def test_matches_whitespace_variants_in_compound_patterns(self):
        cases = [
            "persistprobe",
            "persist   probe",
            "persist\tprobe",
            "e2etest",
            "e2e  test",
            "probepress",
            "probe   press",
        ]
        for name in cases:
            with self.subTest(name=name):
                self.assertTrue(is_test_exercise_name(name))

    def test_returns_false_for_normal_exercise_names(self):
        cases = [
            "Bench Press",
            "Incline Dumbbell Press",
            "Romanian Deadlift",
            "Leg Press",
            "Lat Pulldown",
            "Seated Cable Row",
            "Overhead Press",
            "Probe",
            "Persist",
            "E2E",
            "Test",
        ]
        for name in cases:
            with self.subTest(name=name):
                self.assertFalse(is_test_exercise_name(name))

    def test_returns_false_for_empty_whitespace_and_none(self):
        for value in ("", "   ", "\t\n", None):
            with self.subTest(value=value):
                self.assertFalse(is_test_exercise_name(value))


class TestCoerceSessions(unittest.TestCase):
    def test_none_and_empty_inputs_return_empty_list(self):
        self.assertEqual(coerce_sessions(None), [])
        self.assertEqual(coerce_sessions([]), [])
        self.assertEqual(coerce_sessions(()), [])
        self.assertEqual(coerce_sessions(item for item in ()), [])

    def test_session_objects_pass_through(self):
        first = _full_metadata_session([_exercise("Bench Press")], date="2026-11-01")
        second = _full_metadata_session(
            [_exercise("Barbell Row")], date="2026-11-02", session_type="pull"
        )

        out = coerce_sessions([first, second])

        self.assertEqual(len(out), 2)
        self.assertIs(out[0], first)
        self.assertIs(out[1], second)

    def test_serialized_to_dict_payloads_are_rebuilt_into_sessions(self):
        original = _full_metadata_session(
            [
                _exercise(
                    "Bench Press",
                    weight_lbs=185.0,
                    sets=3,
                    reps=5,
                    warmup=False,
                    rir=2,
                    is_pr=True,
                    raw="Bench Press 185x3x5",
                    quest_seeded=False,
                ),
                _exercise(
                    "Overhead Press",
                    weight_lbs=95.0,
                    sets=2,
                    reps=8,
                    warmup=True,
                    rir=3,
                ),
            ]
        )

        out = coerce_sessions([original.to_dict()])

        self.assertEqual(len(out), 1)
        rebuilt = out[0]
        self.assertIsInstance(rebuilt, Session)
        self.assertIsNot(rebuilt, original)
        self.assertEqual(rebuilt.date, original.date)
        self.assertEqual(rebuilt.session_type, original.session_type)
        self.assertEqual(rebuilt.notes, original.notes)
        self.assertEqual(rebuilt.source_file, original.source_file)
        self.assertEqual(rebuilt.closed_at, original.closed_at)
        self.assertEqual(rebuilt.status, original.status)
        self.assertEqual(rebuilt.submission_id, original.submission_id)
        self.assertEqual(rebuilt.plan_objective, original.plan_objective)
        self.assertEqual(rebuilt.skipped, original.skipped)
        self.assertEqual(rebuilt.substitutions, original.substitutions)
        self.assertEqual([e.name for e in rebuilt.exercises], ["Bench Press", "Overhead Press"])
        self.assertTrue(rebuilt.exercises[0].is_pr)
        self.assertEqual(rebuilt.exercises[0].raw, "Bench Press 185x3x5")
        self.assertEqual(rebuilt.exercises[0].sets[0].weight_lbs, 185.0)
        self.assertEqual(rebuilt.exercises[0].sets[0].sets, 3)
        self.assertEqual(rebuilt.exercises[0].sets[0].reps, 5)
        self.assertEqual(rebuilt.exercises[0].sets[0].rir, 2)
        self.assertTrue(rebuilt.exercises[1].sets[0].warmup)
        self.assertEqual(rebuilt.exercises[1].sets[0].rir, 3)

    def test_duck_typed_objects_with_exercises_pass_through(self):
        duck = SimpleNamespace(
            date="2026-11-03",
            session_type="legs",
            exercises=[_exercise("Leg Press")],
        )

        out = coerce_sessions([duck])

        self.assertEqual(len(out), 1)
        self.assertIs(out[0], duck)

    def test_unsupported_values_are_dropped(self):
        unsupported = [
            None,
            0,
            42,
            3.14,
            True,
            "session-string",
            ["Bench Press"],
            object(),
            SimpleNamespace(date="2026-11-04"),
        ]

        self.assertEqual(coerce_sessions(unsupported), [])

    def test_preserves_input_order_across_mixed_iterable(self):
        sess_1 = Session(
            date="2026-11-01",
            session_type="push",
            exercises=[_exercise("Bench Press")],
        )
        dict_src = Session(
            date="2026-11-02",
            session_type="pull",
            exercises=[_exercise("Seated Row")],
            closed_at="2026-11-02T07:30:00-05:00",
        )
        duck = SimpleNamespace(
            date="2026-11-03",
            session_type="legs",
            exercises=[_exercise("Back Squat")],
        )
        sess_2 = Session(
            date="2026-11-04",
            session_type="other",
            exercises=[_exercise("Farmer Carry")],
        )

        mixed_stream = (
            item
            for item in [
                None,
                sess_1,
                "noise",
                dict_src.to_dict(),
                99,
                duck,
                object(),
                sess_2,
            ]
        )

        out = coerce_sessions(mixed_stream)

        self.assertEqual(len(out), 4)
        self.assertIs(out[0], sess_1)
        self.assertIsInstance(out[1], Session)
        self.assertEqual(out[1].date, "2026-11-02")
        self.assertEqual(out[1].session_type, "pull")
        self.assertEqual([e.name for e in out[1].exercises], ["Seated Row"])
        self.assertIs(out[2], duck)
        self.assertIs(out[3], sess_2)


class TestFilterSessions(unittest.TestCase):
    def test_none_and_empty_inputs_return_empty_list(self):
        self.assertEqual(filter_sessions(None), [])
        self.assertEqual(filter_sessions([]), [])

    def test_drops_sessions_containing_only_test_or_canary_exercises(self):
        single_test = Session(
            date="2026-11-05",
            session_type="push",
            exercises=[_exercise("Skeptic Probe")],
        )
        multi_test = Session(
            date="2026-11-06",
            session_type="pull",
            exercises=[
                _exercise("Canary Pull"),
                _exercise("Persist Probe"),
                _exercise("E2E Test Row"),
                _exercise("Probe Press"),
            ],
        )

        self.assertEqual(
            filter_sessions([single_test, multi_test, single_test.to_dict()]),
            [],
        )

    def test_drops_empty_sessions(self):
        empty_obj = Session(date="2026-11-07", session_type="legs", exercises=[])
        empty_dict = empty_obj.to_dict()
        empty_duck = SimpleNamespace(date="2026-11-08", session_type="push", exercises=[])

        self.assertEqual(filter_sessions([empty_obj, empty_dict, empty_duck]), [])

    def test_returns_unchanged_all_real_session_as_same_object(self):
        real_session = _full_metadata_session(
            [_exercise("Bench Press"), _exercise("Incline Dumbbell Press")]
        )
        real_duck = SimpleNamespace(
            date="2026-11-09",
            session_type="pull",
            exercises=[_exercise("Lat Pulldown")],
        )

        kept = filter_sessions([real_session, real_duck])

        self.assertEqual(len(kept), 2)
        self.assertIs(kept[0], real_session)
        self.assertIs(kept[1], real_duck)

    def test_mixed_session_creates_new_session_preserving_metadata_and_original(self):
        real_first = _exercise("Bench Press", weight_lbs=185.0)
        canary_mid = _exercise("Canary Press", weight_lbs=45.0)
        real_second = _exercise("Tricep Pushdown", weight_lbs=60.0)
        skeptic_last = _exercise("SKEPTIC CURL", weight_lbs=25.0)

        original = _full_metadata_session(
            [real_first, canary_mid, real_second, skeptic_last],
            date="2026-11-10",
            session_type="push",
        )

        kept = filter_sessions([original])

        self.assertEqual(len(kept), 1)
        filtered = kept[0]
        self.assertIsInstance(filtered, Session)
        self.assertIsNot(filtered, original)
        self.assertEqual(filtered.exercises, [real_first, real_second])
        self.assertIs(filtered.exercises[0], real_first)
        self.assertIs(filtered.exercises[1], real_second)

        self.assertEqual(filtered.date, original.date)
        self.assertEqual(filtered.session_type, original.session_type)
        self.assertEqual(filtered.notes, original.notes)
        self.assertEqual(filtered.source_file, original.source_file)
        self.assertEqual(filtered.closed_at, original.closed_at)
        self.assertEqual(filtered.status, original.status)
        self.assertEqual(filtered.submission_id, original.submission_id)
        self.assertEqual(filtered.plan_objective, original.plan_objective)
        self.assertEqual(filtered.skipped, original.skipped)
        self.assertEqual(filtered.substitutions, original.substitutions)

        # Original session remains untouched.
        self.assertEqual(
            [e.name for e in original.exercises],
            ["Bench Press", "Canary Press", "Tricep Pushdown", "SKEPTIC CURL"],
        )

    def test_mixed_serialized_dict_session_filters_test_lifts_and_keeps_metadata(self):
        original = _full_metadata_session(
            [
                _exercise("Persist Probe"),
                _exercise("Romanian Deadlift", weight_lbs=225.0),
                _exercise("E2E Test Squat"),
            ],
            date="2026-11-11",
            session_type="legs",
        )

        kept = filter_sessions([original.to_dict()])

        self.assertEqual(len(kept), 1)
        filtered = kept[0]
        self.assertIsInstance(filtered, Session)
        self.assertEqual([e.name for e in filtered.exercises], ["Romanian Deadlift"])
        self.assertEqual(filtered.date, "2026-11-11")
        self.assertEqual(filtered.session_type, "legs")
        self.assertEqual(filtered.notes, original.notes)
        self.assertEqual(filtered.source_file, original.source_file)
        self.assertEqual(filtered.closed_at, original.closed_at)
        self.assertEqual(filtered.status, original.status)
        self.assertEqual(filtered.submission_id, original.submission_id)
        self.assertEqual(filtered.plan_objective, original.plan_objective)
        self.assertEqual(filtered.skipped, original.skipped)
        self.assertEqual(filtered.substitutions, original.substitutions)

    def test_mixed_list_preserves_order_of_surviving_sessions(self):
        empty = Session(date="2026-11-12", session_type="push", exercises=[])
        test_only = Session(
            date="2026-11-13",
            session_type="pull",
            exercises=[_exercise("Probe Press")],
        )
        all_real = Session(
            date="2026-11-14",
            session_type="legs",
            exercises=[_exercise("Leg Press")],
        )
        mixed = Session(
            date="2026-11-15",
            session_type="push",
            exercises=[_exercise("Skeptic Bench"), _exercise("Dip")],
        )
        dict_real = Session(
            date="2026-11-16",
            session_type="pull",
            exercises=[_exercise("Pull Up")],
        ).to_dict()

        kept = filter_sessions([empty, test_only, all_real, None, "bad", mixed, dict_real])

        self.assertEqual([s.date for s in kept], ["2026-11-14", "2026-11-15", "2026-11-16"])
        self.assertIs(kept[0], all_real)
        self.assertIsNot(kept[1], mixed)
        self.assertEqual([e.name for e in kept[1].exercises], ["Dip"])
        self.assertEqual([e.name for e in kept[2].exercises], ["Pull Up"])


if __name__ == "__main__":
    unittest.main()
