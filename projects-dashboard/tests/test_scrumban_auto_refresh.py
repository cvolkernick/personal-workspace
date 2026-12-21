#!/usr/bin/env python3
"""Tests for silent live auto-updates on the 2D Scrumban board (scrumban.js)."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "scrumban.js").read_text(encoding="utf-8")
HARNESS = Path(__file__).resolve().parent / "scrumban_auto_refresh_harness.js"


class TestScrumbanAutoRefreshSource(unittest.TestCase):
    def test_60s_interval_constant(self) -> None:
        self.assertIn("const AUTO_REFRESH_INTERVAL_MS = 60000;", JS)
        self.assertIn("setTimeout(onAutoTick, AUTO_REFRESH_INTERVAL_MS)", JS)

    def test_visibility_and_fixture_guards(self) -> None:
        self.assertIn('document.visibilityState === "visible"', JS)
        self.assertIn("return isVisible() && !isFixtureMode();", JS)
        self.assertIn('p.get("fixture") === "1"', JS)

    def test_debounced_visibilitychange_handler(self) -> None:
        self.assertIn("const VISIBILITY_DEBOUNCE_MS = 15000;", JS)
        self.assertIn('document.addEventListener("visibilitychange", onVisibilityChange)', JS)
        self.assertIn("sinceLast >= VISIBILITY_DEBOUNCE_MS", JS)

    def test_in_flight_guard(self) -> None:
        self.assertIn("if (auto.inFlight) {", JS)
        self.assertIn("if (auto.inFlight || state.loading) return Promise.resolve(false);", JS)

    def test_silent_refresh_uses_get_and_preserves_state(self) -> None:
        self.assertIn("fetchScrumban(false, { silent: true })", JS)
        self.assertIn("captureUiState()", JS)
        self.assertIn("restoreUiState(snap)", JS)
        self.assertIn('".sb-matrix-scroll"', JS)
        self.assertIn("window.scrollTo(snap.winX, snap.winY)", JS)
        # Silent path must not flip the loading flag (no loading flash / disabled button).
        self.assertIn("if (!silent) {\n      state.loading = true;", JS)

    def test_silent_failure_keeps_board(self) -> None:
        self.assertIn("if (silent && state.data) {", JS)
        self.assertIn("auto.silentError = msg;", JS)

    def test_freshness_timestamp(self) -> None:
        self.assertIn('id="sb-freshness"', JS)
        self.assertIn('" · Updated " + formatClock(auto.lastSuccessAt)', JS)

    def test_manual_refresh_still_posts(self) -> None:
        self.assertIn('id="sb-btn-refresh"', JS)
        self.assertIn("refreshBtn.onclick = () => fetchScrumban(true);", JS)
        self.assertIn('fetch("/api/scrumban/refresh", { method: "POST" })', JS)
        self.assertIn("if (refresh && !silent && !isFixtureMode()) {", JS)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestScrumbanAutoRefreshBehaviour(unittest.TestCase):
    def test_harness_all_scenarios_pass(self) -> None:
        proc = subprocess.run(
            ["node", str(HARNESS)],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("FAILED 0", proc.stdout)
        self.assertNotIn("TOTAL 0 ", proc.stdout)


if __name__ == "__main__":
    unittest.main()
