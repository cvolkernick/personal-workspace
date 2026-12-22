"""core_frontier 30% whole-fund floor (Chris 2026-12-21, via Nakatoshi/Grok).

Level 1 unchanged: 60% Stocks / 40% Sound Money & Digital Credit (35 BTC+DC + 5 GLDM).
Level 2 Stocks: core_frontier (TSLA + SPCX) 30% FLOOR, filled first while below 30%;
ai_infra 10 / cybersecurity 10 / energy 10. Buy-only, never sells.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury import fund_manager_broker as broker
from treasury import fund_manager_order_gate as gate
from treasury.tests.test_fund_manager_dynamic_waterfall import (
    NOW,
    SHIPPED_POLICY,
    WATCHLIST_ENTRIES,
    pos,
    snap,
)

CORE = {"TSLA", "SPCX"}
AI = {"NVDA", "GOOGL", "AMZN", "AAPL", "ASML", "META"}
CYBER = {"PLTR", "CRWD", "S"}
ENERGY = {"CCJ", "GEV", "VRT", "OKLO", "MARA", "BWXT", "VST", "CEG", "BE", "GRID"}


class TestCoreFrontierFloor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.policy = self.dir / "fund_manager.json"
        self.policy.write_text(json.dumps(SHIPPED_POLICY), encoding="utf-8")
        self.ledger = self.dir / "ledger.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _plan(self, buys, snapshot):
        return broker.plan_intents(
            buys, snapshot=snapshot, policy_path=self.policy, ledger_path=self.ledger,
            now=NOW, persist=False,
        )

    @staticmethod
    def _legs(orders):
        return {o["symbol"]: o["notional_usd"] for o in orders}

    # ---- config ----------------------------------------------------------
    def test_policy_pools_weights_and_allowlist(self):
        cfg, err = broker.load_adapter_config(self.policy)
        self.assertEqual(err, "")
        dep = cfg["deploy"]
        self.assertEqual(dep["mode"], "dynamic_waterfall")
        self.assertEqual(tuple(dep["macro_sleeves"]["stocks_growth"]["sub_sleeves"]),
                         ("core_frontier", "ai_infra", "cybersecurity", "energy"))
        pct = {k: float(v["pct"]) for k, v in dep["sleeves"].items()}
        self.assertEqual(pct, {
            "btc_digital_credit": 35.0, "gldm": 5.0,
            "core_frontier": 30.0, "ai_infra": 10.0, "cybersecurity": 10.0, "energy": 10.0,
        })
        self.assertAlmostEqual(sum(pct[k] for k in ("core_frontier", "ai_infra", "cybersecurity", "energy")), 60.0)
        self.assertAlmostEqual(sum(pct.values()), 100.0)
        self.assertNotIn("autonomy_robotics", dep["sleeves"])

        core = dep["sleeves"]["core_frontier"]
        self.assertEqual(set(core["seed_symbols"]), CORE)
        self.assertTrue(core["floor_first"])
        self.assertEqual(set(dep["sleeves"]["ai_infra"]["seed_symbols"]), AI)
        self.assertNotIn("SPCX", dep["sleeves"]["ai_infra"]["seed_symbols"])
        self.assertFalse(dep["sleeves"]["ai_infra"].get("floor_first"))
        self.assertEqual(set(dep["sleeves"]["cybersecurity"]["seed_symbols"]), CYBER)
        self.assertEqual(set(dep["sleeves"]["energy"]["seed_symbols"]), ENERGY)
        self.assertNotIn("EVGO", dep["sleeves"]["energy"]["seed_symbols"])

        self.assertEqual(dep["sleeve_of"].get("TSLA"), "core_frontier")
        self.assertEqual(dep["sleeve_of"].get("SPCX"), "core_frontier")
        self.assertIn("TSLA", cfg["allowlist"])
        self.assertIn("SPCX", cfg["allowlist"])

        # consider_share mirror agrees
        cs = json.loads((ROOT / "investment" / "consider_share.json").read_text(encoding="utf-8"))["sub_sleeves"]
        self.assertEqual(set(cs), {"core_frontier", "ai_infra", "cybersecurity", "energy"})
        self.assertEqual(cs["core_frontier"]["seed_symbols"], ["TSLA", "SPCX"])
        self.assertEqual(cs["core_frontier"]["whole_fund_pct"], 30.0)
        self.assertNotIn("SPCX", cs["ai_infra"]["seed_symbols"])
        self.assertEqual(cs["ai_infra"]["whole_fund_pct"], 10.0)

        # watchlist: no entry drags TSLA/SPCX into ai_infra or another sleeve
        for e in WATCHLIST_ENTRIES:
            if str(e.get("symbol")).upper() in CORE:
                self.assertIn(broker._entry_sub_sleeve(e), (None, "core_frontier"))
        entries = {e["symbol"]: e for e in WATCHLIST_ENTRIES}
        self.assertEqual(entries["EVGO"]["status"], "pass")

    # ---- Case A: core below floor -> core first ---------------------------
    def test_case_a_core_below_floor_routes_to_tsla_spcx_first_even_if_not_most_underweight(self):
        # Invested $920 + $30 deposit -> total after $950. Stocks $450 < $570.
        # core TSLA+SPCX = $250 < $285 floor, gap to floor $35 > $30 deposit.
        # ai_infra $0 has a bigger gap ($95) but the floor goes first.
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 150), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        orders, info = self._plan([], snap(30.0, positions))
        legs = self._legs(orders)
        self.assertTrue(legs)
        self.assertTrue(set(legs) <= CORE, legs)
        self.assertAlmostEqual(sum(legs.values()), 30.0, places=2)
        self.assertTrue(all(o["side"] == "buy" and o["sleeve"] == "core_frontier" for o in orders))
        rep = info["waterfall_report"]
        self.assertEqual(rep["level2_floor_first"]["stocks_growth"]["sleeves"], ["core_frontier"])
        self.assertAlmostEqual(rep["level2_floor_first"]["stocks_growth"]["gap_to_floor_usd"], 35.0, places=2)
        self.assertEqual(info["pending_approvals"], [])

    def test_case_a_partial_fill_then_spillover_to_remaining_sleeves(self):
        # Same book, $100 deposit -> total after $1020, floor $306, core gap $56.
        # Stocks gap = $612 - $450 = $162, so $100 all goes to Stocks:
        # $56 to core_frontier (fills the floor), $44 spills to ai_infra (largest remaining gap).
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 150), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        orders, info = self._plan([], snap(100.0, positions))
        legs = self._legs(orders)
        core_usd = sum(v for s, v in legs.items() if s in CORE)
        ai_usd = sum(v for s, v in legs.items() if s in AI)
        self.assertAlmostEqual(core_usd, 56.0, places=2)
        self.assertAlmostEqual(ai_usd, 44.0, places=2)
        self.assertAlmostEqual(sum(legs.values()), 100.0, places=2)
        self.assertTrue(set(legs) <= CORE | AI, legs)
        self.assertTrue(all(o["side"] == "buy" for o in orders))

    def test_case_a_spillover_reaches_more_than_one_remaining_sleeve(self):
        # $150 deposit (the per-day cap) -> total after $1070, floor $321, core gap $71.
        # $71 fills core_frontier; $79 spills: ai_infra fills to its 10% ($107), the
        # rest goes to the next most underweight remaining sleeves.
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 150), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        orders, info = self._plan([], snap(150.0, positions))
        legs = self._legs(orders)
        rep = info["waterfall_report"]
        core_usd = sum(v for s, v in legs.items() if s in CORE)
        ai_usd = sum(v for s, v in legs.items() if s in AI)
        floor_gap = rep["level2_floor_first"]["stocks_growth"]["gap_to_floor_usd"]
        self.assertAlmostEqual(floor_gap, 71.0, places=2)
        self.assertAlmostEqual(core_usd, 71.0, places=2)
        self.assertAlmostEqual(ai_usd, 79.0, places=2)
        self.assertTrue(set(legs) <= CORE | AI | CYBER | ENERGY, legs)
        self.assertAlmostEqual(sum(legs.values()), 150.0, places=2)
        self.assertTrue(all(o["side"] == "buy" for o in orders))

    def test_case_a_proposed_weights_respected_inside_core_pool(self):
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 150), pos("SPCX", 1, 100),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100),
        ]
        proposed = [
            {"symbol": "SPCX", "side": "buy", "notional_usd": 30, "purpose": "deploy"},
            {"symbol": "TSLA", "side": "buy", "notional_usd": 20, "purpose": "deploy"},
        ]
        orders, _ = self._plan(proposed, snap(30.0, positions))
        self.assertEqual(self._legs(orders), {"SPCX": 18.0, "TSLA": 12.0})

    # ---- Case B: core at/above floor -> 10/10/10, no sells -----------------
    def test_case_b_core_drift_above_floor_no_sells_routes_to_remaining_sleeves(self):
        # total after $1050. core TSLA+SPCX = $367.50 = 35% > 30% floor. Stocks $517.50 < $630.
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 200), pos("SPCX", 1, 167.5),
            pos("PLTR", 1, 50), pos("CCJ", 1, 50), pos("NVDA", 1, 50),
        ]
        orders, info = self._plan([], snap(50.0, positions))
        legs = self._legs(orders)
        self.assertTrue(legs)
        self.assertFalse(set(legs) & CORE, legs)
        self.assertTrue(set(legs) <= AI | CYBER | ENERGY, legs)
        self.assertAlmostEqual(sum(legs.values()), 50.0, places=2)
        self.assertTrue(all(o["side"] == "buy" for o in orders))
        self.assertNotIn("level2_floor_first", info["waterfall_report"])
        # gate accepts only buys
        gpol = gate.load_gate_policy(self.policy)
        res = gate.gate_orders(orders, deployable_cash=50.0, policy=gpol, now=NOW)
        self.assertEqual(len(res.blocked), 0)

    def test_case_b_core_exactly_at_floor_gets_no_new_money(self):
        # total after $1000 -> floor $300. core = $300 exactly.
        positions = [
            pos("STRC", 1, 350), pos("GLDM", 1, 50),
            pos("TSLA", 1, 150), pos("SPCX", 1, 150),
            pos("PLTR", 1, 100), pos("CCJ", 1, 100), pos("NVDA", 1, 50),
        ]
        orders, info = self._plan([], snap(50.0, positions))
        legs = self._legs(orders)
        self.assertFalse(set(legs) & CORE, legs)
        self.assertTrue(set(legs) <= AI | CYBER | ENERGY, legs)

    def test_case_b_proposed_core_buys_are_repaired_away_when_above_floor(self):
        positions = [
            pos("STRC", 1, 420), pos("GLDM", 1, 50),
            pos("TSLA", 1, 200), pos("SPCX", 1, 167.5),
            pos("PLTR", 1, 50), pos("CCJ", 1, 50), pos("NVDA", 1, 50),
        ]
        proposed = [{"symbol": "TSLA", "side": "buy", "notional_usd": 50, "purpose": "deploy"}]
        orders, _ = self._plan(proposed, snap(50.0, positions))
        legs = self._legs(orders)
        self.assertNotIn("TSLA", legs)
        self.assertTrue(set(legs) <= AI | CYBER | ENERGY, legs)

    # ---- Case C: Stocks at/over target -> Sound Money ----------------------
    def test_case_c_stocks_overweight_routes_to_sound_money_even_if_core_below_floor(self):
        # Stocks $750 (75%), core $250 < 30%, but Level 1 sends new money to Sound Money.
        positions = [
            pos("STRC", 1, 250),
            pos("TSLA", 1, 150), pos("SPCX", 1, 100),
            pos("NVDA", 1, 200), pos("PLTR", 1, 150), pos("CCJ", 1, 150),
        ]
        orders, info = self._plan([], snap(50.0, positions))
        legs = self._legs(orders)
        self.assertTrue(legs)
        self.assertTrue(all(o["sleeve"] in ("btc_digital_credit", "gldm") for o in orders), legs)
        self.assertFalse(set(legs) & CORE, legs)
        self.assertTrue(all(o["side"] == "buy" for o in orders))

    def test_floor_never_pushes_core_past_floor_within_one_run(self):
        cfg, err = broker.load_adapter_config(self.policy)
        self.assertEqual(err, "")
        held = {
            "STRC": Decimal("420"), "GLDM": Decimal("50"),
            "TSLA": Decimal("150"), "SPCX": Decimal("100"),
            "PLTR": Decimal("100"), "CCJ": Decimal("100"),
        }
        legs, rep = broker.allocate_dynamic_waterfall(
            Decimal("100"), held, Decimal("1000"), cfg, guarded={},
        )
        core_after = held["TSLA"] + held["SPCX"] + sum((legs.get(s, Decimal(0)) for s in CORE), Decimal(0))
        self.assertAlmostEqual(float(core_after), 330.0, places=2)  # exactly the 30% floor of $1100


if __name__ == "__main__":
    unittest.main()
