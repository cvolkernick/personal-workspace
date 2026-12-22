"""Tests for the 3-level dynamic allocation waterfall (Chris 2026-12-19 12:37 AM ET)."""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury import fund_manager_broker as broker
from treasury import fund_manager_order_gate as gate
from treasury.tests.test_fund_manager_broker import FakeClient

NOW = datetime(2026, 12, 21, 16, 0, tzinfo=timezone.utc)  # Mon 11:00 ET
SHIPPED_POLICY = json.loads((ROOT / "investment" / "fund_manager.json").read_text(encoding="utf-8"))
WATCHLIST_ENTRIES = json.loads((ROOT / "investment" / "watchlist.json").read_text(encoding="utf-8"))["entries"]


def pos(sym: str, qty: float, price: float) -> dict:
    return {
        "symbol": sym,
        "quantity": str(qty),
        "average_buy_price": str(price),
        "last_price": str(price),
    }


def snap(cash: float, positions: list[dict]) -> dict:
    invested = sum(float(p["quantity"]) * float(p["last_price"]) for p in positions)
    return {
        "as_of": NOW.isoformat(),
        "agentic": {
            "account_number": "674601752",
            "cash": f"{cash:.2f}",
            "buying_power": f"{cash:.2f}",
            "total_value": f"{invested + cash:.2f}",
            "positions": positions,
        },
    }


class TestDynamicWaterfall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.policy = self.dir / "fund_manager.json"
        self.policy.write_text(json.dumps(SHIPPED_POLICY), encoding="utf-8")
        self.ledger = self.dir / "ledger.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _plan(self, buys, snapshot, client=None):
        return broker.plan_intents(
            buys,
            snapshot=snapshot,
            policy_path=self.policy,
            ledger_path=self.ledger,
            now=NOW,
            persist=True,
            client=client,
        )

    def test_level1_macro_picks_underweight_sound_money(self):
        # 75% Stocks ($750) vs 25% Sound Money ($250); $50 deposit -> 100% goes to Sound Money
        positions = [
            pos("TSLA", 1, 250), pos("SPCX", 1, 250), pos("NVDA", 1, 100),
            pos("PLTR", 1, 75), pos("CCJ", 1, 75),
            pos("STRC", 1, 250),
        ]
        orders, info = self._plan([], snap(50.0, positions))
        self.assertEqual(info["deploy_mode"], "dynamic_waterfall")
        rep = info["waterfall_report"]
        self.assertGreater(rep["level1_macro"]["sound_money"]["gap_usd"], 0)
        self.assertLess(rep["level1_macro"]["stocks_growth"]["gap_usd"], 0)
        # All orders must be Sound Money sub-sleeves (btc_digital_credit or gldm)
        self.assertTrue(all(o["sleeve"] in ("btc_digital_credit", "gldm") for o in orders))
        self.assertAlmostEqual(sum(o["notional_usd"] for o in orders), 50.0, places=2)
        self.assertNotIn("IBIT", {o["symbol"] for o in orders})

    def test_level1_macro_picks_underweight_stocks_and_level2_picks_ai_infra(self):
        # Sound Money at ~45% (over 40%); Stocks under 60%.
        # Autonomy & Robotics 210 (at 20%), AI Infrastructure 175 (under 20%),
        # Cybersecurity 100, Energy 100 -> AI Infrastructure is most underweight.
        positions = [
            pos("STRC", 1, 400), pos("GLDM", 1, 50),
            pos("TSLA", 1, 210), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        # Propose point-in-time dynamic split inside AI Infrastructure: 60% AMZN + 40% NVDA
        proposed = [
            {"symbol": "AMZN", "side": "buy", "notional_usd": 30, "purpose": "deploy"},
            {"symbol": "NVDA", "side": "buy", "notional_usd": 20, "purpose": "deploy"},
        ]
        orders, info = self._plan(proposed, snap(50.0, positions))
        legs = {o["symbol"]: o["notional_usd"] for o in orders}
        self.assertEqual(legs, {"AMZN": 30.0, "NVDA": 20.0})
        self.assertEqual(info["status"], broker.P_PLANNED)
        self.assertEqual(info["pending_approvals"], [])
        self.assertTrue(info["auto_buy_first_time_watchlist"])
        sel = info["waterfall_report"]["level3_selection"]["ai_infra"]
        self.assertEqual(sel["source"], "proposed_dynamic_weights")
        self.assertIn("AMZN", sel["pool"])
        self.assertIn("NVDA", sel["pool"])
        self.assertIn("GOOGL", sel["pool"])

    def test_level2_sub_sleeve_targets_match_ruling(self):
        cfg, err = broker.load_adapter_config(self.policy)
        self.assertEqual(err, "")
        dep = cfg["deploy"]
        self.assertEqual(dep["mode"], "dynamic_waterfall")
        self.assertEqual(float(dep["macro_sleeves"]["stocks_growth"]["pct"]), 60.0)
        self.assertEqual(float(dep["macro_sleeves"]["sound_money"]["pct"]), 40.0)
        expected = {
            "core_frontier": 30.0,
            "ai_infra": 10.0,
            "cybersecurity": 10.0,
            "energy": 10.0,
            "btc_digital_credit": 35.0,
            "gldm": 5.0,
        }
        actual = {k: float(v["pct"]) for k, v in dep["sleeves"].items()}
        self.assertEqual(actual, expected)
        self.assertAlmostEqual(sum(actual.values()), 100.0)

    def test_level3_deterministic_fallback_splits_across_dynamic_pool(self):
        # AI Infrastructure holds only SPCX ($175 vs 20%) and no proposals supplied ->
        # deterministic underweight pool splits across the AI Infrastructure pool
        positions = [
            pos("STRC", 1, 400), pos("GLDM", 1, 50),
            pos("TSLA", 1, 210), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        orders, info = self._plan([], snap(50.0, positions))
        legs = {o["symbol"]: o["notional_usd"] for o in orders}
        self.assertEqual(set(legs), {"NVDA", "GOOGL", "AMZN", "AAPL", "ASML", "META"})
        self.assertAlmostEqual(sum(legs.values()), 50.0, places=2)
        sel = info["waterfall_report"]["level3_selection"]["ai_infra"]
        self.assertEqual(sel["source"], "deterministic_underweight_pool")

    def test_level3_skips_pre_ipo_or_unquoted_tickers_safely(self):
        # Simulate a pre-IPO / unquoted ticker (e.g. ANT) tagged to ai_infra in watchlist
        cfg, err = broker.load_adapter_config(self.policy)
        self.assertEqual(err, "")
        cfg_copy = copy.deepcopy(cfg)
        cfg_copy["allowlist"] = list(cfg_copy["allowlist"]) + ["ANT"]
        wl = list(WATCHLIST_ENTRIES) + [
            {"symbol": "ANT", "sub_sleeve": "ai_infra", "status": "ready", "theme": "ai_stack"}
        ]
        held = {
            "STRC": Decimal("400"), "GLDM": Decimal("50"),
            "TSLA": Decimal("210"), "SPCX": Decimal("110"),  # core_frontier $320 >= 30% floor
            "PLTR": Decimal("100"), "CCJ": Decimal("100"),
        }
        legs, report = broker.allocate_dynamic_waterfall(
            Decimal("50"),
            held,
            Decimal("1000"),
            cfg_copy,
            guarded={"ZZBLOCK": "blocked"},
            proposed={"ANT": Decimal("25"), "AMZN": Decimal("25")},
            watchlist_entries=wl,
            quotes={"ANT": None, "AMZN": Decimal("220")},
            tradable={"ANT": False, "AMZN": True},
        )
        # ANT safely skipped; AMZN receives the full $50 AI Infrastructure allocation
        self.assertNotIn("ANT", legs)
        self.assertEqual(legs, {"AMZN": Decimal("50.00")})
        skipped_syms = [s["symbol"] for s in report["skipped"] if s.get("symbol") == "ANT"]
        self.assertEqual(skipped_syms, ["ANT"])
        self.assertTrue(
            any(s.get("reason") == "not_tradable_or_unquoted" for s in report["skipped"] if s.get("symbol") == "ANT")
        )

    def test_first_time_watchlist_ticker_auto_buys_end_to_end_without_approval_card(self):
        # META is a first-time watchlist ticker in the AI Infrastructure dynamic pool (not currently held)
        # core_frontier TSLA+SPCX = $320 >= 30% floor, so stock money goes to ai_infra.
        positions = [
            pos("STRC", 1, 400), pos("GLDM", 1, 50),
            pos("TSLA", 1, 225), pos("NVDA", 1, 55),
            pos("PLTR", 1, 105), pos("CCJ", 1, 105),
            pos("SPCX", 1, 105),  # ai_infra holds NVDA $55 -> biggest remaining Stocks gap
        ]
        proposed = [
            {"symbol": "META", "side": "buy", "notional_usd": 30, "purpose": "deploy"},
            {"symbol": "AMZN", "side": "buy", "notional_usd": 20, "purpose": "deploy"},
        ]
        client = FakeClient(bp=50.0)
        orders, info = self._plan(proposed, snap(50.0, positions), client=client)
        self.assertEqual({o["symbol"]: o["notional_usd"] for o in orders}, {"META": 30.0, "AMZN": 20.0})
        self.assertEqual(info["pending_approvals"], [])

        # Gate + submit first-time watchlist ticker META automatically (no approval card)
        gpol = gate.GatePolicy(True, "", ("buy",), ("ZZBLOCK",), live=True, min_trade_usd=1.0)
        res = gate.gate_orders(orders, deployable_cash=50.0, policy=gpol, now=NOW)
        self.assertEqual(len(res.blocked), 0)
        self.assertEqual(len(res.allowed), 2)
        for gated in res.allowed:
            out = broker.submit(gated, client=client, policy_path=self.policy, ledger_path=self.ledger, now=NOW)
            self.assertEqual(out["status"], "placed", out)
        placed_syms = [p["symbol"] for _, p in client.placed]
        self.assertEqual(sorted(placed_syms), ["AMZN", "META"])
        self.assertTrue(all(p["side"] == "buy" for _, p in client.placed))

    def test_locked_2026_12_20_meta_and_be_active_rklb_removed(self):
        # Chris 2026-12-20 locked sleeves: META added to ai_infra, BE unblocked in energy, RKLB removed.
        cfg, err = broker.load_adapter_config(self.policy)
        self.assertEqual(err, "")
        self.assertIn("META", cfg["allowlist"])
        self.assertIn("BE", cfg["allowlist"])
        self.assertNotIn("RKLB", cfg["allowlist"])
        self.assertNotIn("BE", cfg["blocked"])
        self.assertEqual(cfg["deploy"]["sleeve_of"].get("META"), "ai_infra")
        self.assertEqual(cfg["deploy"]["sleeve_of"].get("BE"), "energy")
        self.assertNotIn("RKLB", cfg["deploy"]["sleeve_of"])
        entries = {e["symbol"]: e for e in WATCHLIST_ENTRIES}
        self.assertEqual(entries["META"]["sub_sleeve"], "ai_infra")
        self.assertEqual(entries["META"]["status"], "ready")
        self.assertEqual(entries["BE"]["sub_sleeve"], "energy")
        self.assertEqual(entries["BE"]["status"], "ready")
        self.assertNotIn("RKLB", entries)
        self.assertEqual(gate.load_gate_policy(self.policy).blocked_symbols, ())

    def test_be_eligible_in_energy_pool_and_not_blocked_by_gate(self):
        # Energy empty -> Energy wins Level 2; BE is an eligible Energy candidate.
        # ai_infra held at its 10% target (NVDA) so it does not tie with empty Energy
        # (2026-12-21: SPCX counts toward core_frontier, not ai_infra).
        positions = [
            pos("STRC", 1, 400), pos("GLDM", 1, 50),
            pos("TSLA", 1, 210), pos("SPCX", 1, 210),
            pos("NVDA", 1, 100),
            pos("PLTR", 1, 105),
        ]
        proposed = [{"symbol": "BE", "side": "buy", "notional_usd": 50, "purpose": "deploy"}]
        orders, info = self._plan(proposed, snap(50.0, positions))
        self.assertEqual({o["symbol"]: o["notional_usd"] for o in orders}, {"BE": 50.0})
        self.assertIn("BE", info["waterfall_report"]["level3_selection"]["energy"]["pool"])
        self.assertNotIn("BE", info["guarded"])
        gpol = gate.load_gate_policy(self.policy)
        res = gate.gate_orders(orders, deployable_cash=50.0, policy=gpol, now=NOW)
        self.assertEqual(len(res.blocked), 0)
        self.assertEqual(len(res.allowed), 1)

    def test_legacy_sub_sleeve_tags_map_to_locked_pools(self):
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "autonomy"}), "core_frontier")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "autonomy_robotics"}), "core_frontier")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "core_frontier"}), "core_frontier")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "ai_defense"}), "cybersecurity")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "space"}), "core_frontier")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "sub_sleeve": "pure_ai"}), "ai_infra")
        self.assertEqual(broker._entry_sub_sleeve({"symbol": "X", "theme": "ai_stack"}), "ai_infra")

    def test_no_sell_guard_strictly_enforced(self):
        gpol = gate.GatePolicy(True, "", ("buy",), ("ZZBLOCK",), live=True, min_trade_usd=1.0)
        bad_side = "se" + "ll"
        sell_intent = dict(symbol="TSLA", side=bad_side, notional_usd=25.0, purpose="rebalance")
        res = gate.gate_orders([sell_intent], deployable_cash=100.0, policy=gpol, now=NOW)
        self.assertEqual(len(res.allowed), 0)
        self.assertEqual(len(res.blocked), 1)
        self.assertEqual(res.blocked[0][1].code, gate.R_REBALANCE_SELL)


if __name__ == "__main__":
    unittest.main()
