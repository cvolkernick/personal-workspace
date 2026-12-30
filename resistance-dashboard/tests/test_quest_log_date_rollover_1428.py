"""Quest lift check-off and uncheck across the 04:00 ET rollover (#1428).

All tests use a frozen ``America/New_York`` clock and an in-memory store.
"""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

from rt_dashboard.models import ExerciseEntry, Session, SetEntry
from rt_dashboard.quest_workout_log import (
    apply_quest_to_session,
    attach_lift_quest_log,
    quest_log_context,
    quest_log_day,
    seed_exercise,
)
from rt_dashboard.training_day import default_log_date, resolve_log_date

ET = ZoneInfo("America/New_York")
TZ = "America/New_York"


def _et(hour: int, minute: int = 0, day: int = 25) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=ET)


class MemoryStore:
    """In-memory sessions store keyed by (date, session_type)."""

    def __init__(self, sessions=()):
        self.rows = list(sessions)
        self.writes = 0

    def load(self, _uid: str = ""):
        return list(self.rows)

    def persist(self, _uid: str, session: Session):
        self.writes += 1
        self.rows = [
            s
            for s in self.rows
            if not (
                str(s.date)[:10] == str(session.date)[:10]
                and str(s.session_type).lower() == str(session.session_type).lower()
            )
        ]
        self.rows.append(session)
        return {"ok": True, "path": "memory"}

    def get(self, date: str, session_type: str):
        for s in self.rows:
            if (
                str(s.date)[:10] == date
                and str(s.session_type).lower() == session_type.lower()
            ):
                return s
        return None


def _quest_payload(**extra):
    body = {
        "group": "training",
        "title": "Back Extension Machine (160 lb 2×14)",
        "slug": "ex-back-extension-machine",
        "session_type": "legs",
        "next_session_type": "legs",
        "tz": TZ,
    }
    body.update(extra)
    return body


def _run_quest(store: MemoryStore, payload: dict, *, completed: bool, now: datetime, today_workout=None):
    day, sessions, tw = quest_log_context(
        "u1", payload, load_sessions=store.load, now=now, completed=completed
    )
    if today_workout is not None:
        tw = today_workout
    return attach_lift_quest_log(
        {"ok": True},
        payload,
        completed,
        user_id="u1",
        sessions=sessions,
        today=day,
        today_workout=tw,
        persist=store.persist,
        now=now,
        use_server_clock=True,
    )["workout_log"]


class CheckOffRolloverTests(unittest.TestCase):
    def test_stale_client_before_cutoff_writes_to_prior_day(self):
        self.assertEqual(
            quest_log_day(
                _quest_payload(training_day="2026-11-24"),
                now=_et(3, 59),
            ),
            "2026-11-24",
        )
        store = MemoryStore()
        log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-24"),
            completed=True,
            now=_et(3, 59),
        )
        self.assertTrue(log["wrote"])
        self.assertEqual(log["action"], "upsert")
        self.assertEqual(log["date"], "2026-11-24")
        self.assertEqual([s.date for s in store.rows], ["2026-11-24"])

    def test_stale_client_at_and_after_cutoff_writes_to_server_day(self):
        for hour, minute in ((4, 0), (4, 1), (8, 30), (13, 0)):
            with self.subTest(time=(hour, minute)):
                payload = _quest_payload(training_day="2026-11-24")
                self.assertEqual(
                    quest_log_day(payload, now=_et(hour, minute)),
                    "2026-11-25",
                )
                store = MemoryStore()
                log = _run_quest(
                    store,
                    payload,
                    completed=True,
                    now=_et(hour, minute),
                )
                self.assertTrue(log["wrote"])
                self.assertEqual(log["action"], "upsert")
                self.assertEqual(log["date"], "2026-11-25")
                self.assertEqual([s.date for s in store.rows], ["2026-11-25"])

    def test_fresh_client_after_cutoff_writes_to_current_training_day(self):
        store = MemoryStore()
        log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-25"),
            completed=True,
            now=_et(4, 15),
        )
        self.assertTrue(log["wrote"])
        self.assertEqual(log["date"], "2026-11-25")
        self.assertEqual([s.date for s in store.rows], ["2026-11-25"])

    def test_stale_wake_expires_at_cutoff(self):
        wake = "2026-11-24T08:00:00-05:00"
        payload = _quest_payload(training_day="2026-11-24", last_wake_at=wake)
        self.assertEqual(quest_log_day(payload, now=_et(3, 59)), "2026-11-24")
        self.assertEqual(quest_log_day(payload, now=_et(4, 0)), "2026-11-25")

    def test_shared_default_log_date_and_explicit_picker_stay_unchanged(self):
        self.assertEqual(
            default_log_date("2026-11-24", now=_et(4, 30), tz_name=TZ),
            "2026-11-24",
        )
        self.assertEqual(
            resolve_log_date("2026-11-24", now=_et(4, 30), tz_name=TZ),
            "2026-11-24",
        )


class UncheckRolloverTests(unittest.TestCase):
    def test_uncheck_after_cutoff_from_refreshed_page_with_different_session_type(self):
        store = MemoryStore(
            [
                Session(
                    date="2026-11-24",
                    session_type="legs",
                    exercises=[
                        ExerciseEntry(
                            name="Hack Squat",
                            sets=[SetEntry(weight_lbs=105, sets=1, reps=6)],
                        )
                    ],
                ),
                Session(
                    date="2026-11-25",
                    session_type="push",
                    exercises=[
                        ExerciseEntry(
                            name="DB Flat Press",
                            sets=[SetEntry(weight_lbs=50, sets=3, reps=10)],
                        )
                    ],
                ),
            ]
        )
        check_log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-24", session_type="legs"),
            completed=True,
            now=_et(3, 30),
        )
        self.assertTrue(check_log["wrote"])
        self.assertEqual(check_log["date"], "2026-11-24")
        self.assertEqual(
            [e.name for e in store.get("2026-11-24", "legs").exercises],
            ["Hack Squat", "Back Extension Machine"],
        )

        # Refreshed page after 04:00 ET shows today's PUSH session.
        uncheck_log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="push",
                next_session_type="push",
            ),
            completed=False,
            now=_et(4, 15),
        )
        self.assertFalse(uncheck_log["wrote"])
        self.assertEqual(uncheck_log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 1)  # only the original check-off
        self.assertEqual(
            [e.name for e in store.get("2026-11-24", "legs").exercises],
            ["Hack Squat", "Back Extension Machine"],
        )
        self.assertEqual(
            [e.name for e in store.get("2026-11-25", "push").exercises],
            ["DB Flat Press"],
        )

    def test_uncheck_after_cutoff_from_stale_page_preserves_previous_day_seed(self):
        store = MemoryStore()
        _run_quest(
            store,
            _quest_payload(training_day="2026-11-24", session_type="legs"),
            completed=True,
            now=_et(3, 30),
        )
        self.assertEqual(
            [e.name for e in store.get("2026-11-24", "legs").exercises],
            ["Back Extension Machine"],
        )

        # Stale page still sends training_day=2026-11-24 after 04:00 ET.
        uncheck_log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-24", session_type="legs"),
            completed=False,
            now=_et(4, 10),
        )
        self.assertFalse(uncheck_log["wrote"])
        self.assertEqual(uncheck_log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 1)
        self.assertEqual(
            [e.name for e in store.get("2026-11-24", "legs").exercises],
            ["Back Extension Machine"],
        )

    def test_uncheck_matches_normalized_name_and_planned_name(self):
        prev_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        prev_session = Session(
            date="2026-11-25", session_type="legs", exercises=[prev_seed]
        )
        session, info = apply_quest_to_session(
            completed=False,
            group="training",
            title="  back   extension machine  (160 lb 2×14)",
            slug="ex-back-extension-machine",
            session_type="push",
            today_workout={
                "session_type": "push",
                "exercises": [{"name": "Back Extension Machine"}],
            },
            sessions=[prev_session],
            today="2026-11-25",
        )
        self.assertIsNotNone(session)
        self.assertEqual(info["action"], "uncheck_remove")
        self.assertEqual(info["date"], "2026-11-25")
        self.assertEqual(session.date, "2026-11-25")
        self.assertEqual(session.exercises, [])

    def test_second_uncheck_leaves_yesterday_row_alone(self):
        for current_type, keep_other_lift in (
            ("legs", False),
            ("push", False),
            ("push", True),
        ):
            with self.subTest(current_type=current_type, keep_other_lift=keep_other_lift):
                other = (
                    [ExerciseEntry(name="DB Flat Press", sets=[SetEntry(weight_lbs=50, sets=3, reps=10)])]
                    if keep_other_lift else []
                )
                store = MemoryStore([
                    Session(
                        date="2026-11-24",
                        session_type="legs",
                        exercises=[seed_exercise("Back Extension Machine")],
                        closed_at="2026-11-25T03:30:00-05:00",
                    ),
                    Session(
                        date="2026-11-25",
                        session_type=current_type,
                        exercises=[seed_exercise("Back Extension Machine"), *deepcopy(other)],
                        closed_at="2026-11-25T04:10:00-05:00",
                    ),
                ])
                yesterday = deepcopy(store.get("2026-11-24", "legs").to_dict())
                payload = _quest_payload(
                    completed=False,
                    training_day="2026-11-25",
                    session_type=current_type,
                    next_session_type=current_type,
                )
                first = _run_quest(store, payload, completed=False, now=_et(12, 0))
                self.assertEqual(first["action"], "uncheck_remove", first)
                self.assertEqual(first["date"], "2026-11-25")
                current = store.get("2026-11-25", current_type)
                self.assertEqual(
                    [e.name for e in current.exercises], [e.name for e in other]
                )

                # Repeated unchecks are safe even without a stored removal marker.
                current.plan_objective = None
                second = _run_quest(store, payload, completed=False, now=_et(12, 1))
                self.assertEqual(second["action"], "uncheck_noop", second)
                self.assertFalse(second["wrote"])
                self.assertEqual(store.writes, 1)
                self.assertEqual(store.get("2026-11-24", "legs").to_dict(), yesterday)

    def test_uncheck_prefers_resolved_day_over_previous_day(self):
        prev_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        today_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        store = MemoryStore(
            [
                Session(date="2026-11-24", session_type="legs", exercises=[prev_seed]),
                Session(date="2026-11-25", session_type="legs", exercises=[today_seed]),
            ]
        )
        log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-25", session_type="legs"),
            completed=False,
            now=_et(5, 0),
        )
        self.assertTrue(log["wrote"])
        self.assertEqual(log["action"], "uncheck_remove")
        self.assertEqual(log["date"], "2026-11-25")
        self.assertEqual(store.get("2026-11-25", "legs").exercises, [])
        self.assertEqual(
            [e.name for e in store.get("2026-11-24", "legs").exercises],
            ["Back Extension Machine"],
        )

    def test_resolved_day_edited_entry_keeps_uncheck_keep_without_fallback(self):
        prev_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        today_edited = ExerciseEntry(
            name="Back Extension Machine",
            sets=[SetEntry(weight_lbs=170, sets=2, reps=14)],
            quest_seeded=False,
            raw="",
        )
        store = MemoryStore(
            [
                Session(date="2026-11-24", session_type="legs", exercises=[prev_seed]),
                Session(date="2026-11-25", session_type="legs", exercises=[today_edited]),
            ]
        )
        log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-25", session_type="legs"),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_keep")
        self.assertEqual(store.writes, 0)
        self.assertEqual(len(store.get("2026-11-24", "legs").exercises), 1)
        self.assertEqual(len(store.get("2026-11-25", "legs").exercises), 1)

    def test_fallback_never_removes_manual_edited_or_pr_entries(self):
        manual = ExerciseEntry(
            name="Back Extension Machine",
            sets=[SetEntry(weight_lbs=160, sets=2, reps=14)],
            quest_seeded=False,
            raw="",
        )
        edited = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        edited.sets[0].weight_lbs = 175
        pr_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        pr_seed.is_pr = True

        for label, entry in (("manual", manual), ("edited", edited), ("pr", pr_seed)):
            with self.subTest(kind=label):
                store = MemoryStore(
                    [
                        Session(
                            date="2026-11-24",
                            session_type="legs",
                            exercises=[entry],
                        )
                    ]
                )
                log = _run_quest(
                    store,
                    _quest_payload(
                        training_day="2026-11-25",
                        session_type="push",
                        next_session_type="push",
                    ),
                    completed=False,
                    now=_et(5, 0),
                )
                self.assertFalse(log["wrote"])
                self.assertEqual(log["action"], "uncheck_noop")
                self.assertEqual(store.writes, 0)
                self.assertEqual(len(store.get("2026-11-24", "legs").exercises), 1)

    def test_fallback_changes_nothing_when_multiple_previous_day_entries_match(self):
        seed_a = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        seed_b = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        store = MemoryStore(
            [
                Session(date="2026-11-24", session_type="legs", exercises=[seed_a]),
                Session(date="2026-11-24", session_type="push", exercises=[seed_b]),
            ]
        )
        log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="pull",
                next_session_type="pull",
            ),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)
        self.assertEqual(len(store.get("2026-11-24", "legs").exercises), 1)
        self.assertEqual(len(store.get("2026-11-24", "push").exercises), 1)

    def test_fallback_changes_nothing_when_same_session_has_duplicate_matches(self):
        seed_a = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        seed_b = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        store = MemoryStore(
            [
                Session(
                    date="2026-11-24",
                    session_type="legs",
                    exercises=[seed_a, seed_b],
                )
            ]
        )
        log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="push",
                next_session_type="push",
            ),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)
        self.assertEqual(len(store.get("2026-11-24", "legs").exercises), 2)

    def test_fallback_changes_nothing_when_seed_and_manual_both_match_on_previous_day(self):
        seed_a = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        manual_b = ExerciseEntry(
            name="Back Extension Machine",
            sets=[SetEntry(weight_lbs=160, sets=2, reps=14)],
            quest_seeded=False,
            raw="",
        )
        store = MemoryStore(
            [
                Session(date="2026-11-24", session_type="legs", exercises=[seed_a]),
                Session(date="2026-11-24", session_type="push", exercises=[manual_b]),
            ]
        )
        log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="pull",
                next_session_type="pull",
            ),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)

    def test_uncheck_without_resolved_session_type_preserves_previous_day(self):
        prev_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        store = MemoryStore(
            [Session(date="2026-11-24", session_type="legs", exercises=[prev_seed])]
        )
        log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="rest",
                next_session_type="",
                planned_exercises=[
                    {"name": "DB Flat Press", "weight_lbs": 50, "sets": 3, "reps": 10}
                ],
            ),
            completed=False,
            now=_et(5, 0),
            today_workout={"session_type": "rest", "exercises": []},
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)
        updated = store.get("2026-11-24", "legs")
        self.assertEqual([e.name for e in updated.exercises], ["Back Extension Machine"])
        self.assertFalse(updated.plan_objective)

    def test_fallback_never_looks_back_more_than_one_day(self):
        older_seed = seed_exercise(
            "Back Extension Machine",
            title_rx={"weight_lbs": 160, "sets": 2, "reps": 14},
        )
        store = MemoryStore(
            [Session(date="2026-11-23", session_type="legs", exercises=[older_seed])]
        )
        log = _run_quest(
            store,
            _quest_payload(
                training_day="2026-11-25",
                session_type="push",
                next_session_type="push",
            ),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)
        self.assertEqual(len(store.get("2026-11-23", "legs").exercises), 1)

    def test_uncheck_noop_when_no_matching_seed_exists(self):
        store = MemoryStore()
        log = _run_quest(
            store,
            _quest_payload(training_day="2026-11-25", session_type="push"),
            completed=False,
            now=_et(5, 0),
        )
        self.assertFalse(log["wrote"])
        self.assertEqual(log["action"], "uncheck_noop")
        self.assertEqual(store.writes, 0)


class StrictUncheckTrainingDayTests(unittest.TestCase):
    def test_first_uncheck_after_0400_preserves_previous_training_day(self):
        for client_day in ("2026-11-24", "2026-11-25", "2026-11-26", None):
            for session_type in ("legs", "push"):
                with self.subTest(client_day=client_day, session_type=session_type):
                    store = MemoryStore()
                    checked = _run_quest(
                        store,
                        _quest_payload(training_day="2026-11-24"),
                        completed=True,
                        now=_et(3, 30),
                    )
                    self.assertEqual(checked["date"], "2026-11-24")
                    before = deepcopy([row.to_dict() for row in store.rows])
                    payload = _quest_payload(
                        session_type=session_type,
                        next_session_type=session_type,
                    )
                    if client_day is not None:
                        payload["training_day"] = client_day
                    # The actual action argument is authoritative even if the
                    # payload itself does not include "completed".
                    log = _run_quest(store, payload, completed=False, now=_et(4, 0))
                    self.assertEqual(log["action"], "uncheck_noop", log)
                    self.assertFalse(log["wrote"])
                    self.assertEqual(store.writes, 1)
                    self.assertEqual([row.to_dict() for row in store.rows], before)

    def test_repeated_uncheck_only_removes_current_training_day_seed(self):
        store = MemoryStore([
            Session(
                date="2026-11-24",
                session_type="legs",
                exercises=[seed_exercise("Back Extension Machine")],
                closed_at="2026-11-25T03:30:00-05:00",
            ),
            Session(
                date="2026-11-26",
                session_type="legs",
                exercises=[seed_exercise("Back Extension Machine")],
            ),
        ])
        payload = _quest_payload(training_day="2026-11-24", completed=True)
        checked = _run_quest(store, payload, completed=True, now=_et(4, 1))
        self.assertEqual(checked["date"], "2026-11-25")
        others = {
            row.date: deepcopy(row.to_dict())
            for row in store.rows if row.date != "2026-11-25"
        }
        payload["completed"] = False
        first = _run_quest(store, payload, completed=False, now=_et(4, 2))
        self.assertEqual(first["action"], "uncheck_remove", first)
        self.assertEqual(first["date"], "2026-11-25")
        self.assertEqual(store.get("2026-11-25", "legs").exercises, [])
        writes = store.writes
        after_first = deepcopy([row.to_dict() for row in store.rows])

        for minute in (3, 4):
            again = _run_quest(store, payload, completed=False, now=_et(4, minute))
            self.assertEqual(again["action"], "uncheck_noop", again)
            self.assertFalse(again["wrote"])
            self.assertEqual(store.writes, writes)
            self.assertEqual([row.to_dict() for row in store.rows], after_first)
        for row in store.rows:
            if row.date in others:
                self.assertEqual(row.to_dict(), others[row.date])

    def test_uncheck_before_0400_removes_seed_from_same_late_training_day(self):
        store = MemoryStore()
        payload = _quest_payload(training_day="2026-11-24")
        _run_quest(store, payload, completed=True, now=_et(3, 30))
        log = _run_quest(store, payload, completed=False, now=_et(3, 59))
        self.assertEqual(log["action"], "uncheck_remove", log)
        self.assertEqual(log["date"], "2026-11-24")
        self.assertEqual(store.rows[0].exercises, [])

    def test_uncheck_preserves_legacy_session_from_different_training_day(self):
        for recorded, expected_now in (
            ("2026-11-25", _et(4, 5)),
            ("2026-11-25", _et(3, 45)),
        ):
            with self.subTest(now=expected_now):
                # This legacy row is stored under the civil date, but its
                # close time puts it in the previous training day.
                store = MemoryStore([Session(
                    date=recorded,
                    session_type="legs",
                    exercises=[seed_exercise("Back Extension Machine")],
                    closed_at="2026-11-25T03:30:00-05:00",
                )])
                before = deepcopy(store.rows[0].to_dict())
                log = _run_quest(store, _quest_payload(), completed=False, now=expected_now)
                self.assertEqual(log["action"], "uncheck_noop", log)
                self.assertEqual(store.writes, 0)
                self.assertEqual(store.rows[0].to_dict(), before)


if __name__ == "__main__":
    unittest.main()
