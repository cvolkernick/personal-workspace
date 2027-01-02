"""FitDash stays clear of Life Quest; /lifequest is the standalone page."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FITDASH = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
PAGE = (ROOT / "static" / "lifequest.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "lifequest.js").read_text(encoding="utf-8")
SERVER = (ROOT / "server.py").read_text(encoding="utf-8")


class FitDashHasNoLifeQuest(unittest.TestCase):
    def test_today_and_tab_bar_match_pre_lifequest_shell(self):
        self.assertIn("Today · full-day guide", FITDASH)
        self.assertLess(FITDASH.index("Today · full-day guide"), FITDASH.index('id="recovery-card"'))
        nav = FITDASH[FITDASH.index('<nav class="mobile-tabbar"') : FITDASH.index("</nav>")]
        self.assertEqual(
            __import__("re").findall(r'data-m-tab="(\w+)"', nav),
            ["today", "trends", "log", "kitchen", "biomarkers", "more"],
        )
        for needle in (
            "lifequest",
            "Life Quest",
            'data-m-tab="quest"',
            "The $150 Road",
            "Iron Body",
            "gig earnings",
        ):
            self.assertNotIn(needle, FITDASH)
            self.assertNotIn(needle, nav)

    def test_lifequest_page_has_no_fitdash_tab_bar(self):
        self.assertIn("<title>Life Quest</title>", PAGE)
        self.assertIn('id="lifequest-section"', PAGE)
        self.assertIn('id="auth-gate"', PAGE)
        self.assertIn("/api/auth/google/start", PAGE)
        self.assertNotIn("mobile-tabbar", PAGE)
        self.assertNotIn("data-m-tab", PAGE)
        self.assertIn('parsed.path in ("/lifequest", "/lifequest.html")', SERVER)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class LifeQuestPageRendersSections(unittest.TestCase):
    def test_render_includes_every_section(self):
        view = {
            "xp": 15,
            "level": 1,
            "launch": "2027-01-04",
            "progress": {"progress": 0.05, "xp_into_level": 15, "xp_for_next": 300},
            "campaigns": [
                {"id": "road", "title": "The $150 Road"},
                {"id": "iron", "title": "Iron Body"},
            ],
            "gig": {
                "needs_data": True,
                "avg_28d": None,
                "avg_source": "needs source: gig earnings MCP",
                "lock_reason": "needs source: gig earnings MCP",
            },
            "today_quests": [
                {
                    "id": "road_day_payout",
                    "title": "Day payout at or above $150",
                    "campaign": "road",
                    "status": "locked",
                    "lock_reason": "needs source: gig earnings MCP",
                },
                {
                    "id": "iron_sleep",
                    "title": "Sleep at least 7.5 h",
                    "campaign": "iron",
                    "status": "needs_data",
                    "detail": "needs data",
                },
            ],
            "weekly_quests": [
                {
                    "id": "road_weekly_gate",
                    "title": "Week at or above $1050",
                    "campaign": "road",
                    "status": "locked",
                    "lock_reason": "needs source: gig earnings MCP",
                }
            ],
            "bosses": [
                {
                    "id": "iron_retest_booked",
                    "title": "Lab retest booked",
                    "campaign": "iron",
                    "date": "2027-01-08",
                    "status": "locked",
                    "lock_reason": "needs source: lab results/calendar",
                }
            ],
            "badges": [
                {
                    "id": "blood_drawn",
                    "title": "Blood Drawn",
                    "unlocked": False,
                    "lock_reason": "needs source: lab results/calendar",
                    "date": "2027-01-28",
                }
            ],
            "ramp": [
                {"week_start": "2027-01-04", "daily": 150, "weekly_gate": 1050, "scored": True}
            ],
        }
        harness = (
            "const view = "
            + json.dumps(view)
            + r""";
const els = { "lifequest-body": { innerHTML: "" } };
global.window = global;
global.document = { readyState: "loading", getElementById: (id) => els[id] || null, addEventListener() {} };
"""
            + JS
            + "\nFitDashLifeQuest.render(view);\nprocess.stdout.write(els['lifequest-body'].innerHTML);\n"
        )
        proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        html = proc.stdout
        for needle in (
            "15 XP · Level 1",
            "The $150 Road",
            "Iron Body",
            "Day payout at or above $150",
            "needs source: gig earnings MCP",
            "Sleep at least 7.5 h",
            "Week at or above $1050",
            "Lab retest booked",
            "needs source: lab results/calendar",
            "Blood Drawn",
            "Ramp",
            "28-day gig avg",
        ):
            self.assertIn(needle, html, needle)


class McpSourceLock(unittest.TestCase):
    def test_missing_gig_mcp_locks_road_quests(self):
        import sys

        sys.path.insert(0, str(ROOT))
        from rt_dashboard.lifequest import score_sources
        from rt_dashboard.lifequest_mcp import load_sources_via_mcp

        def fake(name, args=None):
            if name == "get_sleep_history":
                return {"data": {"nights": [{"date": "2027-01-06", "sleep_hours": 8.0}]}}
            if name == "fitdash_logs":
                return {"data": {"meals": [{"date": "2027-01-06", "protein_g": 180}], "sessions": []}}
            if name == "get_workout_plans":
                return {"data": {"plans": []}}
            if name == "get_labs":
                return {"ok": True, "labs": {"panels": []}}
            raise AssertionError(name)

        sources = load_sources_via_mcp(today="2027-01-06", call_tool=fake)
        self.assertEqual(sources["gig"]["lock_reason"], "needs source: gig earnings MCP")
        self.assertEqual(sources["sleep"][0]["sleep_hours"], 8.0)
        view = score_sources(sources, today="2027-01-06")
        payout = next(c for c in view["today_quests"] if c["id"] == "road_day_payout")
        self.assertEqual(payout["status"], "locked")
        self.assertEqual(payout["lock_reason"], "needs source: gig earnings MCP")
        self.assertEqual(view["gig"]["avg_source"], "needs source: gig earnings MCP")

    def test_production_loader_does_not_read_fitdash_stores(self):
        src = (ROOT / "rt_dashboard" / "lifequest.py").read_text(encoding="utf-8")
        loader = src[src.index("def load_fitdash_sources") : src.index("def recompute")]
        self.assertIn("load_sources_via_mcp", loader)
        self.assertNotIn("load_health_cache", loader)
        self.assertNotIn("list_sessions", loader)
        self.assertNotIn("load_gig_inbox", loader)


if __name__ == "__main__":
    unittest.main()
