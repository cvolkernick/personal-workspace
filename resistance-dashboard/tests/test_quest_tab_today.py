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
                "avg_source": "needs data: cash-streams-mcp unavailable",
                "lock_reason": "needs data: cash-streams-mcp unavailable",
            },
            "today_quests": [
                {
                    "id": "road_day_payout",
                    "title": "Day payout at or above $150",
                    "campaign": "road",
                    "status": "locked",
                    "lock_reason": "needs data: cash-streams-mcp unavailable",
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
                    "lock_reason": "needs data: cash-streams-mcp unavailable",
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
            "needs data: cash-streams-mcp unavailable",
            "Sleep at least 7.5 h",
            "Week at or above $1050",
            "Lab retest booked",
            "needs source: lab results/calendar",
            "Blood Drawn",
            "Ramp",
            "28-day gig avg",
        ):
            self.assertIn(needle, html, needle)

    def test_render_training_card_planned_type_and_fallback(self):
        import sys

        sys.path.insert(0, str(ROOT))
        from rt_dashboard.lifequest import score_sources

        def render_html(view):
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
            return proc.stdout

        planned = score_sources(
            {
                "plans": {
                    "2027-01-06": {
                        "session_type": "legs",
                        "is_rest_day": False,
                        "exercises": [{"name": "Squat", "sets": 3, "reps": 8}],
                    }
                }
            },
            today="2027-01-06",
        )
        planned_html = render_html(planned)
        self.assertIn('data-quest="iron_training"', planned_html)
        self.assertIn("Planned Legs session logged", planned_html)
        self.assertIn("planned, not logged yet", planned_html)

        unplanned = score_sources({"plans": {}}, today="2027-01-06")
        unplanned_html = render_html(unplanned)
        self.assertIn('data-quest="iron_training"', unplanned_html)
        self.assertIn("Planned training session logged", unplanned_html)
        self.assertIn("no planned training session", unplanned_html)


class McpSourceLock(unittest.TestCase):
    def test_cash_mcp_failure_reports_unavailable(self):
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

        def cash_fail(name, args=None):
            raise RuntimeError("cash down")

        sources = load_sources_via_mcp(today="2027-01-06", call_tool=fake, call_cash_tool=cash_fail)
        self.assertEqual(sources["gig"]["lock_reason"], "needs data: cash-streams-mcp unavailable")
        self.assertEqual(sources["sleep"][0]["sleep_hours"], 8.0)
        view = score_sources(sources, today="2027-01-06")
        payout = next(c for c in view["today_quests"] if c["id"] == "road_day_payout")
        self.assertEqual(payout["status"], "locked")
        self.assertEqual(payout["lock_reason"], "needs data: cash-streams-mcp unavailable")
        self.assertEqual(view["gig"]["avg_source"], "needs data: cash-streams-mcp unavailable")

    def test_cash_mcp_unlocks_road_quests(self):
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

        def cash(name, args=None):
            if name == "get_gig_average":
                return {"avg": 141.25, "avg_28d": 141.25, "as_of": "2027-01-10", "source_file": "gig_daily_avg.json"}
            if name == "get_gig_daily":
                return {
                    "rows": [
                        {
                            "date": "2027-01-06",
                            "uber": None,
                            "lyft": 90.0,
                            "grubhub": 80.0,
                            "instacart": 12.0,
                            "total": 182.0,
                        }
                    ],
                    "has_instacart_column": True,
                    "source_file": "gig_earnings_daily.csv",
                }
            if name == "get_gig_week":
                return {
                    "week_start": (args or {}).get("week_start"),
                    "total": 1060.0,
                    "days_covered": 7,
                    "as_of": "2027-01-10",
                    "source_file": "weekly_gig_actuals_2027-01-04.json",
                }
            raise AssertionError(name)

        sources = load_sources_via_mcp(today="2027-01-06", call_tool=fake, call_cash_tool=cash)
        self.assertFalse(sources["gig"].get("lock_reason"))
        self.assertEqual(sources["gig"]["avg"]["avg_28d"], 141.25)
        self.assertIsNone(sources["gig"]["daily"][0]["uber"])
        view = score_sources(sources, today="2027-01-06")
        payout = next(c for c in view["today_quests"] if c["id"] == "road_day_payout")
        insta = next(c for c in view["today_quests"] if c["id"] == "road_instacart")
        drive = next(c for c in view["today_quests"] if c["id"] == "road_drive_block")
        self.assertNotEqual(payout["status"], "locked")
        self.assertNotEqual(insta["status"], "locked")
        self.assertEqual(drive["lock_reason"], "needs source: actual drive start time")
        self.assertEqual(view["gig"]["avg_28d"], 141.25)

    def test_production_loader_does_not_read_fitdash_stores(self):
        src = (ROOT / "rt_dashboard" / "lifequest.py").read_text(encoding="utf-8")
        loader = src[src.index("def load_fitdash_sources") : src.index("def recompute")]
        self.assertIn("load_sources_via_mcp", loader)
        self.assertNotIn("load_health_cache", loader)
        self.assertNotIn("list_sessions", loader)
        self.assertNotIn("load_gig_inbox", loader)
        self.assertNotIn("LIFEQUEST_GIG_INBOX", loader)


if __name__ == "__main__":
    unittest.main()
