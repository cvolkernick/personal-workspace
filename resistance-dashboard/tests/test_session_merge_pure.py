"""Pure in-memory unit tests for rt_dashboard.session_merge.

Covers session_key, merge_sessions, and local_only_sessions directly using
synthetic Session and ExerciseEntry objects only (no file, network, or GitHub
access).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard.models import ExerciseEntry, Session  # noqa: E402
from rt_dashboard.session_merge import (  # noqa: E402
    local_only_sessions,
    merge_sessions,
    session_key,
)


def _session(
    date: str,
    session_type: str,
    exercise_names: list[str],
    *,
    notes: str = "",
    source_file: str = "",
) -> Session:
    return Session(
        date=date,
        session_type=session_type,
        exercises=[ExerciseEntry(name=n) for n in exercise_names],
        notes=notes,
        source_file=source_file,
    )


class TestSessionKey(unittest.TestCase):
    def test_identity_tuple_format_and_normalization(self):
        s = _session("2026-07-10", "Push", ["Overhead Press", "Bench Press", "Dips"])
        self.assertEqual(
            session_key(s),
            ("2026-07-10", "push", "bench press|dips|overhead press"),
        )

    def test_exercise_order_does_not_matter(self):
        a = _session("2026-07-10", "pull", ["Pull-Up", "Barbell Row", "Face Pull"])
        b = _session("2026-07-10", "pull", ["Face Pull", "Pull-Up", "Barbell Row"])
        self.assertEqual(session_key(a), session_key(b))

    def test_case_insensitive_session_type_and_exercise_names(self):
        upper = _session("2026-07-10", "LEGS", ["BACK SQUAT", "RDL"])
        mixed = _session("2026-07-10", "Legs", ["rdl", "Back Squat"])
        self.assertEqual(session_key(upper), session_key(mixed))
        self.assertEqual(session_key(upper), ("2026-07-10", "legs", "back squat|rdl"))

    def test_empty_and_single_exercise_lists(self):
        empty = _session("2026-07-10", "other", [])
        single = _session("2026-07-10", "other", ["Plank"])
        self.assertEqual(session_key(empty), ("2026-07-10", "other", ""))
        self.assertEqual(session_key(single), ("2026-07-10", "other", "plank"))

    def test_duplicate_exercise_names_preserved_in_fingerprint(self):
        once = _session("2026-07-10", "push", ["Bench Press"])
        twice = _session("2026-07-10", "push", ["Bench Press", "bench press"])
        self.assertEqual(
            session_key(twice),
            ("2026-07-10", "push", "bench press|bench press"),
        )
        self.assertNotEqual(session_key(once), session_key(twice))

    def test_non_identity_fields_do_not_change_key(self):
        a = _session(
            "2026-07-10",
            "push",
            ["Incline DB Press"],
            notes="local copy",
            source_file="local/push.md",
        )
        b = Session(
            date="2026-07-10",
            session_type="push",
            exercises=[ExerciseEntry(name="Incline DB Press", is_pr=True, raw="raw")],
            notes="remote copy",
            source_file="remote/push.md",
            status="complete",
        )
        self.assertEqual(session_key(a), session_key(b))

    def test_distinct_date_type_or_exercises_produce_distinct_keys(self):
        base = _session("2026-07-10", "push", ["Bench Press"])
        diff_date = _session("2026-07-11", "push", ["Bench Press"])
        diff_type = _session("2026-07-10", "pull", ["Bench Press"])
        diff_ex = _session("2026-07-10", "push", ["Overhead Press"])
        keys = {
            session_key(base),
            session_key(diff_date),
            session_key(diff_type),
            session_key(diff_ex),
        }
        self.assertEqual(len(keys), 4)


class TestMergeSessions(unittest.TestCase):
    def test_empty_inputs_return_empty_list(self):
        self.assertEqual(merge_sessions(), [])
        self.assertEqual(merge_sessions([]), [])
        self.assertEqual(merge_sessions([], [], []), [])
        self.assertEqual(merge_sessions([], [], prefer_first=False), [])

    def test_union_across_disjoint_sources_and_sort_descending(self):
        src1 = [
            _session("2026-06-01", "push", ["Bench Press"]),
            _session("2026-06-03", "legs", ["Back Squat"]),
        ]
        src2 = [
            _session("2026-06-02", "pull", ["Barbell Row"]),
        ]
        src3 = (
            _session("2026-06-03", "push", ["Overhead Press"]),
        )
        merged = merge_sessions(src1, src2, src3)
        self.assertEqual(
            [(s.date, s.session_type) for s in merged],
            [
                ("2026-06-03", "push"),
                ("2026-06-03", "legs"),
                ("2026-06-02", "pull"),
                ("2026-06-01", "push"),
            ],
        )

    def test_same_date_tie_breaks_by_session_type_descending(self):
        sessions = [
            _session("2026-07-01", "legs", ["Squat"]),
            _session("2026-07-01", "push", ["Bench"]),
            _session("2026-07-01", "other", ["Carry"]),
            _session("2026-07-01", "pull", ["Row"]),
        ]
        merged = merge_sessions(sessions)
        self.assertEqual(
            [s.session_type for s in merged],
            ["push", "pull", "other", "legs"],
        )

    def test_same_date_and_type_with_different_exercises_both_kept(self):
        s1 = _session("2026-07-01", "push", ["Bench Press"], notes="am")
        s2 = _session("2026-07-01", "push", ["Dips"], notes="pm")
        merged = merge_sessions([s1], [s2])
        self.assertEqual(len(merged), 2)
        self.assertEqual({s.notes for s in merged}, {"am", "pm"})

    def test_prefer_first_default_keeps_earlier_source_on_collision(self):
        first = _session(
            "2026-07-10",
            "push",
            ["Bench Press", "Dips"],
            notes="from-first",
        )
        second = _session(
            "2026-07-10",
            "PUSH",
            ["dips", "bench press"],
            notes="from-second",
        )
        third = _session(
            "2026-07-10",
            "Push",
            ["Bench Press", "Dips"],
            notes="from-third",
        )
        merged = merge_sessions([first], [second], [third])
        self.assertEqual(len(merged), 1)
        self.assertIs(merged[0], first)
        self.assertEqual(merged[0].notes, "from-first")

    def test_prefer_first_true_keeps_first_occurrence_within_single_source(self):
        earlier = _session("2026-07-10", "pull", ["Row"], notes="earlier")
        later = _session("2026-07-10", "pull", ["row"], notes="later")
        merged = merge_sessions([earlier, later], prefer_first=True)
        self.assertEqual(len(merged), 1)
        self.assertIs(merged[0], earlier)

    def test_prefer_first_false_overwrites_within_single_source(self):
        earlier = _session("2026-07-10", "pull", ["Row"], notes="earlier")
        later = _session("2026-07-10", "pull", ["row"], notes="later")
        merged = merge_sessions([earlier, later], prefer_first=False)
        self.assertEqual(len(merged), 1)
        self.assertIs(merged[0], later)

    def test_prefer_first_false_unions_disjoint_sources_and_sorts_descending(self):
        src1 = [_session("2026-07-01", "push", ["Bench"], notes="s1")]
        src2 = [_session("2026-07-05", "legs", ["Squat"], notes="s2")]
        merged = merge_sessions(src1, src2, prefer_first=False)
        self.assertEqual([s.notes for s in merged], ["s2", "s1"])

    @unittest.expectedFailure
    def test_prefer_first_false_later_source_overwrites_earlier_source(self):
        """Documented contract: prefer_first=False lets later sources overwrite.

        Currently fails against unmodified rt_dashboard/session_merge.py because
        merge_sessions both reverses sources and overwrites in ``elif not prefer_first``,
        which cancels out across sources and lets the earlier source overwrite the later.
        """
        first = _session("2026-07-10", "push", ["Bench Press"], notes="from-first")
        second = _session("2026-07-10", "push", ["Bench Press"], notes="from-second")
        merged = merge_sessions([first], [second], prefer_first=False)
        self.assertEqual(len(merged), 1)
        self.assertIs(merged[0], second)
        self.assertEqual(merged[0].notes, "from-second")

    def test_does_not_mutate_input_sequences(self):
        s1 = _session("2026-07-01", "push", ["Bench"])
        s2 = _session("2026-07-02", "pull", ["Row"])
        src1 = [s1]
        src2 = [s2]
        merged = merge_sessions(src1, src2)
        self.assertEqual(src1, [s1])
        self.assertEqual(src2, [s2])
        self.assertEqual(len(merged), 2)


class TestLocalOnlySessions(unittest.TestCase):
    def test_returns_only_sessions_absent_from_remote(self):
        shared_local = _session(
            "2026-07-01", "push", ["Bench", "Dips"], notes="local-shared"
        )
        shared_remote = _session(
            "2026-07-01", "PUSH", ["dips", "bench"], notes="remote-shared"
        )
        local_only_1 = _session("2026-07-02", "pull", ["Row"], notes="only-1")
        local_only_2 = _session("2026-07-01", "push", ["Bench"], notes="only-2")
        remote_extra = _session("2026-07-03", "legs", ["Squat"], notes="remote-only")

        result = local_only_sessions(
            [shared_local, local_only_1, local_only_2],
            [shared_remote, remote_extra],
        )
        self.assertEqual(result, [local_only_1, local_only_2])
        self.assertIs(result[0], local_only_1)
        self.assertIs(result[1], local_only_2)

    def test_preserves_local_order(self):
        older = _session("2026-06-01", "push", ["Bench"])
        newer = _session("2026-07-15", "legs", ["Squat"])
        middle = _session("2026-06-20", "pull", ["Row"])
        result = local_only_sessions([older, newer, middle], [])
        self.assertEqual(result, [older, newer, middle])

    def test_empty_local_or_remote_edge_cases(self):
        s = _session("2026-07-01", "push", ["Bench"])
        self.assertEqual(local_only_sessions([], []), [])
        self.assertEqual(local_only_sessions([], [s]), [])
        self.assertEqual(local_only_sessions([s], []), [s])
        self.assertEqual(local_only_sessions([s], [s]), [])


if __name__ == "__main__":
    unittest.main()
