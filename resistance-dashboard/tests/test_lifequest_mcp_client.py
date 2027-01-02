"""Life Quest MCP client talks newline JSON-RPC to the real fitdash-mcp server."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))

from rt_dashboard.lifequest import score_sources  # noqa: E402
from rt_dashboard.lifequest_mcp import (  # noqa: E402
    McpStdioClient,
    fitdash_mcp_command,
    fitdash_mcp_server,
    load_sources_via_mcp,
    repo_root,
)

TOKEN = "lifequest-mcp-test-token"


class _Stub(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        auth = self.headers.get("Authorization") or ""
        if auth != f"Bearer {TOKEN}":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"ok":false}')
            return
        path = self.path.split("?", 1)[0]
        bodies = {
            "/api/agent/sleep_history": {
                "ok": True,
                "data": {"nights": [{"date": "2027-01-02", "sleep_hours": 7.9, "record_id": "sleep:2027-01-02"}]},
            },
            "/api/agent/logs": {
                "ok": True,
                "data": {
                    "meals": [{"date": "2027-01-02", "protein_g": 180, "log_id": "m1"}],
                    "sessions": [{"date": "2027-01-02", "session_type": "pull", "exercises": [{"name": "Row"}]}],
                },
            },
            "/api/agent/workout_plans": {
                "ok": True,
                "data": {
                    "plans": [
                        {
                            "date": "2027-01-02",
                            "plan": {"session_type": "pull", "exercises": [{"name": "Row", "sets": 3}]},
                        }
                    ]
                },
            },
            "/api/agent/labs": {"ok": True, "labs": {"panels": []}},
        }
        body = bodies.get(path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class LifeQuestMcpClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def _env(self):
        env = os.environ.copy()
        env["FITDASH_API_BASE"] = self.base
        env["FITDASH_PROXY"] = ""
        env["FITDASH_AGENT_TOKEN"] = TOKEN
        env.pop("FITDASH_AGENT_TOKEN_FILE", None)
        return env

    def test_default_server_path_is_repo_root(self):
        self.assertEqual(repo_root(), REPO)
        self.assertTrue(fitdash_mcp_server().is_file())
        self.assertEqual(fitdash_mcp_server(), REPO / "tools" / "fitdash-mcp" / "server.py")
        cmd = fitdash_mcp_command()
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(Path(cmd[1]), fitdash_mcp_server())
        from rt_dashboard.lifequest_mcp import cash_mcp_command, cash_mcp_server

        self.assertEqual(cash_mcp_server(), REPO / "tools" / "cash-streams-mcp" / "server.py")
        cash_cmd = cash_mcp_command()
        self.assertEqual(Path(cash_cmd[1]), cash_mcp_server())

    def test_real_server_initialize_list_and_four_tools(self):
        env = self._env()
        cmd = [sys.executable, str(REPO / "tools" / "fitdash-mcp" / "server.py")]
        with McpStdioClient(cmd, env=env, timeout=10) as client:
            listed = client.list_tools()
            names = {t.get("name") for t in listed.get("tools") or []}
            for name in ("get_sleep_history", "fitdash_logs", "get_workout_plans", "get_labs"):
                self.assertIn(name, names)
            sleep = client.call_tool("get_sleep_history", {"from_date": "2027-01-02", "to_date": "2027-01-02"})
            logs = client.call_tool("fitdash_logs", {"from_date": "2027-01-02", "to_date": "2027-01-02"})
            plans = client.call_tool("get_workout_plans", {"from_date": "2027-01-02", "to_date": "2027-01-02"})
            labs = client.call_tool("get_labs", {})
        self.assertEqual(sleep["data"]["nights"][0]["sleep_hours"], 7.9)
        self.assertEqual(logs["data"]["meals"][0]["protein_g"], 180)
        self.assertEqual(plans["data"]["plans"][0]["date"], "2027-01-02")
        self.assertEqual(labs["labs"]["panels"], [])

    def test_load_sources_uses_real_server(self):
        env_keys = {
            "FITDASH_API_BASE": self.base,
            "FITDASH_PROXY": "",
            "FITDASH_AGENT_TOKEN": TOKEN,
            "LIFEQUEST_FITDASH_MCP_PYTHON": sys.executable,
            "LIFEQUEST_MCP_TIMEOUT": "10",
        }
        old = {k: os.environ.get(k) for k in env_keys}
        os.environ.update(env_keys)
        os.environ.pop("LIFEQUEST_FITDASH_MCP_CMD", None)
        try:
            sources = load_sources_via_mcp(today="2027-01-02")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(sources["sleep"][0]["sleep_hours"], 7.9)
        self.assertEqual(sources["plans"]["2027-01-02"]["session_type"], "pull")
        self.assertNotIn("needs data: fitdash-mcp unavailable", sources["mcp_missing"])

    def test_lifequest_unlocks_from_real_cash_mcp(self):
        import shutil
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        data = Path(tmp.name) / "data"
        data.mkdir()
        fix = REPO / "tools" / "cash-streams-mcp" / "tests" / "fixtures"
        for name in (
            "gig_daily_avg.json",
            "gig_earnings_daily.csv",
            "weekly_gig_actuals_2026-12-07_to_12-13.json",
            "weekly_gig_actuals_2026-12-21_to_12-27.json",
            "weekly_gig_actuals_2027-01-04_to_2027-01-10.json",
        ):
            shutil.copy(fix / name, data / name)
        env_keys = {
            "FITDASH_API_BASE": self.base,
            "FITDASH_PROXY": "",
            "FITDASH_AGENT_TOKEN": TOKEN,
            "LIFEQUEST_FITDASH_MCP_PYTHON": sys.executable,
            "LIFEQUEST_CASH_MCP_PYTHON": sys.executable,
            "LIFEQUEST_MCP_TIMEOUT": "10",
            "CASH_STREAMS_DATA_DIR": str(data),
        }
        old = {k: os.environ.get(k) for k in env_keys}
        os.environ.update(env_keys)
        os.environ.pop("LIFEQUEST_FITDASH_MCP_CMD", None)
        os.environ.pop("LIFEQUEST_CASH_MCP_CMD", None)
        try:
            sources = load_sources_via_mcp(today="2027-01-06")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tmp.cleanup()
        self.assertFalse(sources["gig"].get("lock_reason"))
        self.assertEqual(sources["gig"]["avg"]["avg_28d"], 141.25)
        day = next(r for r in sources["gig"]["daily"] if r["date"] == "2027-01-06")
        self.assertEqual(day["total"], 170.0)
        self.assertIsNone(day["uber"])
        view = score_sources(sources, today="2027-01-06")
        payout = next(c for c in view["today_quests"] if c["id"] == "road_day_payout")
        self.assertNotEqual(payout["status"], "locked")
        self.assertEqual(view["gig"]["avg_28d"], 141.25)
        week = next(r for r in sources["gig"]["weekly"] if r["week_start"] == "2027-01-04")
        self.assertEqual(week["total"], 1060.00)
        self.assertIn("weekly_gig_actuals_2027-01-04", week["source_file"])

    def test_cash_mcp_down_is_isolated_from_fitdash(self):
        env_keys = {
            "FITDASH_API_BASE": self.base,
            "FITDASH_PROXY": "",
            "FITDASH_AGENT_TOKEN": TOKEN,
            "LIFEQUEST_FITDASH_MCP_PYTHON": sys.executable,
            "LIFEQUEST_CASH_MCP_PYTHON": "/nonexistent/cash-streams-mcp-python",
            "LIFEQUEST_MCP_TIMEOUT": "2",
        }
        old = {k: os.environ.get(k) for k in env_keys}
        os.environ.update(env_keys)
        try:
            sources = load_sources_via_mcp(today="2027-01-02")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(sources["sleep"][0]["sleep_hours"], 7.9)
        self.assertEqual(sources["gig"]["lock_reason"], "needs data: cash-streams-mcp unavailable")
        view = score_sources(sources, today="2027-01-02")
        payout = next(c for c in view["today_quests"] if c["id"] == "road_day_payout")
        self.assertEqual(payout["lock_reason"], "needs data: cash-streams-mcp unavailable")

    def test_timeout_kills_hung_server(self):
        hung = [
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ]
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            with McpStdioClient(hung, env=os.environ.copy(), timeout=0.4):
                pass
        self.assertLess(time.monotonic() - started, 5)

    def test_unavailable_training_card_says_needs_data(self):
        view = score_sources(
            {
                "gig": {"lock_reason": "needs data: cash-streams-mcp unavailable", "present": False, "empty": True},
                "sleep": [],
                "nutrition": [],
                "food_logs": [],
                "sessions": [],
                "plans": {},
                "mcp_missing": ["needs data: fitdash-mcp unavailable"],
            },
            today="2027-01-02",
        )
        card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["status"], "needs_data")
        self.assertIn("needs data:", card["detail"])
        self.assertNotIn("no planned training session", card["detail"])

    def test_plan_range_is_current_week_only(self):
        seen = {}

        def fake(name, args=None):
            seen[name] = args or {}
            if name == "get_sleep_history":
                return {"data": {"nights": []}}
            if name == "fitdash_logs":
                return {"data": {"meals": [], "sessions": []}}
            if name == "get_workout_plans":
                return {"data": {"plans": []}}
            if name == "get_labs":
                return {"ok": True, "labs": {"panels": []}}
            raise AssertionError(name)

        load_sources_via_mcp(today="2027-01-06", call_tool=fake)
        plan_args = seen["get_workout_plans"]
        self.assertEqual(plan_args["from_date"], "2027-01-04")
        self.assertEqual(plan_args["to_date"], "2027-01-06")
        start = __import__("datetime").date.fromisoformat(plan_args["from_date"])
        end = __import__("datetime").date.fromisoformat(plan_args["to_date"])
        self.assertLessEqual((end - start).days + 1, 7)
        sleep_args = seen["get_sleep_history"]
        self.assertEqual(sleep_args["to_date"], "2027-01-06")

    def test_one_tool_failure_does_not_block_later_tools(self):
        called = []

        def fake(name, args=None):
            called.append(name)
            if name == "get_workout_plans":
                raise TimeoutError("slow plans")
            if name == "get_sleep_history":
                return {"data": {"nights": [{"date": "2027-01-06", "sleep_hours": 8.0}]}}
            if name == "fitdash_logs":
                return {"data": {"meals": [{"date": "2027-01-06", "protein_g": 180}], "sessions": []}}
            if name == "get_labs":
                return {"ok": True, "labs": {"panels": [{"id": "p1"}]}}
            raise AssertionError(name)

        sources = load_sources_via_mcp(
            today="2027-01-06",
            call_tool=fake,
            call_cash_tool=lambda name, args=None: (_ for _ in ()).throw(RuntimeError("cash unused")),
        )
        self.assertEqual(called, ["get_sleep_history", "fitdash_logs", "get_workout_plans", "get_labs"])
        self.assertIn("needs data: get_workout_plans unavailable", sources["mcp_missing"])
        self.assertEqual(sources["labs"]["labs"]["panels"][0]["id"], "p1")
        view = score_sources(sources, today="2027-01-06")
        card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["detail"], "needs data: get_workout_plans unavailable")

    def test_training_card_names_planned_workout_type_from_get_workout_plans(self):
        def fake(name, args=None):
            if name == "get_sleep_history":
                return {"data": {"nights": []}}
            if name == "fitdash_logs":
                return {"data": {"meals": [], "sessions": []}}
            if name == "get_workout_plans":
                return {
                    "data": {
                        "plans": [
                            {
                                "date": "2027-01-06",
                                "plan": {
                                    "session_type": "legs",
                                    "is_rest_day": False,
                                    "exercises": [{"name": "Squat", "sets": 3, "reps": 8}],
                                },
                            }
                        ]
                    }
                }
            if name == "get_labs":
                return {"ok": True, "labs": {"panels": []}}
            raise AssertionError(name)

        sources = load_sources_via_mcp(
            today="2027-01-06",
            call_tool=fake,
            call_cash_tool=lambda name, args=None: (_ for _ in ()).throw(RuntimeError("cash unused")),
        )
        view = score_sources(sources, today="2027-01-06")
        card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["title"], "Planned Legs session logged")
        self.assertEqual(card["status"], "open")
        self.assertEqual(card["detail"], "planned, not logged yet")

    def test_training_card_falls_back_when_get_workout_plans_has_no_plan_for_today(self):
        def fake(name, args=None):
            if name == "get_sleep_history":
                return {"data": {"nights": []}}
            if name == "fitdash_logs":
                return {"data": {"meals": [], "sessions": []}}
            if name == "get_workout_plans":
                return {
                    "data": {
                        "plans": [
                            {
                                "date": "2027-01-05",
                                "plan": {
                                    "session_type": "legs",
                                    "is_rest_day": False,
                                    "exercises": [{"name": "Squat", "sets": 3, "reps": 8}],
                                },
                            }
                        ]
                    }
                }
            if name == "get_labs":
                return {"ok": True, "labs": {"panels": []}}
            raise AssertionError(name)

        sources = load_sources_via_mcp(
            today="2027-01-06",
            call_tool=fake,
            call_cash_tool=lambda name, args=None: (_ for _ in ()).throw(RuntimeError("cash unused")),
        )
        view = score_sources(sources, today="2027-01-06")
        card = next(c for c in view["today_quests"] if c["id"] == "iron_training")
        self.assertEqual(card["title"], "Planned training session logged")
        self.assertEqual(card["status"], "open")
        self.assertEqual(card["detail"], "no planned training session")

    def test_workout_plans_range_is_one_read(self):
        from rt_dashboard.workout_plan_store import load_workout_plans_range

        src = (ROOT / "rt_dashboard" / "workout_plan_store.py").read_text(encoding="utf-8")
        fn = src[src.index("def load_workout_plans_range") : src.index("def load_last_good_workout_plan")]
        self.assertIn("local_today >= ?", fn)
        self.assertNotIn("load_last_good_workout_plan", fn)
        server = (ROOT / "server.py").read_text(encoding="utf-8")
        block = server[server.index('"/api/agent/workout_plans"') : server.index('if parsed.path == "/api/agent/steps_history"')]
        self.assertIn("load_workout_plans_range", block)
        self.assertNotIn("load_last_good_workout_plan", block)


if __name__ == "__main__":
    unittest.main()
