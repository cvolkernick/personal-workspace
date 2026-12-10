"""Hashprice formula, HP7, percentile, hysteresis, breakeven $/TH, difficulty note."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.miner_buy_signal import (  # noqa: E402
    BLOCKS_PER_DAY,
    DAY_S,
    HP_SMA_DAYS,
    PERCENTILE_WINDOW,
    apply_hysteresis,
    attach_current_hashprice,
    breakeven_per_th,
    build_daily_hashprice,
    build_hp7_series,
    build_miner_signal,
    days_to_halving,
    difficulty_note,
    NO_PAYBACK_LABEL,
    LEVEL_GOOD,
    LEVEL_NEUTRAL,
    LEVEL_POOR,
    efficiency_cutoff_j_per_th,
    format_cutoff_info_line,
    format_power_cents,
    format_breakeven,
    format_hashprice,
    hashprice_usd_per_ph_day,
    load_signal_config,
    percentile_rank,
    raw_level,
    revenue_and_cost_per_th,
    reward_from_stats,
    subsidy_at_height,
    three_day_avg_hashrate_ph,
    trailing_window,
)


def _cfg(**overrides):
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


class TestHashpriceFormula(unittest.TestCase):
    def test_worked_example(self):
        # reward = 3.125 + 0.025 = 3.15 BTC
        # price  = $40,000
        # 3-day avg hashrate = 1,000,000 PH/s
        # HP = 144 * 3.15 * 40000 / 1_000_000 = 18.144
        reward = 3.125 + 0.025
        hp = hashprice_usd_per_ph_day(reward, 40_000, 1_000_000)
        self.assertAlmostEqual(hp, 18.144, places=6)
        self.assertAlmostEqual(BLOCKS_PER_DAY * 3.15 * 40_000 / 1_000_000, 18.144, places=6)

    def test_reward_from_144_block_fees(self):
        # 144 blocks, 348_009_158 sats of fees → 0.02416730263888889 BTC/block
        reward = reward_from_stats(348_009_158, 144)
        self.assertAlmostEqual(reward, 3.125 + 0.02416730263888889, places=12)

    def test_missing_inputs_return_none(self):
        self.assertIsNone(hashprice_usd_per_ph_day(None, 40_000, 1_000_000))
        self.assertIsNone(hashprice_usd_per_ph_day(3.15, None, 1_000_000))
        self.assertIsNone(hashprice_usd_per_ph_day(3.15, 40_000, 0))
        self.assertIsNone(hashprice_usd_per_ph_day(3.15, 40_000, -1))
        self.assertEqual(format_hashprice(None), "—")
        self.assertEqual(format_hashprice(18.144), "$18.14")

    def test_three_day_average(self):
        # 100, 200, 300 EH/s → 200 EH/s = 200_000 PH/s
        pts = [
            {"t": 1_700_000_000, "v": 100e18},
            {"t": 1_700_000_000 + DAY_S, "v": 200e18},
            {"t": 1_700_000_000 + 2 * DAY_S, "v": 300e18},
        ]
        self.assertAlmostEqual(three_day_avg_hashrate_ph(pts), 200_000.0, places=6)

    def test_three_day_average_rejects_gap(self):
        pts = [
            {"t": 1_700_000_000, "v": 100e18},
            {"t": 1_700_000_000 + DAY_S, "v": 200e18},
            {"t": 1_700_000_000 + 5 * DAY_S, "v": 300e18},
        ]
        self.assertIsNone(three_day_avg_hashrate_ph(pts))

    def test_hp7_sma(self):
        # Daily HP 18,19,20,21,22,23,24 → HP7 = 21
        t0 = 1_700_000_000
        daily = [{"t": t0 + i * DAY_S, "v": 18.0 + i} for i in range(7)]
        series = build_hp7_series(daily)
        self.assertEqual(len(series), 1)
        self.assertAlmostEqual(series[0]["v"], 21.0, places=6)
        self.assertEqual(HP_SMA_DAYS, 7)

    def test_attach_today_then_hp7(self):
        t0 = 1_700_000_000
        daily = [{"t": t0 + i * DAY_S, "v": 18.0 + i} for i in range(6)]
        today, hp7, series, hp7s = attach_current_hashprice(
            reward_btc=3.15,
            btc_usd=40_000,
            hashrate_ph_3d=1_000_000,
            daily_hp=daily,
            today_t=t0 + 6 * DAY_S,
        )
        self.assertAlmostEqual(today, 18.144, places=6)
        # last 7 daily values: 18,19,20,21,22,23,18.144 → mean
        expected = (18 + 19 + 20 + 21 + 22 + 23 + 18.144) / 7
        self.assertAlmostEqual(hp7, expected, places=6)
        self.assertEqual(len(series), 7)
        self.assertEqual(len(hp7s), 1)


class TestDailyBackfill(unittest.TestCase):
    def test_joins_hashrate_reward_and_price(self):
        t0 = 1_700_000_000
        hashrate = [{"t": t0 + i * DAY_S, "v": 1e21} for i in range(5)]  # 1_000_000 PH/s
        reward = {t0 + i * DAY_S: 3.15 for i in range(5)}
        price = {t0 + i * DAY_S: 40_000.0 for i in range(5)}
        daily = build_daily_hashprice(hashrate, reward, price)
        # First two days lack a 3-day hashrate window
        self.assertEqual(len(daily), 3)
        for p in daily:
            self.assertAlmostEqual(p["v"], 18.144, places=6)

    def test_skips_day_without_price(self):
        t0 = 1_700_000_000
        hashrate = [{"t": t0 + i * DAY_S, "v": 1e21} for i in range(5)]
        reward = {t0 + i * DAY_S: 3.15 for i in range(5)}
        price = {t0 + i * DAY_S: 40_000.0 for i in range(5) if i != 3}
        daily = build_daily_hashprice(hashrate, reward, price)
        self.assertEqual(len(daily), 2)


class TestPercentile(unittest.TestCase):
    def test_worked_example(self):
        # values 10,20,...,100; today=30 → 3 of 10 are <= 30 → P=30
        vals = [10.0 * i for i in range(1, 11)]
        self.assertAlmostEqual(percentile_rank(vals, 30.0), 30.0, places=6)

    def test_min_is_near_zero(self):
        vals = list(range(1, 366))
        p = percentile_rank(vals, 1)
        self.assertAlmostEqual(p, 100.0 / 365, places=6)

    def test_max_is_100(self):
        vals = list(range(1, 366))
        self.assertAlmostEqual(percentile_rank(vals, 365), 100.0, places=6)

    def test_empty(self):
        self.assertIsNone(percentile_rank([], 10))

    def test_trailing_365(self):
        t0 = 1_700_000_000
        series = [{"t": t0 + i * DAY_S, "v": float(i)} for i in range(400)]
        window = trailing_window(series, PERCENTILE_WINDOW)
        self.assertEqual(len(window), 365)
        self.assertEqual(window[0]["v"], 35.0)
        self.assertEqual(window[-1]["v"], 399.0)


class TestHysteresis(unittest.TestCase):
    def test_switches_only_after_three_straight_days(self):
        raw = ["NEUTRAL", "NEUTRAL", "NEUTRAL", "RICH", "RICH", "NEUTRAL", "RICH", "RICH", "RICH"]
        official = apply_hysteresis(raw)
        self.assertEqual(
            official,
            [None, None, "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "RICH"],
        )

    def test_no_level_until_three_straight(self):
        raw = ["NEUTRAL", "RICH", "NEUTRAL", "NEUTRAL", "NEUTRAL"]
        official = apply_hysteresis(raw)
        self.assertEqual(official, [None, None, None, None, "NEUTRAL"])

    def test_gap_resets_streak_but_keeps_official(self):
        raw = ["NEUTRAL", "NEUTRAL", "NEUTRAL", None, "RICH", "RICH", "RICH"]
        official = apply_hysteresis(raw)
        self.assertEqual(official, [None, None, "NEUTRAL", "NEUTRAL", "NEUTRAL", "NEUTRAL", "RICH"])

    def test_new_band_names_switch_after_three_days(self):
        raw = [LEVEL_POOR, LEVEL_POOR, LEVEL_POOR, LEVEL_GOOD, LEVEL_GOOD, LEVEL_GOOD]
        official = apply_hysteresis(raw)
        self.assertEqual(
            official,
            [None, None, LEVEL_POOR, LEVEL_POOR, LEVEL_POOR, LEVEL_GOOD],
        )


class TestRawLevel(unittest.TestCase):
    def test_boundaries_at_p20_and_p70(self):
        self.assertEqual(raw_level(20), LEVEL_GOOD)
        self.assertEqual(raw_level(0), LEVEL_GOOD)
        self.assertEqual(raw_level(20.01), LEVEL_NEUTRAL)
        self.assertEqual(raw_level(69.99), LEVEL_NEUTRAL)
        self.assertEqual(raw_level(70), LEVEL_POOR)
        self.assertEqual(raw_level(100), LEVEL_POOR)
        self.assertIsNone(raw_level(None))
        # margin_positive is ignored (API compat)
        self.assertEqual(raw_level(10, False), LEVEL_GOOD)
        self.assertEqual(raw_level(10, True), LEVEL_GOOD)
        self.assertEqual(raw_level(10, None), LEVEL_GOOD)
        self.assertNotIn("OPPORTUNISTIC", (raw_level(10), raw_level(20), raw_level(70)))
        self.assertNotIn("WAIT", (raw_level(10, False), raw_level(20, False)))
        self.assertNotIn("RICH", (raw_level(70), raw_level(100)))


class TestBreakeven(unittest.TestCase):
    """Worked numbers for the confirmed S21 inputs.

    cost_TH_day = 17.5/1000 * 24 * 0.0835 = 0.03507
    rev_TH_day  = HP7/1000 * 0.975
    """

    def test_worked_example_no_halving_in_window(self):
        # HP7=80 → rev=0.078, margin=0.04293
        # 540 * 0.04293 = 23.1822 $/TH; 200 TH = 4,636.44
        out = breakeven_per_th(80, _cfg(), days_to_halving_val=10_000)
        self.assertAlmostEqual(out["cost_th_day"], 0.03507, places=8)
        self.assertAlmostEqual(out["rev_th_day"], 0.078, places=8)
        self.assertAlmostEqual(out["margin_th_day"], 0.04293, places=8)
        self.assertAlmostEqual(out["breakeven_usd_per_th"], 540 * 0.04293, places=6)
        self.assertAlmostEqual(out["breakeven_usd_ref"], 200 * 540 * 0.04293, places=4)
        self.assertTrue(out["margin_positive"])
        self.assertEqual(out["label"], "$23.18/TH")
        self.assertEqual(out["label_ref"], "$4,636.44 for 200 TH")
        self.assertEqual(out["label"], format_breakeven(540 * 0.04293))

    def test_worked_example_halving_inside_window(self):
        # Halving after day 100:
        # 100 * 0.04293 + 440 * (0.039 - 0.03507) = 4.293 + 1.7292 = 6.0222
        out = breakeven_per_th(80, _cfg(), days_to_halving_val=100)
        expected = 100 * 0.04293 + 440 * (0.039 - 0.03507)
        self.assertAlmostEqual(out["breakeven_usd_per_th"], expected, places=6)
        self.assertAlmostEqual(out["breakeven_usd_ref"], expected * 200, places=4)
        self.assertTrue(out["margin_positive"])

    def test_negative_margin_is_wait_and_counts_every_day(self):
        # HP7=20 → rev=0.0195, margin=-0.01557
        no_halving = breakeven_per_th(20, _cfg(), days_to_halving_val=10_000)
        self.assertAlmostEqual(no_halving["margin_th_day"], 0.0195 - 0.03507, places=8)
        self.assertFalse(no_halving["margin_positive"])
        self.assertLess(no_halving["breakeven_usd_per_th"], 0)
        self.assertAlmostEqual(no_halving["breakeven_usd_per_th"], 540 * (0.0195 - 0.03507), places=6)
        self.assertFalse(no_halving["margin_positive"])
        # Badge is percentile-only; deal-watch still uses margin/breakeven.
        self.assertEqual(raw_level(10, no_halving["margin_positive"]), LEVEL_GOOD)

        with_halving = breakeven_per_th(20, _cfg(), days_to_halving_val=100)
        expected = 100 * (0.0195 - 0.03507) + 440 * (0.00975 - 0.03507)
        self.assertAlmostEqual(with_halving["breakeven_usd_per_th"], expected, places=6)
        self.assertLess(with_halving["breakeven_usd_per_th"], no_halving["breakeven_usd_per_th"])

    def test_thin_positive_margin_can_go_nonpositive_after_halving(self):
        # HP7=40 → today's margin > 0, but 440 post-halving days are negative
        # enough that the 540-day sum is negative → not margin_positive.
        out = breakeven_per_th(40, _cfg(), days_to_halving_val=100)
        expected = 100 * (0.039 - 0.03507) + 440 * (0.0195 - 0.03507)
        self.assertAlmostEqual(out["breakeven_usd_per_th"], expected, places=6)
        self.assertGreater(out["margin_th_day"], 0)
        self.assertFalse(out["margin_positive"])
        self.assertLess(out["breakeven_usd_per_th"], 0)
        self.assertEqual(out["label"], "No price pays back right now")
        self.assertEqual(out["label_ref"], "")
        self.assertEqual(raw_level(10, out["margin_positive"]), LEVEL_GOOD)

    def test_needs_inputs_when_hp7_missing(self):
        out = breakeven_per_th(None, _cfg(), days_to_halving_val=400)
        self.assertEqual(out["label"], "needs inputs")
        self.assertIsNone(out["breakeven_usd_per_th"])
        self.assertIn("HP7", out["needs"])

    def test_already_halved_sums_half_revenue(self):
        out = breakeven_per_th(80, _cfg(), days_to_halving_val=0)
        self.assertAlmostEqual(out["breakeven_usd_per_th"], 540 * (0.039 - 0.03507), places=6)

    def test_nonpositive_breakeven_uses_no_price_wording(self):
        no_halving = breakeven_per_th(20, _cfg(), days_to_halving_val=10_000)
        self.assertLess(no_halving["breakeven_usd_per_th"], 0)
        self.assertEqual(no_halving["label"], "No price pays back right now")
        self.assertEqual(no_halving["label_ref"], "")
        self.assertEqual(no_halving["label"], NO_PAYBACK_LABEL)

        # Zero is also non-positive: no $0.00/TH and no 200 TH figure.
        self.assertEqual(format_breakeven(0), "No price pays back right now")
        self.assertEqual(format_breakeven(0, suffix=" for 200 TH"), "No price pays back right now")
        self.assertEqual(format_breakeven(-5.62), "No price pays back right now")
        self.assertEqual(format_breakeven(-1123.80, suffix=" for 200 TH"), "No price pays back right now")

    def test_positive_breakeven_keeps_dollar_labels(self):
        out = breakeven_per_th(80, _cfg(), days_to_halving_val=10_000)
        self.assertGreater(out["breakeven_usd_per_th"], 0)
        self.assertEqual(out["label"], "$23.18/TH")
        self.assertEqual(out["label_ref"], "$4,636.44 for 200 TH")
        self.assertNotIn("No price pays back right now", out["label"])
        self.assertNotIn("No price pays back right now", out["label_ref"])


class TestSignalAssembly(unittest.TestCase):
    def _series(self, mid, low, low_days=3, mid_days=367):
        t0 = 1_700_000_000
        series = [{"t": t0 + i * DAY_S, "v": float(mid)} for i in range(mid_days)]
        series.extend({"t": t0 + (mid_days + i) * DAY_S, "v": float(low)} for i in range(low_days))
        return series

    def test_not_enough_history(self):
        t0 = 1_700_000_000
        series = [{"t": t0 + i * DAY_S, "v": 80.0} for i in range(20)]
        sig = build_miner_signal(
            hp7_series=series,
            daily_hashprice=series,
            current_hp7=80.0,
            config=_cfg(),
            tip_height=979_078,
            adjustment={"difficulty_change_pct": -6.0, "remaining_time_s": 5 * 86_400},
        )
        self.assertEqual(sig["history"], "not enough history")
        self.assertIsNone(sig["percentile"])
        self.assertIsNone(sig["level"])
        self.assertEqual(sig["hp7_label"], "$80.00")
        self.assertIsNotNone(sig["breakeven"]["breakeven_usd_per_th"])
        self.assertNotIn("assumed", str(sig).lower())
        self.assertNotIn("machine_price", str(sig))
        self.assertNotIn("needs machine price", str(sig).lower())

    def test_low_percentile_is_good_time_to_buy_regardless_of_margin(self):
        series = self._series(120, 80)
        sig = build_miner_signal(
            hp7_series=series,
            daily_hashprice=series,
            current_hp7=80.0,
            config=_cfg(),
            tip_height=979_078,
            adjustment=None,
            seconds_per_block=600,
        )
        self.assertEqual(sig["history"], "ok")
        self.assertLessEqual(sig["percentile"], 20)
        self.assertEqual(sig["level"], LEVEL_GOOD)
        self.assertEqual(
            sig["reading"],
            "Mining pays poorly, so miners are usually cheap; a good window to shop",
        )
        self.assertAlmostEqual(sig["range_365_min"], 80.0)
        self.assertAlmostEqual(sig["range_365_max"], 120.0)
        self.assertIn("Machines need under", sig["efficiency_info"])
        self.assertNotIn("S21", sig["reading"])
        self.assertNotIn("S21", sig["efficiency_info"] or "")

    def test_low_percentile_stays_good_when_margin_is_negative(self):
        # HP7=20 has a negative power margin; the badge still says GOOD TIME TO BUY.
        series = self._series(50, 20)
        sig = build_miner_signal(
            hp7_series=series,
            daily_hashprice=series,
            current_hp7=20.0,
            config=_cfg(),
            tip_height=979_078,
            adjustment=None,
            seconds_per_block=600,
        )
        self.assertEqual(sig["level"], LEVEL_GOOD)
        self.assertEqual(
            sig["reading"],
            "Mining pays poorly, so miners are usually cheap; a good window to shop",
        )
        self.assertFalse(sig["breakeven"]["margin_positive"])
        self.assertLess(sig["breakeven"]["breakeven_usd_per_th"], 0)

    def test_one_low_day_does_not_leave_poor(self):
        series = self._series(120, 80, low_days=1, mid_days=367)
        sig = build_miner_signal(
            hp7_series=series,
            daily_hashprice=series,
            current_hp7=80.0,
            config=_cfg(),
            tip_height=979_078,
            adjustment=None,
        )
        self.assertLessEqual(sig["percentile"], 20)
        self.assertEqual(sig["level"], LEVEL_POOR)

    def test_high_percentile_is_poor_time_to_buy(self):
        # Year of 40, then 3 days at 80 (P high).
        series = self._series(40, 80)
        sig = build_miner_signal(
            hp7_series=series,
            daily_hashprice=series,
            current_hp7=80.0,
            config=_cfg(),
            tip_height=979_078,
            adjustment=None,
            seconds_per_block=600,
        )
        self.assertGreaterEqual(sig["percentile"], 70)
        self.assertEqual(sig["level"], LEVEL_POOR)
        self.assertEqual(
            sig["reading"],
            "Mining pays well, so miners are pricey; better to hold or sell",
        )

    def test_dash_when_hp7_missing(self):
        sig = build_miner_signal(
            hp7_series=[],
            daily_hashprice=[],
            current_hp7=None,
            config=_cfg(),
            tip_height=None,
            adjustment=None,
        )
        self.assertEqual(sig["hp7_label"], "—")
        self.assertEqual(sig["history"], "not enough history")
        self.assertIsNone(sig["level"])
        self.assertEqual(sig["breakeven"]["label"], "needs inputs")

    def test_committed_config_has_confirmed_inputs_and_no_machine_price(self):
        cfg = load_signal_config()
        self.assertNotIn("machine_price_usd", cfg)
        self.assertNotIn("assumed_confirm", cfg)
        self.assertAlmostEqual(cfg["power_rate_usd_kWh"], 0.085)  # 8.5¢ all-in, CoreX invoices, eff. 2026-07-01
        self.assertAlmostEqual(cfg["pool_fee_pct"], 2.5)
        self.assertAlmostEqual(cfg["J_per_TH"], 17.5)
        self.assertEqual(cfg["machine_TH"], 200)
        self.assertTrue(cfg.get("include_negative_margin_days"))
        blob = (Path(__file__).resolve().parents[1] / "miner_buy_signal.json").read_text(encoding="utf-8").lower()
        self.assertNotIn("assumed, confirm", blob)
        self.assertNotIn("needs machine price", blob)
        self.assertIn("conservative", blob)


class TestEfficiencyCutoff(unittest.TestCase):
    def test_worked_example(self):
        # 25.67 × 0.975 ÷ (24 × 0.0835) = 12.489… ≈ 12.5
        x = efficiency_cutoff_j_per_th(25.67, _cfg())
        self.assertAlmostEqual(x, 25.67 * 0.975 / (24 * 0.0835), places=8)
        self.assertAlmostEqual(x, 12.489146706586826, places=6)
        self.assertEqual(format_power_cents(0.0835), "8.35¢")
        self.assertEqual(format_power_cents(0.08), "8¢")
        self.assertEqual(
            format_cutoff_info_line(x, _cfg()),
            "Machines need under 12.5 J/TH to beat 8.35¢ power right now",
        )

    def test_missing_hp7_returns_none(self):
        self.assertIsNone(efficiency_cutoff_j_per_th(None, _cfg()))
        self.assertIsNone(format_cutoff_info_line(None, _cfg()))




if __name__ == "__main__":
    unittest.main()
