"""Recovery Status training-days bar (spec 2026-12-07, Chris approved the mockup).

Display only. No Turso, no food/workout writes. The counting rules live in
static/training-days.js and are exercised by tests/training_days.js; this file
runs that script and guards the markup, the CSS, the asset pins, and that the
browser's source (``data.sessions``) matches what GET /api/agent/logs returns
when called with ``from`` at or before today-7.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rt_dashboard import agent_read  # noqa: E402

HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
SW = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "training_days_sessions.json").read_text())

RAMP = {
    1: "#f07178",
    2: "#f08c3a",
    3: "#f0c44a",
    4: "#2db866",
    5: "#2db866",
    6: "#f0c44a",
    7: "#f08c3a",
}


def card_html() -> str:
    start = HTML.index('id="recovery-card"')
    return HTML[start : HTML.index("</section>", start)]


class TrainingDaysBarTests(unittest.TestCase):
    def test_node_counting_rules_colors_label_aria(self):
        proc = subprocess.run(
            ["node", str(ROOT / "tests" / "training_days.js")],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok training-days", proc.stdout)

    def test_css_colour_ramp_matches_spec(self):
        for n, hex_ in RAMP.items():
            self.assertIn(f"--td-{n}: {hex_};", CSS)
            self.assertIn(f'.training-days[data-count="{n}"] {{\n  --td-fill: var(--td-{n});', CSS)
        self.assertIn("--td-empty: #2a3546;", CSS)
        # JS table and CSS table agree
        js = (ROOT / "static" / "training-days.js").read_text(encoding="utf-8")
        for hex_ in RAMP.values():
            self.assertIn(f'"{hex_.upper()}"', js)
        self.assertIn('"#2A3546"', js)
        # every filled segment shares one colour (no per-segment rainbow)
        self.assertNotIn("nth-child", CSS[CSS.index(".td-track") : CSS.index(".td-caption")])

    def test_card_layout_badge_in_battery_row_bar_below(self):
        card = card_html()
        self.assertNotIn("recovery-status-col", card)
        self.assertNotIn("recovery-status-col", CSS)
        # the badge is not in the static card any more; the battery panel owns its slot
        self.assertNotIn('id="recovery-badge"', card)
        self.assertIn('<div class="sb-badge-slot"><div id="recovery-badge"></div></div>', JS)
        slot = JS.index('class="sb-badge-slot"')
        body_start = JS.index('<div class="sb-panel-body">')
        summary = JS.index('<p class="sb-summary muted">')
        self.assertTrue(body_start < slot < summary, "badge slot sits inside .sb-panel-body")
        # bar slot comes after the battery panel and before the notes row
        self.assertLess(card.index('id="sleep-battery-panel"'), card.index('id="training-days-slot"'))
        self.assertLess(card.index('id="training-days-slot"'), card.index('id="recovery-notes"'))
        # battery renders first so the badge slot exists when the badge is painted
        self.assertLess(
            JS.index("renderSleepBatteryMini(\n      (rec && rec.sleep_battery)"),
            JS.index('$("recovery-badge").innerHTML = recoveryBadgeInner(rec);'),
        )
        # desktop: badge is the right-hand column; phone (<=720px): battery left, badge right
        self.assertIn('grid-template-areas: "shell side . badge";', CSS)
        phone = CSS[CSS.index("@media (max-width: 720px) {\n  .sb-panel-body") :]
        phone = phone[: phone.index("\n}\n")]
        self.assertIn('"shell badge"', phone)
        self.assertIn('"side side"', phone)
        # the sleep battery itself is unchanged (full width, 44px fill)
        self.assertIn("height: 44px;", CSS[CSS.index(".sb-fill-wrap {") :][:200])

    def test_bar_markup_has_one_row_top_border_and_no_ready_row_divider(self):
        rule = CSS[CSS.index(".training-days {") :]
        rule = rule[: rule.index("}")]
        self.assertIn("border-top: 1px solid var(--border);", rule)
        # reasons / Google Health note stay, but hidden when empty (no gap above the bar)
        self.assertIn("recovery-notes[hidden]", CSS)
        self.assertIn("syncRecoveryNotes();", JS)
        self.assertIn("window.FitDashTrainingDays.render(data)", JS)

    def test_asset_pins_sw_and_script_order(self):
        self.assertIn('<script src="/training-days.js?v=td-lean-palette-1" defer></script>', HTML)
        self.assertLess(HTML.index("/training-days.js?v="), HTML.index("/app.js?v="))
        self.assertIn('"/training-days.js?v=td-lean-palette-1"', SW)
        self.assertIn('const CACHE = "fitdash-shell-v196"', SW)
        self.assertIn("/styles.css?v=ux-overhaul-1", HTML)
        self.assertIn('"/styles.css?v=ux-overhaul-1"', SW)
        self.assertIn("/training-days.js?v=td-lean-palette-1", HTML)
        self.assertIn('"/training-days.js?v=td-lean-palette-1"', SW)
        self.assertIn("/app.js?v=recipe-import-ui-1", HTML)
        self.assertIn('"/app.js?v=recipe-import-ui-1"', SW)

    def test_agent_logs_with_from_today_minus_7_returns_the_window(self):
        """The bar's source list is data.sessions; /api/agent/logs filters the same rows."""
        today = FIXTURE["today"]
        start = (date.fromisoformat(today) - timedelta(days=7)).isoformat()
        self.assertEqual(start, "2026-11-30")
        rng, err = agent_read.parse_range(f"from={start}&to={today}", today)
        self.assertIsNone(err)
        self.assertEqual(rng, (start, today))
        body, _ = agent_read.build_logs({"sessions": FIXTURE["sessions"]}, [], rng, None)
        end = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        days = sorted({s["date"] for s in body["sessions"] if start <= s["date"] <= end})
        self.assertEqual(days, FIXTURE["expected_days"])
        self.assertEqual(len(days), FIXTURE["expected_count"])
        # the default range (no from) is only 7 days ending today: it would miss 11/30
        rng_default, _ = agent_read.parse_range("", today)
        self.assertEqual(rng_default[0], "2026-12-01")

    def test_no_writes_in_module(self):
        js = (ROOT / "static" / "training-days.js").read_text(encoding="utf-8")
        self.assertNotRegex(js, r"fetch\(|XMLHttpRequest|localStorage|sessionStorage")


if __name__ == "__main__":
    unittest.main()
