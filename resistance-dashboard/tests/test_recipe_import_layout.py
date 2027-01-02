"""390 px recipe-import layout: a 105-char unbroken string must not widen the page."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LONG = "A" * 105


class RecipeImportLayout(unittest.TestCase):
    def test_unbroken_105_char_string_fits_390(self):
        chrome = Path("/usr/local/bin/google-chrome")
        if not chrome.exists():
            chrome = Path("/usr/bin/google-chrome")
        if not chrome.exists():
            self.skipTest("google-chrome is not installed")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright is not installed")

        import json
        import subprocess

        preview = subprocess.check_output(
            [
                "node",
                "-e",
                "const ui=require('./static/recipe-import.js');"
                "const long='A'.repeat(105);"
                "process.stdout.write(ui.previewHtml({"
                "name: long, source_url: 'https://example.com/'+long, yield_servings: 2,"
                "instructions: [long],"
                "ingredients: [{name: 'pure vanilla extract', grams_batch: 5, source: 'usda'},"
                "{name: long, grams_batch: 20, source: 'usda'}],"
                "as_written_macros_per_serving: {calories: 312, protein_g: 35, carbs_g: 34, fat_g: 4, fiber_g: 2, sugar_g: 36},"
                "macros_per_serving: {calories: 468, protein_g: 52.5, carbs_g: 51, fat_g: 6, fiber_g: 3, sugar_g: 54},"
                "macros_batch: {calories: 936, protein_g: 105, carbs_g: 102, fat_g: 12, fiber_g: 6, sugar_g: 108},"
                "fit: {scale_factor: 1.5, slot: 'breakfast'},"
                "missing_lines: [{name: long, reason: 'missing_macros'}]"
                "}));",
            ],
            cwd=str(ROOT),
            text=True,
        )
        css = (ROOT / "static" / "recipe-import.css").read_text(encoding="utf-8")
        html = (
            "<!doctype html><html><head><meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<style>html,body{margin:0} *,*::before,*::after{box-sizing:border-box}"
            + css
            + "</style></head><body><section id='recipes-section'><article id='recipes-card'>"
            "<form class='ri-panel ri-preview' id='recipe-import-preview'>"
            + preview
            + "</form></article></section></body></html>"
        )
        page_path = Path("/tmp/recipe-import-390.html")
        page_path.write_text(html, encoding="utf-8")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                executable_path=str(chrome),
                args=["--no-sandbox"],
            )
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(page_path.as_uri())
            width = page.evaluate("() => document.documentElement.scrollWidth")
            vanilla = page.locator(".ri-ing-name").first.input_value()
            browser.close()
        self.assertEqual(vanilla, "pure vanilla extract")
        self.assertLessEqual(width, 390, json.dumps({"scrollWidth": width}))


if __name__ == "__main__":
    unittest.main()
