"""Today macro tiles: daily progress bars in Trends colors, new tile order.

No food-log, target, or phase writes.
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
SW = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")


def rule_body(source: str, selector: str) -> str:
    token = selector + " {"
    start = source.find(token)
    if start < 0:
        raise AssertionError(f"missing selector {selector}")
    end = source.find("}", start)
    return source[start:end]


class TodayMacroBarTests(unittest.TestCase):
    def test_dom_order_is_calories_carbs_protein_fat(self):
        tiles = HTML[HTML.find('id="nutrition-stats"') : HTML.find('id="nutrition-micros"')]
        calories = tiles.find("macro-stat macro-cals")
        carbs = tiles.find("macro-stat macro-carbs")
        protein = tiles.find("macro-stat macro-protein")
        fat = tiles.find("macro-stat macro-fat")
        self.assertGreater(calories, -1)
        self.assertLess(calories, carbs)
        self.assertLess(carbs, protein)
        self.assertLess(protein, fat)
        self.assertIn('id="stat-calories"', tiles)
        self.assertIn('id="stat-carbs"', tiles)
        self.assertIn('id="stat-protein"', tiles)
        self.assertIn('id="stat-fat"', tiles)
        self.assertNotIn("macro-split", tiles)
        self.assertNotIn("waking day", tiles)

    def test_kicker_replaces_per_tile_subtitle(self):
        kicker = HTML.find('id="nutrition-stats-kicker"')
        grid = HTML.find('id="nutrition-stats"')
        self.assertGreater(kicker, -1)
        self.assertLess(kicker, grid)
        self.assertIn("Logged today · calendar day", HTML[kicker:grid])
        self.assertEqual(HTML.count("Logged today · calendar day"), 1)

    def test_phone_grid_stays_two_col_and_desktop_four(self):
        phone = CSS[CSS.find("@media (max-width: 720px)") :]
        self.assertIn("grid-template-columns: 1fr 1fr !important", phone)
        desktop = CSS[CSS.find("@media (min-width: 800px)") : CSS.find("@media (max-width: 720px)")]
        self.assertIn("grid-template-columns: repeat(3, 1fr)", desktop)
        self.assertIn('id="stat-fiber"', HTML)
        self.assertIn('id="stat-sugar"', HTML)
        self.assertIn("Fiber · floor 35 g", HTML)
        self.assertIn("Sugar · limit 50 g", HTML)

    def test_bar_fills_use_trends_colors(self):
        self.assertIn("#5ce1a8", rule_body(CSS, "#nutrition-stats .macro-stat.macro-cals .macro-progress-fill"))
        self.assertIn("#3d9cf0", rule_body(CSS, "#nutrition-stats .macro-stat.macro-carbs .macro-progress-fill"))
        self.assertIn("#f0b429", rule_body(CSS, "#nutrition-stats .macro-stat.macro-protein .macro-progress-fill"))
        fat = rule_body(CSS, "#nutrition-stats .macro-stat.macro-fat .macro-progress-fill")
        self.assertIn("#f07178", fat)
        self.assertNotIn("#c084fc", fat)
        self.assertIn(
            "repeating-linear-gradient",
            CSS[CSS.find("#nutrition-stats .macro-progress-fill.is-over::after") :],
        )
        self.assertIn("rgba(240, 113, 120, 0.7)", rule_body(CSS, "#nutrition-stats .macro-progress-track.is-over"))
        self.assertIn("border-radius: 999px", rule_body(CSS, "#nutrition-stats .over-pill"))
        self.assertIn('class="over-pill">Over<', JS)
        self.assertIn("#f0a0a0", rule_body(CSS, "#nutrition-stats .macro-split-delta.over"))

    def test_kitchen_pace_and_micros_are_unchanged(self):
        kitchen = rule_body(CSS, ".macro-progress-fill.macro-cals")
        self.assertIn("linear-gradient(90deg, #5ce1a8, #3d9cf0)", kitchen)
        self.assertIn("#c084fc", rule_body(CSS, ".macro-progress-fill.macro-fat"))
        self.assertIn("var(--danger)", rule_body(CSS, ".macro-progress-fill.over"))
        self.assertIn(".macro-pace-track {", CSS)
        self.assertIn("#7dce91", rule_body(CSS, "#nutrition-micros .micro-stat.micro-fiber"))
        self.assertIn("#f0b27a", rule_body(CSS, "#nutrition-micros .micro-stat.micro-sugar"))
        self.assertIn("#c5d0de", rule_body(CSS, "#nutrition-micros .micro-stat.micro-sodium"))
        micros = HTML[HTML.find('id="nutrition-micros"') : HTML.find('id="today-exec-row"')]
        self.assertIn('id="nutrition-micros"', micros)
        self.assertNotIn("macro-progress", micros)
        self.assertIn("function renderNutritionMicros", JS)
        render = JS.split("function renderNutritionMicros", 1)[1].split("function fmtNumShort", 1)[0]
        self.assertIn("Fiber · Sodium · Sugar", render)
        self.assertIn("microChipHtml", render)
        self.assertNotIn("macro-progress-fill", render)

    def test_shell_cache_and_pins(self):
        self.assertIn('const CACHE = "fitdash-shell-v200"', SW)
        self.assertIn("/styles.css?v=fiber-sugar-1", HTML)
        self.assertIn("/styles.css?v=fiber-sugar-1", SW)
        self.assertIn("/app.js?v=fiber-sugar-1", HTML)
        self.assertIn("/app.js?v=fiber-sugar-1", SW)
        self.assertIn("/body-fat-series.js?v=bf-band-75-125-1", HTML)
        self.assertIn("/body-fat-series.js?v=bf-band-75-125-1", SW)
        self.assertIn("/phase-check.js?v=phase-check-1", HTML)
        self.assertIn("/phase-check.js?v=phase-check-1", SW)
        self.assertNotIn("guardrail-eq-1", HTML)
        self.assertNotIn("guardrail-eq-1", SW)
        self.assertNotIn("/app.js?v=bf-band-75-125-1", HTML)
        self.assertNotIn("fitdash-shell-v183", SW)

    def test_js_bar_states(self):
        script = ROOT / "tests" / "today_macro_bars.js"
        proc = subprocess.run(
            ["node", str(script)],
            cwd=str(ROOT),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok today-macro-bars", proc.stdout)


if __name__ == "__main__":
    unittest.main()
