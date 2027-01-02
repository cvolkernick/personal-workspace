"""Today stays FitDash-only; Life Quest lives on the Quest tab.

Presentation move after #1581. Scoring, /api/lifequest, and the XP ledger
are unchanged.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "lifequest.js").read_text(encoding="utf-8")
SW = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
FIX = ROOT / "tests" / "fixtures" / "lifequest"

TODAY_FORBIDDEN = (
    "lifequest-section",
    "lifequest-body",
    "Life Quest",
    "lq-card",
    "lq-quest",
    "The $150 Road",
    "Iron Body",
    "28-day gig",
    "gig payout",
    "Day payout",
    "Instacart payout",
    "Drive block starts on time",
)


def _today_markup(html: str) -> str:
    """Today panels sit between the full-day guide and the Quest section."""
    start = html.index('id="today-hub"')
    end = html.index('<section class="card lq-card" id="lifequest-section"')
    return html[start:end]


def _nav(html: str) -> str:
    start = html.index('<nav class="mobile-tabbar"')
    return html[start : html.index("</nav>", start)]


class TodayHasNoLifeQuest(unittest.TestCase):
    def test_today_starts_with_full_day_guide(self):
        hub = HTML.index('id="today-hub"')
        quest = HTML.index('id="lifequest-section"')
        self.assertLess(hub, quest)
        self.assertIn("Today · full-day guide", HTML[hub : hub + 400])
        before_hub = HTML[:hub]
        self.assertNotIn("lifequest-section", before_hub)
        self.assertNotIn("Life Quest", before_hub)

    def test_today_panels_have_no_lifequest_or_gig(self):
        today = _today_markup(HTML)
        self.assertIn('id="today-hub"', today)
        self.assertIn('id="recovery-card"', today)
        self.assertIn('id="nutrition-stats"', today)
        self.assertNotIn('data-m-panel="today"', HTML[HTML.index('id="lifequest-section"') :])
        for m in re.finditer(r'data-m-panel="today"', HTML):
            self.assertLess(m.start(), HTML.index('id="lifequest-section"'))
        for needle in TODAY_FORBIDDEN:
            self.assertNotIn(needle, today, needle)
        self.assertNotRegex(today, r"\bgig\b", re.I)
        self.assertNotIn("fleet", today.lower())
        self.assertNotIn("campaign", today.lower())

    def test_quest_tab_and_panel_exist(self):
        nav = _nav(HTML)
        self.assertIn('data-m-tab="quest"', nav)
        self.assertIn(">Quest<", nav)
        self.assertIn('id="lifequest-section"', HTML)
        self.assertIn('data-m-panel="quest"', HTML)
        self.assertIn('body.m-shell[data-m-active="quest"] [data-m-panel="quest"]', CSS)
        section = HTML[HTML.index('id="lifequest-section"') :]
        section = section[: section.index("</section>")]
        self.assertIn("Life Quest", section)
        self.assertIn("The $150 Road and Iron Body", section)
        self.assertIn('id="lifequest-body"', section)

    def test_tab_bar_scrolls_instead_of_wrapping(self):
        self.assertIn("overflow-x: auto", CSS)
        phone = CSS[CSS.index("@media (max-width: 720px)") :]
        self.assertIn("flex-wrap: nowrap", phone)
        self.assertIn("overflow-x: auto", phone)
        self.assertIn('const CACHE = "fitdash-shell-v201"', SW)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class QuestTabRendersLifeQuest(unittest.TestCase):
    def test_render_fixture_view_has_campaigns_quests_locks_gig(self):
        import sys

        sys.path.insert(0, str(ROOT))
        from rt_dashboard.lifequest import load_gig_inbox, score_sources

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        inbox = Path(tmp.name) / "inbox"
        inbox.mkdir()
        for name in (
            "gig_daily_avg.json",
            "weekly_gig_actuals_2026-12-07.json",
            "weekly_gig_actuals_2026-12-21.json",
            "weekly_gig_actuals_2027-01-04.json",
        ):
            shutil.copy(FIX / name, inbox / name)
        shutil.copy(FIX / "gig_earnings_daily.csv", inbox / "gig_earnings_daily.csv")
        sources = {
            "sleep": [
                {"date": "2027-01-06", "sleep_hours": 7.65, "record_id": "sleep:2027-01-06"}
            ],
            "nutrition": [
                {"date": "2027-01-06", "protein_g": 180, "record_id": "nutrition:2027-01-06"}
            ],
            "food_logs": [],
            "sessions": [],
            "plans": {},
            "gig": load_gig_inbox(inbox),
        }
        with mock.patch.dict(os.environ, {"LIFEQUEST_GIG_INBOX": str(inbox)}, clear=False):
            view = score_sources(sources, today="2027-01-06")
        harness = r"""
const view = VIEW_JSON;
const els = { "lifequest-body": { innerHTML: "" } };
global.window = global;
global.document = {
  readyState: "loading",
  getElementById: (id) => els[id] || null,
  addEventListener() {},
};
global.fetch = async () => ({ ok: true, json: async () => ({ ok: true, lifequest: view }) });
""" + JS + r"""
FitDashLifeQuest.render(view);
process.stdout.write(els["lifequest-body"].innerHTML);
"""
        script = harness.replace("VIEW_JSON", json.dumps(view))
        proc = subprocess.run(
            ["node", "-e", script],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        html = proc.stdout
        for needle in (
            "XP · Level",
            "to next level",
            "28-day gig avg",
            "Gig sync:",
            "gig_daily_avg.json",
            "The $150 Road",
            "Iron Body",
            "Drive block starts on time",
            "Day payout at or above $150",
            "Instacart payout today",
            "Sleep at least 7.5 h",
            "Lab retest booked",
            "Labs improved vs baseline",
            "needs source: actual drive start time",
            "needs source: daily Instacart column",
            "needs source: lab results/calendar",
            "Badges",
            "Ramp",
            "This week",
        ):
            self.assertIn(needle, html, needle)
        self.assertNotIn("<button", html.lower())
        self.assertNotIn("Today · full-day guide", html)


if __name__ == "__main__":
    unittest.main()
