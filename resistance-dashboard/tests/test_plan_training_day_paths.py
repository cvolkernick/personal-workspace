"""All workout-plan paths use the same training day before and after 04:00 ET."""

from __future__ import annotations

import copy
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import server
from rt_dashboard import agent_plan, gym_calendar, timeutil, training_day
from rt_dashboard import workout_plan_store as store
from rt_dashboard.models import HealthSnapshot

ET = ZoneInfo("America/New_York")
UID = "training-day-user"


def plan(letter, prefix):
    rows = [
        {
            "name": prefix + " " + name,
            "sets": 3,
            "reps": 8,
            "weight_lbs": 50,
            "prescription": {"sets": 3, "reps": 8, "weight_lbs": 50},
        }
        for name in ("First Lift", "Second Lift", "Third Lift", "Fourth Lift")
    ]
    return {"session_type": letter, "is_rest_day": False, "source": "grok", "exercises": rows}


class Repo:
    def count(self):
        return 0

    def list_sessions(self):
        return []

    def ensure_seeded_from_workspace(self, _workspace_dir):
        return {"ok": True, "seeded": False, "count": 0}


class TrainingDayPlanPathsTests(unittest.TestCase):
    def setUp(self):
        store.clear_memory_workout_plans()
        self.addCleanup(store.clear_memory_workout_plans)

    def check_paths(self, clock, expected, untouched):
        from api.ask.plan import ask_plan_body
        from api.workout._util import _agent_today_from_stores

        real_local_now = timeutil.local_now

        def frozen(preferred=None, *, now=None):
            return real_local_now(preferred, now=now if now is not None else clock)

        writes = []
        with tempfile.TemporaryDirectory(prefix="fitdash-training-day-") as td, ExitStack() as stack:
            root = Path(td)
            repo = Repo()

            def patch(target, **kw):
                return stack.enter_context(mock.patch(target, **kw))

            def obj(target, name, **kw):
                return stack.enter_context(mock.patch.object(target, name, **kw))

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
                "DASHBOARD_TZ": "America/New_York",
                "FITDASH_USER_ID": UID,
                "FITDASH_INVENTORY_AGENT_USER_ID": UID,
                "FITDASH_PLAN_WRITE_GUARD": "1",
            }
            stack.enter_context(mock.patch.dict(os.environ, env, clear=False))
            patch("rt_dashboard.turso_http.turso_enabled", return_value=False)
            patch("rt_dashboard.dashboard_cache.CACHE_DIR", new=root / "cache")
            obj(server, "UserStore", return_value=mock.Mock(get_health_refresh_token=mock.Mock(return_value=None)))
            obj(server, "get_workout_repo", return_value=repo)
            patch("rt_dashboard.workout_repo.get_repo", return_value=repo)
            obj(server, "load_health_cache", return_value=(HealthSnapshot(), time.time(), {"hit": True, "fresh": True, "age_sec": 1}))
            obj(server, "hidrate_credentials_present", return_value=False)
            obj(server, "maybe_schedule_background_refresh", return_value=False)
            obj(server, "save_health_cache", return_value=None)
            patch("rt_dashboard.grok_ask.resolve_xai_credentials", return_value={"token": None, "expired": False, "source": "none"})
            patch("rt_dashboard.timeutil.local_now", side_effect=frozen)
            obj(server, "local_now", side_effect=frozen)
            patch("rt_dashboard.timeutil.local_today_iso", side_effect=lambda preferred=None, *, now=None: frozen(preferred, now=now).strftime("%Y-%m-%d"))

            # Legacy row under the calendar day must remain byte-for-byte unchanged.
            other_plan = plan("push", "Legacy")
            store._MEMORY[store._mem_key(UID, untouched)] = copy.deepcopy(other_plan)

            dashboard = server.build_dashboard_data(force_refresh=False, user_id=UID)
            self.assertEqual(dashboard["meta"]["training_day"], expected)
            letter = (dashboard.get("workout_store") or {}).get("next_session_type") or "push"
            if letter not in ("push", "pull", "legs"):
                letter = "push"
            generated = plan(letter, "Current")
            generated["date"] = expected

            real_save = store.save_last_good_workout_plan

            def record(user_id, day, value):
                writes.append(str(day)[:10])
                return real_save(user_id, day, value)

            patch("rt_dashboard.workout_plan_store.save_last_good_workout_plan", side_effect=record)
            patch("rt_dashboard.agent_plan.save_last_good_workout_plan", side_effect=record)
            patch("rt_dashboard.agent_plan._with_gym_calendar", side_effect=lambda result, *a, **kw: result)
            generate_result = lambda *a, **kw: {"ok": True, "workout": copy.deepcopy(generated)}
            ask_generate = patch("rt_dashboard.grok_planner.generate_grok_plans", side_effect=generate_result)
            default_generate = patch("rt_dashboard.agent_plan.generate_grok_plans", side_effect=generate_result)

            # /api/ask/plan
            status, body = ask_plan_body({}, {}, user={"id": UID}, dashboard=copy.deepcopy(dashboard))
            self.assertEqual(status, 200, body)
            self.assertEqual(ask_generate.call_args.kwargs["as_of"], expected)
            self.assertTrue(body["persist"]["ok"], body)
            self.assertEqual(writes, [expected])

            # Default generation loads its own context, which must also use the training day.
            patch("api.dashboard._load_sessions", return_value=([], [], "memory"))
            patch("rt_dashboard.google_health.GoogleHealthClient.credentials_present", return_value=False)
            patch("api.dashboard.request_tz_name", return_value="America/New_York")
            context = agent_plan._load_generate_kwargs(UID, headers={})
            self.assertEqual(context["day"], expected)
            self.assertEqual(context["training_day"], expected)

            # Force a new write through default generation.
            writes_before = len(writes)
            generated_default = agent_plan.ensure_today_grok_plan(UID, force=True, headers={})
            if generated_default.get("generated"):
                self.assertEqual(default_generate.call_args.kwargs.get("as_of"), expected)
            self.assertEqual(
                set(writes), {expected}, generated_default
            )
            self.assertGreater(len(writes), writes_before, generated_default)

            explicit_default_context = agent_plan.ensure_today_grok_plan(
                UID,
                force=True,
                headers={},
                context={"catalog": {"exercises": [{"id": "x", "name": "X"}]},
                         "stamped": {"session_type": letter, "is_rest_day": False, "exercises": []},
                         "sessions": []},
            )
            self.assertEqual(
                (explicit_default_context.get("persist") or {}).get("key", {}).get("local_today"),
                expected,
                explicit_default_context,
            )

            # Cookie-less Today reads the same row.
            patch("rt_dashboard.hidrate_client.hidrate_hydration_samples", return_value=[])
            patch("rt_dashboard.hidrate_client.hidrate_bottle_charge", return_value={"available": False})
            read_days = []
            real_stamp = agent_plan.stamp_and_fill_workout

            def track_stamp(user_id, **kw):
                read_days.append(kw["day"])
                return real_stamp(user_id, **kw)

            patch("rt_dashboard.agent_plan.stamp_and_fill_workout", side_effect=track_stamp)
            previous = store.load_last_good_workout_plan(UID, expected)
            self.assertIsNotNone(previous)
            status, _body = _agent_today_from_stores({}, "", read_only=True)
            self.assertEqual(status, 200)
            self.assertEqual(read_days, [expected])

            # Dashboard with #1530 reads the same saved plan.
            self.assertEqual(training_day.payload_plan_day(dashboard), expected)
            if hasattr(store, "save_workout_plan_if_unchanged"):
                self.assertIs(agent_plan.payload_plan_day, training_day.payload_plan_day)
                payload = copy.deepcopy(dashboard)
                payload["workout_store"]["plan"] = {}
                dashboard_reads = []
                real_load = store.load_last_good_workout_plan

                def track_load(user_id, day):
                    dashboard_reads.append(str(day)[:10])
                    return real_load(user_id, day)

                with mock.patch.object(agent_plan, "load_last_good_workout_plan", side_effect=track_load), \
                     mock.patch.object(store, "load_last_good_workout_plan", side_effect=track_load):
                    served = server._overlay_agent_workout(payload, UID, read_only=True)
                self.assertTrue(dashboard_reads)
                self.assertEqual(dashboard_reads[0], expected)
                served_rows = served["coach"]["today"]["workout"]["exercises"]
                self.assertEqual(
                    [r["name"] for r in served_rows],
                    [r["name"] for r in previous["exercises"]],
                )

            # Gym stamps update only the current training day's plan.
            patch("rt_dashboard.gym_calendar.sync_gym_sessions", return_value={"ok": True, "created": 1})
            stamp_reads = []
            real_load = store.load_last_good_workout_plan

            def gym_load(user_id, day):
                stamp_reads.append(str(day)[:10])
                return real_load(user_id, day)

            with mock.patch.object(store, "load_last_good_workout_plan", side_effect=gym_load):
                gym_calendar.sync_gym_from_workout(
                    copy.deepcopy(previous),
                    day=clock.strftime("%Y-%m-%d"),
                    now=clock,
                    role="coach",
                    user_id=UID,
                )
            self.assertTrue(stamp_reads)
            self.assertEqual(set(stamp_reads), {expected})
            saved = store.load_last_good_workout_plan(UID, expected)
            self.assertIn(
                clock.strftime("%Y-%m-%d"),
                (saved.get("context") or {}).get("gym_chip_created") or [],
            )
            self.assertEqual(set(writes), {expected})
            self.assertEqual(store._MEMORY[store._mem_key(UID, untouched)], other_plan)

    def test_all_plan_paths_share_training_day_at_0130_et(self):
        self.check_paths(datetime(2026, 11, 25, 1, 30, tzinfo=ET), "2026-11-24", "2026-11-25")

    def test_all_plan_paths_roll_over_at_0400_et(self):
        self.check_paths(datetime(2026, 11, 25, 4, 0, tzinfo=ET), "2026-11-25", "2026-11-24")


if __name__ == "__main__":
    unittest.main()
