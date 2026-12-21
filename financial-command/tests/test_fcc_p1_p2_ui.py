"""UI & API contract tests for FCC P1/P2 (#1481)."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FCC = ROOT / "financial-command"
INDEX_HTML = (FCC / "index.html").read_text(encoding="utf-8")
RUNWAY_HTML = (FCC / "runway.html").read_text(encoding="utf-8")


def _load_server():
    spec = importlib.util.spec_from_file_location("fcc_server_p1p2_test", FCC / "server.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestFccP1P2UiStructure(unittest.TestCase):
    def test_no_tab_orphaned_and_glance_a2_preserved(self):
        for tab in ("glance", "cash", "mining", "coach", "auto-fleet", "more"):
            self.assertIn(f'data-m-tab="{tab}"', INDEX_HTML)
        self.assertIn("Glance A2 Dark Glass", INDEX_HTML)
        self.assertIn('id="feeds-line"', INDEX_HTML)
        self.assertIn('id="panel-feed-health"', INDEX_HTML)
        self.assertIn('id="blocked-writes-log"', INDEX_HTML)
        self.assertIn('id="cash-tab-subtitle"', INDEX_HTML)
        self.assertIn("pending_debits", INDEX_HTML)

    def test_runway_cockpit_inside_existing_runway(self):
        self.assertIn('id="runway-cockpit-card"', RUNWAY_HTML)
        self.assertIn('id="cockpit-window-toggle"', RUNWAY_HTML)
        self.assertIn('id="cockpit-bills-table"', RUNWAY_HTML)
        self.assertIn('id="cockpit-exclusions"', RUNWAY_HTML)
        # Existing Runway panels preserved
        self.assertIn('id="period-toggle"', RUNWAY_HTML)
        self.assertIn('id="assumptions-card"', RUNWAY_HTML)
        self.assertIn('id="runway"', RUNWAY_HTML)


class TestFccFeedHealthApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_server()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.port = sock.getsockname()[1]
        sock.close()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.port), cls.mod.FCCHandler)
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_feed_health_and_health_features(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/feed-health") as resp:
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertIn("blocked_writes", body)
        self.assertIn("ring_fenced_liquidity", body)
        self.assertEqual(len(body["ring_fenced_liquidity"]["x_money"]["pockets"]), 4)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/health") as resp:
            health = json.loads(resp.read().decode("utf-8"))
        for feat in ("feed_health", "never_clobber", "runway_cockpit"):
            self.assertIn(feat, health["features"])


class TestRunwayRefreshAndStaleBadges(unittest.TestCase):
    """Chris live UX feedback: Refresh feedback + self-explanatory stale badges."""

    def test_runway_refresh_button_feedback(self):
        self.assertIn('id="refresh-status"', RUNWAY_HTML)
        self.assertIn('aria-live="polite"', RUNWAY_HTML)
        self.assertIn("Refreshing…", RUNWAY_HTML)
        self.assertIn("btn.disabled = true", RUNWAY_HTML)
        self.assertIn('class="spin"', RUNWAY_HTML)
        self.assertIn("Checked at ", RUNWAY_HTML)
        self.assertIn('timeZone: "America/New_York"', RUNWAY_HTML)
        self.assertIn("reloaded cached snapshot", RUNWAY_HTML)
        self.assertIn("{ manual: true }", RUNWAY_HTML)
        # Refresh stays a read of /api/runway (no feed re-pull) and says so.
        self.assertIn('"/api/runway?days="', RUNWAY_HTML)

    def test_runway_stale_badges_explain_age_reason_action(self):
        self.assertIn('id="cockpit-stale-details"', RUNWAY_HTML)
        self.assertIn("c.stale_details", RUNWAY_HTML)
        self.assertIn("d.last_synced_label", RUNWAY_HTML)
        self.assertIn("d.reason", RUNWAY_HTML)
        self.assertIn("d.action", RUNWAY_HTML)

    def test_index_glance_and_feed_health_explain_stale(self):
        self.assertIn('"glance-stale-details"', INDEX_HTML)
        self.assertIn("loadLiveFeedHealth", INDEX_HTML)
        self.assertIn('"/api/feed-health?ts="', INDEX_HTML)
        self.assertIn("r.detail.reason", INDEX_HTML)
        self.assertIn("r.detail.action", INDEX_HTML)


class TestFeedHealthApiSharedTruth(TestFccFeedHealthApi):
    def test_feed_health_exposes_structured_details(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/feed-health") as resp:
            self.assertEqual(resp.status, 200)
            body = json.loads(resp.read().decode("utf-8"))
        self.assertIn("source_details", body)
        self.assertIn("stale_details", body)
        self.assertIn("x_money_freshness", body)
        if body["feed_health"]:
            self.assertTrue(body["recomputed_at_read"])
            for row in body["feed_health"]:
                self.assertIn("detail", row)
            xm = body["x_money_freshness"]
            row = [r for r in body["feed_health"] if r["id"] == "x_money"][0]
            self.assertEqual(bool(row["stale"]), bool(xm["stale"]))
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/runway") as resp:
                runway = json.loads(resp.read().decode("utf-8"))
            cockpit = runway.get("cockpit")
            if isinstance(cockpit, dict) and "stale_sources" in cockpit:
                self.assertEqual("x_money" in cockpit["stale_sources"], bool(xm["stale"]))
                self.assertIn("stale_details", cockpit)


if __name__ == "__main__":
    unittest.main()

