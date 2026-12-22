"""Tests for the dynamic 3-level Agentic Fund allocation waterfall in FCC."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FCC_DIR = ROOT / "financial-command"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(FCC_DIR) not in sys.path:
    sys.path.insert(0, str(FCC_DIR))

from treasury.fund_waterfall import build_fund_waterfall  # noqa: E402
import server as fcc_server  # noqa: E402


class TestFundWaterfallModel(unittest.TestCase):
    def test_live_policy_matches_locked_sleeves(self) -> None:
        wf = build_fund_waterfall()
        self.assertTrue(wf["ok"])
        self.assertEqual(wf["mode"], "dynamic_waterfall")
        self.assertEqual(wf["guardrails"]["blocked_symbols"], [])

        macro = {m["key"]: m for m in wf["level1_macro"]}
        self.assertEqual(set(macro.keys()), {"stocks_growth", "sound_money"})
        self.assertEqual(macro["stocks_growth"]["whole_fund_pct"], 60.0)
        self.assertEqual(macro["sound_money"]["whole_fund_pct"], 40.0)

        stocks_subs = {s["key"]: s for s in macro["stocks_growth"]["sub_sleeves"]}
        self.assertEqual(
            list(stocks_subs.keys()),
            ["core_frontier", "ai_infra", "cybersecurity", "energy"],
        )
        self.assertEqual(stocks_subs["core_frontier"]["whole_fund_pct"], 30.0)
        self.assertEqual(stocks_subs["core_frontier"]["active_tickers"], ["TSLA", "SPCX"])
        self.assertTrue(stocks_subs["core_frontier"]["floor_first"])
        self.assertEqual(stocks_subs["core_frontier"]["floor_whole_fund_pct"], 30.0)
        self.assertEqual(stocks_subs["core_frontier"]["display_name"], "Core Frontier")

        self.assertEqual(stocks_subs["ai_infra"]["whole_fund_pct"], 10.0)
        self.assertEqual(
            stocks_subs["ai_infra"]["active_tickers"],
            ["NVDA", "GOOGL", "AMZN", "AAPL", "ASML", "META"],
        )
        self.assertNotIn("SPCX", stocks_subs["ai_infra"]["active_tickers"])
        self.assertFalse(stocks_subs["ai_infra"]["floor_first"])
        all_active = [t for s in stocks_subs.values() for t in s["active_tickers"]]
        self.assertEqual(all_active.count("SPCX"), 1)  # no duplicate SPCX across sleeves
        self.assertEqual(all_active.count("TSLA"), 1)
        self.assertNotIn("RKLB", stocks_subs["ai_infra"]["active_tickers"])

        self.assertEqual(stocks_subs["cybersecurity"]["whole_fund_pct"], 10.0)
        self.assertEqual(stocks_subs["cybersecurity"]["active_tickers"], ["PLTR", "CRWD", "S"])

        self.assertEqual(stocks_subs["energy"]["whole_fund_pct"], 10.0)
        self.assertEqual(
            stocks_subs["energy"]["active_tickers"],
            ["CCJ", "GEV", "VRT", "OKLO", "MARA", "BWXT", "VST", "CEG", "BE", "GRID"],
        )
        self.assertIn("BE", stocks_subs["energy"]["active_tickers"])

        sound_subs = {s["key"]: s for s in macro["sound_money"]["sub_sleeves"]}
        self.assertEqual(list(sound_subs.keys()), ["btc_digital_credit", "gldm"])
        self.assertEqual(sound_subs["btc_digital_credit"]["whole_fund_pct"], 35.0)
        self.assertEqual(
            sound_subs["btc_digital_credit"]["active_tickers"],
            ["STRC", "SATA", "STRK", "SATS", "MSTR", "ASST", "BITA"],
        )
        self.assertIn("IBIT", sound_subs["btc_digital_credit"]["no_new_money_symbols"])
        self.assertIn("IBIT", sound_subs["btc_digital_credit"]["count_toward_sleeve"])

        self.assertEqual(sound_subs["gldm"]["whole_fund_pct"], 5.0)
        self.assertEqual(sound_subs["gldm"]["active_tickers"], ["GLDM"])

        # Level 3 execution rules
        ex = wf["level3"]["execution"]
        self.assertTrue(ex["auto_buy"])
        self.assertFalse(ex["per_buy_user_confirm"])
        self.assertTrue(ex["allow_first_time_watchlist_auto_buy"])
        self.assertTrue(ex["buy_only"])
        self.assertTrue(ex["no_sells"])

    def test_dynamic_updates_from_policy_and_watchlist(self) -> None:
        base_policy = json.loads((ROOT / "investment" / "fund_manager.json").read_text(encoding="utf-8"))
        base_wl = json.loads((ROOT / "investment" / "watchlist.json").read_text(encoding="utf-8"))

        mod_policy = copy.deepcopy(base_policy)
        mod_policy["targets"]["deploy"]["macro_sleeves"]["stocks_growth"]["whole_fund_pct"] = 65
        mod_policy["targets"]["deploy"]["macro_sleeves"]["sound_money"]["whole_fund_pct"] = 35
        mod_policy["targets"]["deploy"]["sleeves"]["energy"]["whole_fund_pct"] = 15
        mod_policy["guardrails"]["blocked_symbols"] = ["BE"]
        mod_policy["execution"]["broker_adapter"]["symbol_allowlist"].append("NEWX")

        mod_wl = copy.deepcopy(base_wl)
        mod_wl["entries"].append({"symbol": "NEWX", "status": "ready", "sub_sleeve": "energy"})
        mod_wl["entries"].append({"symbol": "UNAL", "status": "ready", "sub_sleeve": "energy"})
        mod_wl["entries"].append({"symbol": "SKIP", "status": "pass", "sub_sleeve": "energy"})

        with tempfile.TemporaryDirectory() as td:
            p_path = Path(td) / "fund_manager.json"
            w_path = Path(td) / "watchlist.json"
            p_path.write_text(json.dumps(mod_policy), encoding="utf-8")
            w_path.write_text(json.dumps(mod_wl), encoding="utf-8")

            wf = build_fund_waterfall(policy_path=p_path, watchlist_path=w_path)

        macro = {m["key"]: m for m in wf["level1_macro"]}
        self.assertEqual(macro["stocks_growth"]["whole_fund_pct"], 65.0)
        self.assertEqual(macro["sound_money"]["whole_fund_pct"], 35.0)

        energy = next(s for s in macro["stocks_growth"]["sub_sleeves"] if s["key"] == "energy")
        self.assertEqual(energy["whole_fund_pct"], 15.0)
        self.assertIn("NEWX", energy["active_tickers"])
        self.assertNotIn("BE", energy["active_tickers"])
        self.assertNotIn("UNAL", energy["active_tickers"])
        self.assertNotIn("SKIP", energy["active_tickers"])

        excl = {e["symbol"]: e["reason"] for e in energy["excluded_tickers"]}
        self.assertEqual(excl.get("BE"), "blocked")
        self.assertEqual(excl.get("UNAL"), "not_allowlisted")
        self.assertNotIn("SKIP", excl)


    def test_core_frontier_floor_and_no_duplicate_spcx(self) -> None:
        # Chris 2026-12-21: core_frontier (TSLA + SPCX) 30% floor; ai_infra 10 / cyber 10 / energy 10.
        wf = build_fund_waterfall()
        macro = {m["key"]: m for m in wf["level1_macro"]}
        stocks_subs = {s["key"]: s for s in macro["stocks_growth"]["sub_sleeves"]}
        self.assertEqual(
            {k: v["whole_fund_pct"] for k, v in stocks_subs.items()},
            {"core_frontier": 30.0, "ai_infra": 10.0, "cybersecurity": 10.0, "energy": 10.0},
        )
        self.assertAlmostEqual(sum(v["whole_fund_pct"] for v in stocks_subs.values()), 60.0)
        core = stocks_subs["core_frontier"]
        self.assertTrue(core["floor_first"])
        self.assertEqual(core["floor_whole_fund_pct"], 30.0)
        self.assertEqual(core["active_tickers"], ["TSLA", "SPCX"])
        holders = [k for k, v in stocks_subs.items() if "SPCX" in v["active_tickers"]]
        self.assertEqual(holders, ["core_frontier"])
        self.assertNotIn("EVGO", stocks_subs["energy"]["active_tickers"])
        self.assertIn("TSLA", wf["guardrails"]["symbol_allowlist"])
        self.assertIn("SPCX", wf["guardrails"]["symbol_allowlist"])
        self.assertIn("core_frontier_floor_first", wf["fill"])

class TestFundWaterfallServerAndHtml(unittest.TestCase):
    def setUp(self) -> None:
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), fcc_server.FCCHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=3)

    def _get_json(self, path: str) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_api_fund_waterfall_and_health(self) -> None:
        health = self._get_json("/api/health")
        self.assertTrue(health["ok"])
        self.assertIn("fund_waterfall", health["features"])

        payload = self._get_json("/api/fund-waterfall")
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["level1_macro"]), 2)
        self.assertIn("level3", payload)
        self.assertIn("guardrails", payload)

    def test_index_html_has_dynamic_waterfall_container_and_renderer(self) -> None:
        html = (FCC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('sub.floor_first ? " floor" : ""', html)
        self.assertIn("filled first while below floor", html)
        self.assertIn('id="fm-waterfall"', html)
        self.assertIn("function renderFundWaterfall(", html)
        self.assertIn("async function loadFundWaterfall(", html)
        self.assertIn('fetch("/api/fund-waterfall', html)

        # Ensure container lives inside #fund-manager-card
        fm_start = html.index('id="fund-manager-card"')
        fm_end = html.index("</section>", fm_start)
        wf_pos = html.index('id="fm-waterfall"')
        self.assertGreater(wf_pos, fm_start)
        self.assertLess(wf_pos, fm_end)

        # No external Mermaid/chart CDN added
        self.assertNotIn("mermaid", html.lower())


if __name__ == "__main__":
    unittest.main()
