"""FCC Bitcoin tab: rent-vs-own line (signal only) in the page and on /api/btc-network."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FCC = ROOT / "financial-command"
INDEX = FCC / "index.html"

from treasury import rent_vs_own as rvo  # noqa: E402


def _load_fcc_server():
    spec = importlib.util.spec_from_file_location("fcc_server_rent_vs_own", FCC / "server.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _render_fn_source() -> str:
    html = INDEX.read_text(encoding="utf-8")
    start = html.index("function rvoNum(")
    end = html.index("function readManualForm(")
    return html[start:end]


_NODE_HARNESS = """
const escapeHtml = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
%s
const out = {};
for (const [name, br] of Object.entries(JSON.parse(process.argv[2]))) {
  const el = { hidden: true, innerHTML: "" };
  renderRentVsOwn(el, br);
  out[name] = { hidden: el.hidden, html: el.innerHTML };
}
process.stdout.write(JSON.stringify(out));
"""


class TestRentVsOwnMarkup(unittest.TestCase):
    def test_container_sits_in_bitcoin_card_after_the_badge(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        card = html.index('id="btc-network-card"')
        badge = html.index('id="btc-miner-signal"')
        rvo_at = html.index('id="btc-rent-vs-own"')
        self.assertLess(card, badge)
        self.assertLess(badge, rvo_at)
        self.assertLess(rvo_at, html.index('id="btc-net-src"'))
        self.assertIn("function renderRentVsOwn", html)
        self.assertIn("renderRentVsOwn(rvoEl, br)", html)
        self.assertIn("signal only", html)

    def test_rent_vs_own_has_no_buy_actions(self) -> None:
        src = _render_fn_source().lower()
        for needle in ("<button", "<form", "<a ", "onclick", "fetch(", "buy now", "place bid", "braiins.com"):
            self.assertNotIn(needle, src, needle)

    def test_miner_badge_function_is_untouched(self) -> None:
        # The badge stays hardware-independent (test_btc_network.py); the new line is its own function.
        html = INDEX.read_text(encoding="utf-8")
        start = html.index("function renderMinerSignal")
        end = html.index("function initBtcNetRange", start)
        self.assertNotIn("rent", html[start:end].lower())


@unittest.skipUnless(
    shutil.which("node") or os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"),
    "node not installed",
)
class TestRentVsOwnRenderUnderNode(unittest.TestCase):
    def _render(self, cases: dict) -> dict:
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required in CI")
        with tempfile.TemporaryDirectory() as td:
            js = Path(td) / "h.js"
            js.write_text(_NODE_HARNESS % _render_fn_source(), encoding="utf-8")
            res = subprocess.run(
                [node, str(js), json.dumps(cases)],
                capture_output=True,
                text=True,
                timeout=30,
            )
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_renders_rent_verdict_and_numbers(self) -> None:
        payload = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=0.434, btc_usd=50_000)
        out = self._render({"ok": {"rent_vs_own": payload}})["ok"]
        self.assertFalse(out["hidden"])
        h = out["html"]
        self.assertIn("signal only", h)
        self.assertIn("verdict-rent", h)
        self.assertIn(">RENT<", h)
        self.assertIn("Rent $21.70/PH/day vs own $56.08/PH/day", h)
        self.assertIn("$30.58 machine + $25.50 power", h)
        self.assertIn("Bitdeer A3 Pro", h)
        self.assertIn("$10,900", h)
        self.assertIn("8.5\u00a2/kWh", h)
        self.assertIn("2 machines, 390 TH", h)
        self.assertNotIn("NaN", h)
        self.assertNotIn("undefined", h)
        self.assertNotIn("null", h)

    def test_renders_own_verdict(self) -> None:
        payload = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=1.5, btc_usd=50_000)
        h = self._render({"own": {"rent_vs_own": payload}})["own"]["html"]
        self.assertIn("verdict-own", h)
        self.assertIn(">OWN<", h)

    def test_unavailable_never_shows_nan(self) -> None:
        down = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=None, btc_usd=50_000, errors=["braiins stats: HTTP 503"])
        cases = {
            "down": {"rent_vs_own": down},
            "junk": {
                "rent_vs_own": {
                    "verdict": None,
                    "rent_usd_per_ph_day": "NaN",
                    "own_usd_per_ph_day": None,
                    "best_ask_btc_per_eh_day": "abc",
                    "btc_usd": None,
                    "reference_machine": {"name": "X", "price_usd": None, "TH": "x", "W": None},
                    "fleet": {"power_usd_per_ph_day": "Infinity"},
                    "error": "boom",
                }
            },
            "attach_failed": {"rent_vs_own": {"ok": False, "status": "unavailable", "verdict": None, "error": "x"}},
        }
        out = self._render(cases)
        for name, o in out.items():
            self.assertFalse(o["hidden"], name)
            h = o["html"]
            self.assertIn("unavailable", h, name)
            self.assertIn("verdict-unavailable", h, name)
            self.assertIn("signal only", h, name)
            for bad in ("NaN", "undefined", "Infinity", "$null"):
                self.assertNotIn(bad, h.replace("Live rent price unavailable: NaN", ""), (name, bad))
        # Own still shows when only the live rent side is down.
        self.assertIn("own $56.08/PH/day", out["down"]["html"])
        self.assertIn("Rent unavailable", out["down"]["html"])

    def test_hidden_when_payload_has_no_rent_vs_own(self) -> None:
        out = self._render({"none": {}, "null": {"rent_vs_own": None}})
        self.assertTrue(out["none"]["hidden"])
        self.assertTrue(out["null"]["hidden"])
        self.assertEqual(out["none"]["html"], "")


class TestBtcNetworkApiAttachesRentVsOwn(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()

    def test_live_payload_gets_rent_vs_own_and_snapshot_not_mutated(self) -> None:
        snap = {"ok": True, "hashrate": []}
        fake = {"ok": True, "verdict": "RENT", "signal_only": True}
        with mock.patch("treasury.btc_network_sync.btc_network_payload", return_value=snap), mock.patch.object(
            rvo, "rent_vs_own_live", return_value=fake
        ):
            out = self.mod._btc_network_live()
        self.assertEqual(out["rent_vs_own"], fake)
        self.assertNotIn("rent_vs_own", snap)

    def test_rent_vs_own_failure_does_not_break_route(self) -> None:
        with mock.patch("treasury.btc_network_sync.btc_network_payload", return_value={"ok": True}), mock.patch.object(
            rvo, "rent_vs_own_live", side_effect=RuntimeError("braiins exploded")
        ):
            out = self.mod._btc_network_live()
        self.assertTrue(out["ok"])
        self.assertEqual(out["rent_vs_own"]["status"], "unavailable")
        self.assertIsNone(out["rent_vs_own"]["verdict"])
        self.assertTrue(out["rent_vs_own"]["signal_only"])
        json.dumps(out, allow_nan=False)

    def test_http_route_serves_rent_vs_own(self) -> None:
        port = _free_port()
        httpd = ThreadingHTTPServer(("127.0.0.1", port), self.mod.FCCHandler)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            payload = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=0.434, btc_usd=50_000)
            with mock.patch("treasury.btc_network_sync.btc_network_payload", return_value={"ok": True}), mock.patch.object(
                rvo, "rent_vs_own_live", return_value=payload
            ):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/btc-network", timeout=8) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
        finally:
            httpd.shutdown()
            httpd.server_close()
            t.join(timeout=5)
        self.assertEqual(body["rent_vs_own"]["verdict"], "RENT")
        self.assertEqual(body["rent_vs_own"]["label"], "signal only")


if __name__ == "__main__":
    unittest.main()
