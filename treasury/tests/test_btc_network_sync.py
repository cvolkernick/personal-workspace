"""Bitcoin network hashrate + difficulty snapshot (mempool.space)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.btc_network_sync import (  # noqa: E402
    HASHRATE_URL,
    WINDOW,
    btc_network_payload,
    enrich_hashprice,
    format_difficulty,
    format_hashrate_hs,
    normalize_network,
    write_btc_network_snapshot,
)
from treasury.miner_buy_signal import DAY_S  # noqa: E402

FIXTURE = ROOT / "treasury" / "tests" / "fixtures" / "btc_network_mempool.json"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class TestFormatters(unittest.TestCase):
    def test_hashrate_eh(self):
        self.assertEqual(format_hashrate_hs(927200699635722500000), "927.2 EH/s")

    def test_difficulty_t(self):
        self.assertEqual(format_difficulty(125807076547197.5), "125.8 T")

    def test_empty(self):
        self.assertEqual(format_hashrate_hs(None), "—")
        self.assertEqual(format_difficulty(""), "—")


class TestNormalize(unittest.TestCase):
    def test_fixture_series_and_current(self):
        raw = _fixture()
        out = normalize_network(raw["hashrate"], raw["adjustment"], as_of="2026-09-05T20:00:00+00:00")
        self.assertTrue(out["ok"])
        self.assertEqual(out["source"], "mempool.space")
        self.assertEqual(out["window"], WINDOW)
        self.assertTrue(HASHRATE_URL.endswith("/all"))
        self.assertEqual(len(out["hashrate"]), 4)
        self.assertEqual(len(out["difficulty"]), 3)
        self.assertEqual(out["hashrate"][0]["t"], 1693958400)
        self.assertEqual(out["difficulty"][-1]["height"], 963648)
        self.assertAlmostEqual(out["current_hashrate"], 927200699635722500000, delta=1e6)
        self.assertAlmostEqual(out["current_difficulty"], 125807076547197.5, places=1)
        self.assertEqual(out["hashrate_label"], "927.2 EH/s")
        self.assertEqual(out["difficulty_label"], "125.8 T")
        adj = out["adjustment"]
        self.assertEqual(adj["remaining_blocks"], 3)
        self.assertAlmostEqual(adj["difficulty_change_pct"], 1.268, places=3)
        self.assertTrue(str(adj["estimated_retarget_at"]).startswith("2026-"))
        # Fixture remainingTime is 1,778,337 ms ≈ 29.6 minutes for 3 blocks.
        self.assertAlmostEqual(adj["remaining_time_s"], 1778337 / 1000.0, places=3)

    def test_remaining_time_already_in_seconds_is_left_alone(self):
        raw = _fixture()
        adj_in = dict(raw["adjustment"])
        adj_in["remainingTime"] = 1800  # 3 blocks × 600 s
        out = normalize_network(raw["hashrate"], adj_in)
        self.assertAlmostEqual(out["adjustment"]["remaining_time_s"], 1800.0, places=3)

    def test_rejects_empty_object(self):
        out = normalize_network({})
        self.assertFalse(out["ok"])
        self.assertIn("no hashrate or difficulty", out["error"])

    def test_rejects_non_object(self):
        out = normalize_network([])
        self.assertFalse(out["ok"])


class TestPayloadCache(unittest.TestCase):
    def test_fresh_snapshot_skips_network(self):
        raw = _fixture()
        snap = normalize_network(raw["hashrate"], raw["adjustment"])
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "btc_network_latest.json"
            write_btc_network_snapshot(snap, path)
            with mock.patch("treasury.btc_network_sync.fetch_btc_network") as fetch:
                out = btc_network_payload(refresh_if_stale=True, path=path)
                fetch.assert_not_called()
            self.assertTrue(out["ok"])
            self.assertEqual(len(out["hashrate"]), 4)

    def test_missing_without_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "missing.json"
            out = btc_network_payload(refresh_if_stale=False, path=path)
            self.assertFalse(out["ok"])
            self.assertEqual(out["status"], "missing")

    def test_short_window_snapshot_refetches(self):
        raw = _fixture()
        snap = normalize_network(raw["hashrate"], raw["adjustment"])
        snap["window"] = "3y"
        live = dict(snap)
        live["window"] = WINDOW
        live["hashrate_label"] = "refetched"
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "btc_network_latest.json"
            write_btc_network_snapshot(snap, path)
            with mock.patch(
                "treasury.btc_network_sync.fetch_btc_network", return_value=live
            ) as fetch:
                out = btc_network_payload(refresh_if_stale=True, path=path)
                fetch.assert_called_once()
            self.assertEqual(out["window"], WINDOW)
            self.assertEqual(out["hashrate_label"], "refetched")




def _hp_config(**overrides):
    cfg = {
        "machine_name": "Antminer S21",
        "machine_TH": 200,
        "J_per_TH": 17.5,
        "power_rate_usd_kWh": 0.0835,
        "pool_fee_pct": 2.5,
        "payback_horizon_days": 540,
        "next_halving_height": 1_050_000,
        "include_negative_margin_days": True,
    }
    cfg.update(overrides)
    return cfg


class TestHashpriceEnrich(unittest.TestCase):
    def _base(self):
        raw = _fixture()
        return normalize_network(raw["hashrate"], raw["adjustment"], as_of="2026-09-05T20:00:00+00:00")

    def test_dash_when_price_and_fees_missing(self):
        out = enrich_hashprice(self._base(), config=_hp_config())
        self.assertTrue(out["ok"])
        self.assertIsNone(out["current_hashprice"])
        self.assertIsNone(out["current_hp7"])
        self.assertEqual(out["hashprice_label"], "—")
        self.assertIn("hashprice_error", out)
        self.assertEqual(out["miner_signal"]["hp7_label"], "—")
        self.assertEqual(out["miner_signal"]["history"], "not enough history")

    def test_worked_inputs_set_current_hashprice(self):
        # Build a 3-day hashrate of 1e21 H/s (1,000,000 PH/s) and known fees/price.
        t0 = 1_700_121_600  # already a UTC midnight
        payload = {
            "ok": True,
            "status": "live",
            "hashrate": [{"t": t0 + i * DAY_S, "v": 1e21} for i in range(10)],
            "difficulty": [],
            "adjustment": {
                "difficulty_change_pct": -6.0,
                "remaining_blocks": 698,
                "remaining_time_s": 5 * 86_400,
                "next_retarget_height": 979_776,
            },
        }
        reward_stats = {
            "startBlock": 978_935,
            "endBlock": 979_078,
            "totalFee": "348009158",
            "totalReward": "45348009158",
        }
        prices = {"USD": 40_000}
        # Historical rewards/prices so a short series exists; not 365 days.
        rewards = [
            {
                "avgHeight": 900_000 + i,
                "timestamp": t0 + i * DAY_S,
                "avgRewards": int(3.15 * 1e8),
                "USD": 40_000,
            }
            for i in range(10)
        ]
        hist = {"prices": [{"time": t0 + i * DAY_S, "USD": 40_000} for i in range(10)]}
        out = enrich_hashprice(
            payload,
            prices_raw=prices,
            reward_stats_raw=reward_stats,
            rewards_raw=rewards,
            hist_prices_raw=hist,
            config=_hp_config(),
            now_ts=t0 + 9 * DAY_S,
        )
        self.assertIsNotNone(out["current_hashprice"])
        # reward = 3.125 + 348009158/144/1e8; hp = 144 * reward * 40000 / 1_000_000
        fee = 348_009_158 / 144 / 1e8
        expected = 144 * (3.125 + fee) * 40_000 / 1_000_000
        self.assertAlmostEqual(out["current_hashprice"], expected, places=6)
        self.assertIsNotNone(out["current_hp7"])
        self.assertTrue(out["hashprice_label"].startswith("$"))
        self.assertNotEqual(out["hashprice_label"], "—")
        self.assertEqual(out["miner_signal"]["history"], "not enough history")
        self.assertIn("breakeven_usd_per_th", out["miner_signal"]["breakeven"])
        self.assertNotIn("payback", out["miner_signal"])
        self.assertNotIn("assumed", str(out["miner_signal"]).lower())
        self.assertIn("lifts hashprice", out["miner_signal"]["difficulty_note"] or "")


if __name__ == "__main__":
    unittest.main()
