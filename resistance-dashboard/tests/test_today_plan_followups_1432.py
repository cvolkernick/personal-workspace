"""#1432: Follow-ups to prevent stale workout plan overwrites.

Covers:
1. Conditional compare-and-swap pin writes (memory and Turso SQL) so two
   concurrent pins cannot overwrite each other.
2. Fresh session re-read immediately before pinning (with request user or
   default repo fallback matching pull_merged_sessions); skips pinning if a
   set was logged in the meantime or the re-read fails.
3. Read-only logged-day fallback when the dashboard overlay raises or when
   the saved row is missing across Today, quest board and agent feed.
4. Training-day rollover at 04:00 America/New_York: 01:30 ET pins and counts
   logged sets on the previous training day; 04:00 ET starts the new day.
"""

from __future__ import annotations

import copy
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from rt_dashboard import agent_plan, workout_plan_store
from rt_dashboard.agent_today import export_agent_today
from rt_dashboard.timeutil import local_today_iso
from rt_dashboard.training_day import training_day_iso

ET = ZoneInfo("America/New_York")
DAY = "2026-11-25"
PREV_DAY = "2026-11-24"
UID = "user-1432"


def _row(name, sets, reps, load):
    return {
        "name": name,
        "sets": sets,
        "reps": reps,
        "weight_lbs": load,
        "load": load,
        "prescription": {"sets": sets, "reps": reps, "weight_lbs": load},
    }


LOCAL_A = [
    _row("DB Flat Press", 4, 6, 50.0),
    _row("DB Incline Press", 2, 8, 45.0),
    _row("DB Shoulder Press", 2, 5, 35.0),
    _row("Tricep Pushdowns", 2, 12, 40.0),
    _row("Lateral Raises", 2, 9, 15.0),
]
LOCAL_B = [
    _row("Barbell Flat Bench Press", 3, 5, 95.0),
    _row("DB Incline Press", 3, 8, 45.0),
    _row("DB Shoulder Press", 2, 5, 35.0),
    _row("Tricep Pushdowns", 3, 12, 40.0),
    _row("Lateral Raises", 3, 9, 15.0),
]
PULL_NEXT = [
    _row("Assisted Pullups", 3, 8, 40.0),
    _row("Machine Row", 3, 10, 110.0),
    _row("Face Pulls", 2, 15, 30.0),
    _row("Hammer Curls", 2, 12, 25.0),
]
SAVED_GROK = {
    "session_type": "push",
    "is_rest_day": False,
    "source": "grok",
    "message": "Push session.",
    "exercises": [
        _row("DB Incline Press", 3, 8, 45.0),
        _row("DB Shoulder Press", 2, 5, 35.0),
        _row("Smith Flat Bench", 3, 5, 75.0),
        _row("Lateral Raises", 3, 9, 15.0),
        _row("Tricep Pushdowns", 3, 12, 40.0),
    ],
}


def _sig(rows):
    out = []
    for ex in rows:
        rx = ex.get("prescription") if isinstance(ex.get("prescription"), dict) else {}
        sets = ex.get("sets") if ex.get("sets") is not None else rx.get("sets")
        reps = ex.get("reps") if ex.get("reps") is not None else rx.get("reps")
        load = ex.get("weight_lbs") if ex.get("weight_lbs") is not None else rx.get("weight_lbs")
        out.append((ex["name"], int(sets), int(reps), float(load)))
    return out


def _names(rows):
    return [ex["name"] for ex in rows]


def _payload(
    store_rows,
    sessions,
    *,
    day=DAY,
    local_today=None,
    training_day=None,
    session_type="push",
):
    civil = local_today or day
    plan = {
        "date": civil,
        "session_type": session_type,
        "is_rest_day": False,
        "message": f"Suggested {session_type.upper()} session.",
        "exercises": copy.deepcopy(store_rows),
    }
    meta = {"local_today": civil}
    if training_day is not None:
        meta["training_day"] = training_day
    return {
        "meta": meta,
        "coach": {
            "today": {
                "date": civil,
                "workout": {
                    "session_type": session_type,
                    "exercises": copy.deepcopy(store_rows),
                },
            }
        },
        "workout_store": {
            "plan": plan,
            "goals": {"rotation": ["push", "pull", "legs"]},
        },
        "sessions": copy.deepcopy(sessions),
        "workout": {},
    }


def _three_surfaces(served):
    dashboard = _sig(served["workout_store"]["plan"]["exercises"])
    quest = _sig(served["coach"]["today"]["workout"]["exercises"])
    feed = _sig(export_agent_today(served)["today"]["workout"]["plan_exercises"])
    return dashboard, quest, feed


class _InMemoryTursoDB:
    """In-memory SQLite backing a mocked turso_http.connect()."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    @contextmanager
    def connect(self):
        yield self.conn

    def close(self):
        self.conn.close()


class _FakeRepo:
    def __init__(self, sessions_getter):
        self._getter = sessions_getter

    def list_sessions(self):
        return self._getter()


class ConditionalPinRaceTests(unittest.TestCase):
    def setUp(self):
        workout_plan_store.clear_memory_workout_plans()

    def tearDown(self):
        workout_plan_store.clear_memory_workout_plans()

    def test_interleaved_pins_memory_update_does_not_overwrite_first_pin(self):
        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: [])):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            snap_1 = workout_plan_store.load_raw_workout_plan(UID, DAY)
            snap_2 = workout_plan_store.load_raw_workout_plan(UID, DAY)
            self.assertIsNotNone(snap_1)
            self.assertEqual(snap_1, snap_2)

            chosen_a = {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_A)}
            chosen_b = {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_B)}

            first = agent_plan.pin_shown_plan(
                UID, DAY, chosen_a, copy.deepcopy(SAVED_GROK),
                sessions=[], expected_raw=snap_1, repo_user_id=UID,
            )
            self.assertTrue(first["ok"])
            self.assertTrue(first["written"])
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_A),
            )

            second = agent_plan.pin_shown_plan(
                UID, DAY, chosen_b, copy.deepcopy(SAVED_GROK),
                sessions=[], expected_raw=snap_2, repo_user_id=UID,
            )
            self.assertFalse(second["ok"])
            self.assertFalse(second["written"])
            self.assertEqual(second.get("skipped"), "conflict")
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_A),
            )

    def test_interleaved_pins_memory_insert_when_empty_does_not_overwrite(self):
        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: [])):
            snap_1 = workout_plan_store.load_raw_workout_plan(UID, DAY)
            snap_2 = workout_plan_store.load_raw_workout_plan(UID, DAY)
            self.assertIsNone(snap_1)
            self.assertIsNone(snap_2)

            chosen_a = {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_A)}
            chosen_b = {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_B)}

            first = agent_plan.pin_shown_plan(
                UID, DAY, chosen_a, {"session_type": "push", "exercises": []},
                sessions=[], expected_raw=snap_1, repo_user_id=UID,
            )
            second = agent_plan.pin_shown_plan(
                UID, DAY, chosen_b, {"session_type": "push", "exercises": []},
                sessions=[], expected_raw=snap_2, repo_user_id=UID,
            )
            self.assertTrue(first["written"])
            self.assertFalse(second["written"])
            self.assertEqual(second.get("skipped"), "conflict")
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_A),
            )

    def test_interleaved_overlay_calls_second_holder_does_not_overwrite_first_winner(self):
        from server import _overlay_agent_workout

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: [])):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            interleaved_done = {"ran": False}

            def _interleaving_fill(*_a, **kw):
                saved = copy.deepcopy(workout_plan_store.load_last_good_workout_plan(UID, kw["day"]))
                if not interleaved_done["ran"]:
                    interleaved_done["ran"] = True
                    # While request 1 is mid-overlay holding SAVED_GROK's snapshot,
                    # request 2 runs end-to-end and pins LOCAL_B first.
                    _overlay_agent_workout(
                        _payload(LOCAL_B, [], training_day=DAY),
                        UID,
                        read_only=True,
                        pin=True,
                    )
                return saved

            with mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", side_effect=_interleaving_fill):
                _overlay_agent_workout(
                    _payload(LOCAL_A, [], training_day=DAY),
                    UID,
                    read_only=True,
                    pin=True,
                )

            # Request 2 pinned LOCAL_B first; request 1 (holding the older snapshot)
            # must not overwrite it with LOCAL_A.
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_B),
            )

    def test_interleaved_pins_turso_sql_conditional_insert_update_and_ordinary_save(self):
        db = _InMemoryTursoDB()
        self.addCleanup(db.close)
        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=True), \
             mock.patch("rt_dashboard.turso_http.connect", side_effect=db.connect), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: [])):
            # 1) Empty table: INSERT OR IGNORE ... RETURNING
            self.assertIsNone(workout_plan_store.load_raw_workout_plan(UID, DAY))
            r1 = workout_plan_store.save_workout_plan_if_unchanged(
                UID, DAY, {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_A)}, expected=None
            )
            r2 = workout_plan_store.save_workout_plan_if_unchanged(
                UID, DAY, {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_B)}, expected=None
            )
            self.assertTrue(r1["ok"] and r1["written"])
            self.assertFalse(r2["ok"] or r2["written"])
            self.assertEqual(r2.get("skipped"), "conflict")
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_A),
            )

            # 2) Existing row: UPDATE ... WHERE payload = ? RETURNING
            snap = workout_plan_store.load_raw_workout_plan(UID, DAY)
            u1 = workout_plan_store.save_workout_plan_if_unchanged(
                UID, DAY, {"session_type": "push", "source": "local", "exercises": copy.deepcopy(LOCAL_B)}, expected=snap
            )
            u2 = workout_plan_store.save_workout_plan_if_unchanged(
                UID, DAY, copy.deepcopy(SAVED_GROK), expected=snap
            )
            self.assertTrue(u1["ok"] and u1["written"])
            self.assertFalse(u2["ok"] or u2["written"])
            self.assertEqual(u2.get("skipped"), "conflict")
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(LOCAL_B),
            )

            # 3) Ordinary plan generation save still overwrites unconditionally
            gen = workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            self.assertTrue(gen["ok"])
            self.assertEqual(
                _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                _sig(SAVED_GROK["exercises"]),
            )

    def test_set_logged_between_initial_read_and_pin_writes_nothing(self):
        from server import _overlay_agent_workout

        repo_sessions = []

        def _fill_then_log(*_a, **kw):
            saved = copy.deepcopy(workout_plan_store.load_last_good_workout_plan(UID, kw["day"]))
            # A set lands in the workout repo after the initial dashboard read
            # and before pin_shown_plan executes its write.
            repo_sessions.append({
                "date": DAY,
                "session_type": "push",
                "exercises": [
                    {"name": "DB Flat Press", "sets": [{"weight_lbs": 50, "sets": 1, "reps": 6}]}
                ],
            })
            return saved

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: list(repo_sessions))), \
             mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", side_effect=_fill_then_log):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            _overlay_agent_workout(
                _payload(LOCAL_A, [], training_day=DAY),
                UID,
                read_only=True,
                pin=True,
            )

        # Saved row must remain SAVED_GROK — the pin wrote nothing.
        self.assertEqual(
            _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
            _sig(SAVED_GROK["exercises"]),
        )

    def test_session_reread_failure_skips_pin(self):
        from server import _overlay_agent_workout

        def _boom():
            raise RuntimeError("sqlite busy")

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(_boom)), \
             mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", return_value=copy.deepcopy(SAVED_GROK)):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            _overlay_agent_workout(
                _payload(LOCAL_A, [], training_day=DAY),
                UID,
                read_only=True,
                pin=True,
            )

        self.assertEqual(
            _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
            _sig(SAVED_GROK["exercises"]),
        )

    def test_session_reread_uses_request_user_or_default_repo(self):
        from server import _overlay_agent_workout

        calls = []

        def _fake_get_repo(*args, **kwargs):
            calls.append((args, kwargs))
            return _FakeRepo(lambda: [])

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", side_effect=_fake_get_repo), \
             mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", return_value={"session_type": "push", "exercises": []}), \
             mock.patch.dict("os.environ", {"FITDASH_INVENTORY_AGENT_USER_ID": "house-agent-user"}):
            # Request with explicit user_id passes user_id to get_repo.
            _overlay_agent_workout(
                _payload(LOCAL_A, [], training_day=DAY),
                "req-user-9",
                read_only=True,
                pin=True,
            )
            # Request with no user (uid=None) calls default get_repo() with no user_id,
            # matching pull_merged_sessions.
            workout_plan_store.clear_memory_workout_plans()
            _overlay_agent_workout(
                _payload(LOCAL_A, [], training_day=DAY),
                None,
                read_only=True,
                pin=True,
            )

        self.assertEqual(calls[0], ((), {"user_id": "req-user-9"}))
        self.assertEqual(calls[1], ((), {}))


class LoggedDayFallbackTests(unittest.TestCase):
    def setUp(self):
        workout_plan_store.clear_memory_workout_plans()

    def tearDown(self):
        workout_plan_store.clear_memory_workout_plans()

    def _run_dashboard_route(self, payload, *, uid=UID):
        import server

        sent = {}
        handler = server.DashboardHandler.__new__(server.DashboardHandler)
        handler.path = "/api/dashboard"
        handler.headers = {}
        handler.client_address = ("127.0.0.1", 12345)
        handler.wfile = io.BytesIO()
        handler._require_user = lambda: {"user_id": uid} if uid else None

        def _capture_json(body, status=200):
            sent["status"] = status
            sent["body"] = body

        handler._send_json = _capture_json
        with mock.patch.object(server, "_auth_required", return_value=False), \
             mock.patch.object(server, "load_dashboard_data", return_value=copy.deepcopy(payload)):
            handler.do_GET()
        return sent["status"], sent["body"]

    def test_overlay_exception_and_missing_saved_row_use_saved_list_when_available(self):
        import server

        logged = [{
            "date": DAY,
            "session_type": "push",
            "exercises": [{"name": "DB Flat Press", "sets": [{"weight_lbs": 50, "sets": 1, "reps": 6}]}],
        }]
        remainder_payload = _payload(LOCAL_A[1:], logged, training_day=DAY)

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            expected = _sig(SAVED_GROK["exercises"])

            with mock.patch("rt_dashboard.workout_plan_store.save_last_good_workout_plan") as save_uncond, \
                 mock.patch("rt_dashboard.workout_plan_store.save_workout_plan_if_unchanged") as save_cond, \
                 mock.patch("rt_dashboard.agent_plan.save_workout_plan_if_unchanged") as save_pin:
                # 1) /api/dashboard when _overlay_agent_workout raises
                with mock.patch.object(server, "_overlay_agent_workout", side_effect=RuntimeError("overlay boom")):
                    status, body = self._run_dashboard_route(remainder_payload)
                self.assertEqual(status, 200)
                dash_exc_surfaces = _three_surfaces(body)
                for surface in dash_exc_surfaces:
                    self.assertEqual(surface, expected)

                # 2) All three read paths when overlay's stamp_and_fill returns empty
                empty_slot = {"session_type": "push", "is_rest_day": False, "exercises": [], "empty": True}
                with mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", return_value=empty_slot):
                    s_dash = server._overlay_agent_workout(copy.deepcopy(remainder_payload), UID, read_only=True, pin=True)
                    s_quest = server._overlay_agent_workout(copy.deepcopy(remainder_payload), UID, read_only=False)
                    s_feed = server._overlay_agent_workout(copy.deepcopy(remainder_payload), UID, read_only=True)

                for served in (s_dash, s_quest, s_feed):
                    for surface in _three_surfaces(served):
                        self.assertEqual(surface, expected)

                save_uncond.assert_not_called()
                save_cond.assert_not_called()
                save_pin.assert_not_called()

    def test_overlay_exception_and_missing_saved_row_combine_logged_plus_remainder_deduped(self):
        import server

        logged = [{
            "date": DAY,
            "session_type": "push",
            "exercises": [{"name": "DB Flat Press", "sets": [{"weight_lbs": 50, "sets": 1, "reps": 6}]}],
        }]
        # Include an overlapping DB Flat Press in the remainder to verify name deduplication.
        remainder_with_overlap = [_row("db flat press", 3, 6, 50.0)] + copy.deepcopy(LOCAL_A[1:])
        payload_overlap = _payload(remainder_with_overlap, logged, training_day=DAY)
        expected_names = ["DB Flat Press", "DB Incline Press", "DB Shoulder Press", "Tricep Pushdowns", "Lateral Raises"]

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_plan_store.save_last_good_workout_plan") as save_uncond, \
             mock.patch("rt_dashboard.workout_plan_store.save_workout_plan_if_unchanged") as save_cond, \
             mock.patch("rt_dashboard.agent_plan.save_workout_plan_if_unchanged") as save_pin:
            # 1) /api/dashboard when _overlay_agent_workout raises (no saved row exists)
            with mock.patch.object(server, "_overlay_agent_workout", side_effect=RuntimeError("overlay boom")):
                status, body = self._run_dashboard_route(payload_overlap)
            self.assertEqual(status, 200)
            exc_surfaces = _three_surfaces(body)
            self.assertEqual(_names(body["workout_store"]["plan"]["exercises"]), expected_names)
            self.assertEqual(exc_surfaces[0], exc_surfaces[1])
            self.assertEqual(exc_surfaces[1], exc_surfaces[2])

            # 2) All three read paths when saved row is missing
            empty_slot = {"session_type": "push", "is_rest_day": False, "exercises": [], "empty": True}
            with mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", return_value=empty_slot):
                s_dash = server._overlay_agent_workout(copy.deepcopy(payload_overlap), UID, read_only=True, pin=True)
                s_quest = server._overlay_agent_workout(copy.deepcopy(payload_overlap), UID, read_only=False)
                s_feed = server._overlay_agent_workout(copy.deepcopy(payload_overlap), UID, read_only=True)

            for served in (s_dash, s_quest, s_feed):
                surfaces = _three_surfaces(served)
                self.assertEqual(surfaces, exc_surfaces)
                self.assertEqual(_names(served["workout_store"]["plan"]["exercises"]), expected_names)

            save_uncond.assert_not_called()
            save_cond.assert_not_called()
            save_pin.assert_not_called()
            self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))

    def test_before_any_logged_set_keeps_existing_behavior(self):
        import server

        pre_log_payload = _payload(LOCAL_A, [], training_day=DAY)
        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False):
            workout_plan_store.save_last_good_workout_plan(UID, DAY, copy.deepcopy(SAVED_GROK))
            # Overlay raises before any logged set -> leaves local payload untouched.
            with mock.patch.object(server, "_overlay_agent_workout", side_effect=RuntimeError("boom")):
                status, body = self._run_dashboard_route(pre_log_payload)
            self.assertEqual(status, 200)
            self.assertEqual(_sig(body["workout_store"]["plan"]["exercises"]), _sig(LOCAL_A))

            # Fail-loud empty slot before any logged set stays empty (does not leak local).
            fail_loud = {
                "session_type": "push",
                "is_rest_day": False,
                "exercises": [],
                "empty": True,
                "generate_error": "Connect SuperGrok",
                "message": "Connect SuperGrok",
            }
            with mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", return_value=fail_loud):
                served = server._overlay_agent_workout(copy.deepcopy(pre_log_payload), UID, read_only=True)
            self.assertEqual(served["workout_store"]["plan"]["exercises"], [])


class TrainingDayRolloverTests(unittest.TestCase):
    def setUp(self):
        workout_plan_store.clear_memory_workout_plans()

    def tearDown(self):
        workout_plan_store.clear_memory_workout_plans()

    def test_frozen_0130_et_pins_previous_day_and_0400_et_rolls_over(self):
        from server import _overlay_agent_workout

        t_0130 = datetime(2026, 11, 25, 1, 30, tzinfo=ET)
        t_0400 = datetime(2026, 11, 25, 4, 0, tzinfo=ET)
        repo_sessions = []
        presented_as_of = []

        real_present = agent_plan._present_served_plan

        def _spy_present(plan, **kw):
            presented_as_of.append(kw.get("as_of"))
            return real_present(plan, **kw)

        def _real_fill(user_id, *, day, sessions=None, goals=None, recovery=None, read_only=False, **_kw):
            slot = {"session_type": "push", "is_rest_day": False, "exercises": [], "empty": True}
            return agent_plan.fill_stamped_workout(
                user_id,
                day=day,
                workout=slot,
                sessions=sessions,
                goals=goals,
                recovery=recovery,
                read_only=read_only,
            )

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False), \
             mock.patch("rt_dashboard.workout_repo.get_repo", return_value=_FakeRepo(lambda: list(repo_sessions))), \
             mock.patch("rt_dashboard.agent_plan._present_served_plan", side_effect=_spy_present), \
             mock.patch("rt_dashboard.agent_plan.stamp_and_fill_workout", side_effect=_real_fill):
            # --- 01:30 ET on 2026-11-25 (still training day 2026-11-24) ---
            with mock.patch("rt_dashboard.timeutil.local_now", return_value=t_0130):
                local_today = local_today_iso("America/New_York", now=t_0130)
                train_day = training_day_iso(now=t_0130, tz_name="America/New_York")
                self.assertEqual(local_today, "2026-11-25")
                self.assertEqual(train_day, "2026-11-24")

                # Dashboard-built payload carries meta.local_today=2026-11-25,
                # coach.today.date=2026-11-25, workout_store.plan.date=2026-11-25,
                # and meta.training_day=2026-11-24.
                p_before_log = _payload(
                    LOCAL_A, [], local_today=local_today, training_day=train_day, session_type="push"
                )
                served_dash = _overlay_agent_workout(copy.deepcopy(p_before_log), UID, read_only=True, pin=True)
                self.assertIn(PREV_DAY, presented_as_of)
                self.assertNotIn(DAY, presented_as_of)

                # Pinned under 2026-11-24, NOT 2026-11-25.
                self.assertIsNotNone(workout_plan_store.load_last_good_workout_plan(UID, PREV_DAY))
                self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))
                self.assertEqual(
                    _sig(workout_plan_store.load_last_good_workout_plan(UID, PREV_DAY)["exercises"]),
                    _sig(LOCAL_A),
                )
                for surface in _three_surfaces(served_dash):
                    self.assertEqual(surface, _sig(LOCAL_A))

                # Log a set at 01:30 ET (with civil date 2026-11-25 and 01:30 ET stamp ->
                # still counts toward training day 2026-11-24 under the 04:00 cutoff).
                logged_0130 = [{
                    "date": "2026-11-25",
                    "closed_at": "2026-11-25T01:30:00-05:00",
                    "status": "in_progress",
                    "session_type": "push",
                    "exercises": [
                        {"name": "DB Flat Press", "sets": [{"weight_lbs": 50, "sets": 1, "reps": 6}]}
                    ],
                }]
                repo_sessions[:] = logged_0130
                self.assertTrue(agent_plan._logged_set_on(logged_0130, PREV_DAY))
                self.assertFalse(agent_plan._logged_set_on(logged_0130, DAY))

                # After logging one set at 01:30 ET, local planner shows remainder LOCAL_A[1:],
                # but all three surfaces keep the pinned 2026-11-24 list.
                p_after_log = _payload(
                    LOCAL_A[1:], logged_0130, local_today=local_today, training_day=train_day, session_type="push"
                )
                s_dash = _overlay_agent_workout(copy.deepcopy(p_after_log), UID, read_only=True, pin=True)
                s_quest = _overlay_agent_workout(copy.deepcopy(p_after_log), UID, read_only=False)
                s_feed = _overlay_agent_workout(copy.deepcopy(p_after_log), UID, read_only=True)
                for served in (s_dash, s_quest, s_feed):
                    for surface in _three_surfaces(served):
                        self.assertEqual(surface, _sig(LOCAL_A))
                self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))

            # --- 04:00 ET on 2026-11-25 (new training day 2026-11-25) ---
            presented_as_of.clear()
            with mock.patch("rt_dashboard.timeutil.local_now", return_value=t_0400):
                local_today_4 = local_today_iso("America/New_York", now=t_0400)
                train_day_4 = training_day_iso(now=t_0400, tz_name="America/New_York")
                self.assertEqual(local_today_4, DAY)
                self.assertEqual(train_day_4, DAY)

                p_after_roll = _payload(
                    PULL_NEXT,
                    logged_0130,
                    local_today=local_today_4,
                    training_day=train_day_4,
                    session_type="pull",
                )
                # Read-only agent token must still never pin.
                _overlay_agent_workout(copy.deepcopy(p_after_roll), UID, read_only=True)
                self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))

                # Dashboard pin writes under 2026-11-25 and leaves 2026-11-24 intact.
                s_dash_4 = _overlay_agent_workout(copy.deepcopy(p_after_roll), UID, read_only=True, pin=True)
                s_quest_4 = _overlay_agent_workout(copy.deepcopy(p_after_roll), UID, read_only=False)
                s_feed_4 = _overlay_agent_workout(copy.deepcopy(p_after_roll), UID, read_only=True)

                self.assertIn(DAY, presented_as_of)
                self.assertEqual(
                    _sig(workout_plan_store.load_last_good_workout_plan(UID, DAY)["exercises"]),
                    _sig(PULL_NEXT),
                )
                self.assertEqual(
                    _sig(workout_plan_store.load_last_good_workout_plan(UID, PREV_DAY)["exercises"]),
                    _sig(LOCAL_A),
                )
                for served in (s_dash_4, s_quest_4, s_feed_4):
                    for surface in _three_surfaces(served):
                        self.assertEqual(surface, _sig(PULL_NEXT))

    def test_dashboard_built_payload_rollover_end_to_end_at_0130_and_0400_et(self):
        import server
        from rt_dashboard.models import ExerciseEntry, HealthSnapshot, Session, SetEntry
        from rt_dashboard.training_day import default_log_date

        t_0130 = datetime(2026, 11, 25, 1, 30, tzinfo=ET)
        t_0400 = datetime(2026, 11, 25, 4, 0, tzinfo=ET)
        snap = HealthSnapshot()
        in_memory_sessions = []

        class _MemWorkoutRepo:
            def count(self):
                return len(in_memory_sessions)

            def list_sessions(self):
                return list(in_memory_sessions)

            def ensure_seeded_from_workspace(self, _workspace_dir):
                return {"ok": True, "seeded": False, "count": len(in_memory_sessions)}

        mem_repo = _MemWorkoutRepo()

        with tempfile.TemporaryDirectory(prefix="fitdash-1432-") as td:
            root = Path(td)
            env = {
                "FITDASH_BUILD_PARALLEL": "0",
                "FITDASH_COACH_STATE_DIR": str(root / "coach"),
                "RESISTANCE_DASHBOARD_CONFIG_DIR": str(root / "config"),
                "FITDASH_PHASE_BAROMETER_DIR": str(root / "phase"),
                "FITDASH_HSA_DIR": str(root / "hsa"),
                "FITDASH_LABS_DIR": str(root / "labs"),
                "DASHBOARD_CACHE_DIR": str(root / "cache"),
                "LOCAL_WORKSPACE_DIR": str(root / "workspace"),
                "FITDASH_QUEST_GT_SYNC": "0",
                "GITHUB_PREFER_LOCAL": "1",
                "TURSO_DATABASE_URL": "",
                "TURSO_AUTH_TOKEN": "",
                "FITDASH_TZ": "America/New_York",
            }
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch("rt_dashboard.dashboard_cache.CACHE_DIR", root / "cache"), \
                 mock.patch.object(server, "UserStore", return_value=mock.Mock(get_health_refresh_token=mock.Mock(return_value=None))), \
                 mock.patch.object(server, "get_workout_repo", return_value=mem_repo), \
                 mock.patch("rt_dashboard.workout_repo.get_repo", return_value=mem_repo), \
                 mock.patch.object(server, "load_health_cache", return_value=(snap, time.time(), {"hit": True, "fresh": True, "age_sec": 1})), \
                 mock.patch.object(server, "hidrate_credentials_present", return_value=False), \
                 mock.patch.object(server, "maybe_schedule_background_refresh", return_value=False), \
                 mock.patch.object(server, "save_health_cache", return_value=None), \
                 mock.patch("rt_dashboard.grok_ask.resolve_xai_credentials", return_value={"token": None, "expired": False, "source": "none"}):
                # 1) Frozen at 2026-11-25 01:30 ET: dashboard-built payload pins to 2026-11-24.
                with mock.patch.object(server, "local_now", return_value=t_0130), \
                     mock.patch("rt_dashboard.timeutil.local_now", return_value=t_0130):
                    built_0130 = server.build_dashboard_data(force_refresh=False, user_id=UID)
                    self.assertEqual(built_0130["meta"]["local_today"], DAY)
                    self.assertEqual(built_0130["meta"]["training_day"], PREV_DAY)
                    local_plan_0130 = copy.deepcopy(built_0130["workout_store"]["plan"])
                    self.assertTrue(local_plan_0130.get("exercises"))

                    s_dash = server._overlay_agent_workout(copy.deepcopy(built_0130), UID, read_only=True, pin=True)
                    s_quest = server._overlay_agent_workout(copy.deepcopy(built_0130), UID, read_only=False)
                    s_feed = server._overlay_agent_workout(copy.deepcopy(built_0130), UID, read_only=True)

                    pinned_24 = workout_plan_store.load_last_good_workout_plan(UID, PREV_DAY)
                    self.assertIsNotNone(pinned_24)
                    self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))
                    want_24 = _names(pinned_24["exercises"])
                    self.assertEqual(want_24, _names(local_plan_0130["exercises"]))
                    for served in (s_dash, s_quest, s_feed):
                        self.assertEqual(_names(served["workout_store"]["plan"]["exercises"]), want_24)
                        self.assertEqual(_names(served["coach"]["today"]["workout"]["exercises"]), want_24)
                        self.assertEqual(
                            _names(export_agent_today(served)["today"]["workout"]["plan_exercises"]),
                            want_24,
                        )

                    # Log 1 set at 01:30 ET; default_log_date lands on 2026-11-24.
                    log_day = default_log_date(now=t_0130, tz_name="America/New_York")
                    self.assertEqual(log_day, PREV_DAY)
                    first_lift = pinned_24["exercises"][0]
                    in_memory_sessions.append(
                        Session(
                            date=log_day,
                            session_type=str(pinned_24.get("session_type") or "push"),
                            exercises=[
                                ExerciseEntry(
                                    name=str(first_lift["name"]),
                                    sets=[SetEntry(weight_lbs=50.0, sets=1, reps=6)],
                                )
                            ],
                            closed_at="2026-11-25T01:30:00-05:00",
                            status="in_progress",
                        )
                    )
                    built_after_log = server.build_dashboard_data(force_refresh=False, user_id=UID)
                    self.assertTrue(agent_plan._logged_set_on(built_after_log["sessions"], PREV_DAY))
                    self.assertFalse(agent_plan._logged_set_on(built_after_log["sessions"], DAY))

                    s_dash_2 = server._overlay_agent_workout(copy.deepcopy(built_after_log), UID, read_only=True, pin=True)
                    s_quest_2 = server._overlay_agent_workout(copy.deepcopy(built_after_log), UID, read_only=False)
                    s_feed_2 = server._overlay_agent_workout(copy.deepcopy(built_after_log), UID, read_only=True)
                    for served in (s_dash_2, s_quest_2, s_feed_2):
                        self.assertEqual(_names(served["workout_store"]["plan"]["exercises"]), want_24)
                        self.assertEqual(_names(served["coach"]["today"]["workout"]["exercises"]), want_24)
                        self.assertEqual(
                            _names(export_agent_today(served)["today"]["workout"]["plan_exercises"]),
                            want_24,
                        )
                    self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))

                # 2) Frozen at 2026-11-25 04:00 ET: rolls over to 2026-11-25, new pin uses 2026-11-25.
                with mock.patch.object(server, "local_now", return_value=t_0400), \
                     mock.patch("rt_dashboard.timeutil.local_now", return_value=t_0400):
                    built_0400 = server.build_dashboard_data(force_refresh=False, user_id=UID)
                    self.assertEqual(built_0400["meta"]["local_today"], DAY)
                    self.assertEqual(built_0400["meta"]["training_day"], DAY)
                    self.assertTrue(built_0400["workout_store"]["plan"].get("exercises"))

                    # Agent-token read-only path never pins.
                    server._overlay_agent_workout(copy.deepcopy(built_0400), UID, read_only=True)
                    self.assertIsNone(workout_plan_store.load_last_good_workout_plan(UID, DAY))

                    s_dash_4 = server._overlay_agent_workout(copy.deepcopy(built_0400), UID, read_only=True, pin=True)
                    s_quest_4 = server._overlay_agent_workout(copy.deepcopy(built_0400), UID, read_only=False)
                    s_feed_4 = server._overlay_agent_workout(copy.deepcopy(built_0400), UID, read_only=True)

                    pinned_25 = workout_plan_store.load_last_good_workout_plan(UID, DAY)
                    self.assertIsNotNone(pinned_25)
                    want_25 = _names(pinned_25["exercises"])
                    self.assertTrue(want_25)
                    # 2026-11-24 row remains intact.
                    self.assertEqual(_names(workout_plan_store.load_last_good_workout_plan(UID, PREV_DAY)["exercises"]), want_24)
                    for served in (s_dash_4, s_quest_4, s_feed_4):
                        self.assertEqual(_names(served["workout_store"]["plan"]["exercises"]), want_25)
                        self.assertEqual(_names(served["coach"]["today"]["workout"]["exercises"]), want_25)
                        self.assertEqual(
                            _names(export_agent_today(served)["today"]["workout"]["plan_exercises"]),
                            want_25,
                        )

    def test_older_caller_omitting_meta_training_day_falls_back(self):
        self.assertEqual(
            agent_plan.payload_plan_day({"meta": {"local_today": "2026-11-25"}, "coach": {"today": {"date": "2026-11-24"}}}),
            "2026-11-24",
        )
        self.assertEqual(
            agent_plan.payload_plan_day({"meta": {"local_today": "2026-11-25"}, "coach": {"today": {}}}),
            "2026-11-25",
        )
        self.assertEqual(
            agent_plan.payload_plan_day({
                "meta": {"local_today": "2026-11-25", "training_day": "2026-11-24"},
                "coach": {"today": {"date": "2026-11-25"}},
            }),
            "2026-11-24",
        )


if __name__ == "__main__":
    unittest.main()
