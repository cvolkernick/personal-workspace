"""FCC Bitcoin tab: network hashrate, difficulty, and hashprice charts."""

from __future__ import annotations

import importlib.util
import json
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FCC = ROOT / "financial-command"
INDEX = FCC / "index.html"
FIXTURE = ROOT / "treasury" / "tests" / "fixtures" / "btc_network_mempool.json"

from treasury.btc_network_sync import normalize_network  # noqa: E402


def _load_fcc_server():
    spec = importlib.util.spec_from_file_location("fcc_server_btc_network", FCC / "server.py")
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


def _normalized_fixture() -> dict:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return normalize_network(raw["hashrate"], raw["adjustment"], as_of="2026-09-05T20:00:00+00:00")


class TestBtcNetworkPage(unittest.TestCase):
    def test_bitcoin_tab_has_both_charts(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn('id="btc-network-card"', html)
        self.assertIn('data-m-panel="mining"', html)
        self.assertIn(">Bitcoin</span>", html)
        self.assertIn('id="btc-hr-chart"', html)
        self.assertIn('id="btc-diff-chart"', html)
        self.assertIn('id="btc-hp-chart"', html)
        self.assertIn('id="btc-miner-signal"', html)
        self.assertIn("function formatHashprice", html)
        self.assertIn("function renderMinerSignal", html)
        self.assertIn("/api/btc-network", html)
        self.assertIn("function renderBtcNetwork", html)
        self.assertIn("function btcLineChartSvg", html)
        self.assertIn("bitcoin: \"btc-network-card\"", html)
        self.assertIn('data-range="90"', html)
        self.assertIn('data-range="365"', html)
        self.assertIn('data-range="1095"', html)
        self.assertIn('data-range="1825"', html)
        self.assertIn(">5y</button>", html)
        # ASIC fleet stays on the same tab
        self.assertIn('id="braiins-card"', html)

    def test_miner_signal_ui_has_no_machine_or_payback_text(self) -> None:
        """The Bitcoin tab badge is a timing gauge only: no S21, payback, or breakeven."""
        html = INDEX.read_text(encoding="utf-8")
        # Limit the check to the miner-signal CSS/JS and the signal container,
        # not the whole FCC page (other tabs can mention machines).
        start = html.find("function renderMinerSignal")
        self.assertGreater(start, 0)
        end = html.find("function initBtcNetRange", start)
        fn = html[start:end]
        low = fn.lower()
        for needle in (
            "s21",
            "antminer",
            "breakeven",
            "payback",
            "no price pays back",
            "200 th",
            "your s21",
        ):
            self.assertNotIn(needle, low, needle)
        self.assertIn("efficiency_info", fn)
        self.assertIn("btc-signal-info", fn)
        self.assertNotIn("Breakeven:", fn)


class TestBtcNetworkApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()
        cls.port = _free_port()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), cls.mod.FCCHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def _get(self, path: str) -> tuple[int, bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_health_lists_feature(self) -> None:
        code, body = self._get("/api/health")
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertIn("btc_network", data.get("features") or [])
        self.assertIn("braiins", data.get("features") or [])

    def test_btc_network_api_serves_normalized_series(self) -> None:
        payload = _normalized_fixture()
        with mock.patch.object(self.mod, "_btc_network_live", return_value=payload):
            code, body = self._get("/api/btc-network")
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data.get("ok"))
        self.assertGreaterEqual(len(data.get("hashrate") or []), 4)
        self.assertGreaterEqual(len(data.get("difficulty") or []), 3)
        self.assertIn("current_hashrate", data)
        self.assertIn("current_difficulty", data)
        self.assertEqual(data.get("source"), "mempool.space")

    def test_btc_network_api_includes_hashprice_fields(self) -> None:
        payload = _normalized_fixture()
        payload["current_hp7"] = 18.144
        payload["hashprice_label"] = "$18.14"
        payload["hashprice"] = [{"t": 1693958400, "v": 18.144}]
        payload["miner_signal"] = {
            "hp7": 18.144,
            "hp7_label": "$18.14",
            "history": "not enough history",
            "breakeven": {"label": "$23.18/TH", "label_ref": "$4,636.44 for 200 TH"},
        }
        with mock.patch.object(self.mod, "_btc_network_live", return_value=payload):
            code, body = self._get("/api/btc-network")
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data.get("hashprice_label"), "$18.14")
        self.assertEqual(data["miner_signal"]["breakeven"]["label"], "$23.18/TH")
