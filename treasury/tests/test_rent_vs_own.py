"""Rent-vs-own hashrate comparison: formulas, verdict, failure path, config sources."""

from __future__ import annotations

import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury import rent_vs_own as rvo  # noqa: E402
from treasury.btc_network_sync import PRICES_URL  # noqa: E402
from treasury.miner_buy_signal import CONFIG_PATH, load_signal_config  # noqa: E402

# Spec numbers (Naka, 2026-12-09): A3 Pro $10,900, 660 TH, 8,250 W, 8.5¢/kWh, 540 days.
A3 = {"price_usd": 10900, "TH": 660, "W": 8250}
RATE = 0.085


def _fake_get_json(stats=None, book=None, prices=None, errs=None):
    """Return a get_json double keyed by URL. errs maps URL -> error string."""
    errs = errs or {}
    table = {
        rvo.BRAIINS_STATS_URL: stats,
        rvo.BRAIINS_ORDERBOOK_URL: book,
        PRICES_URL: prices,
    }

    def get(url, timeout):
        if url in errs:
            return None, errs[url]
        return table.get(url), None

    return get


def _assert_clean(tc: unittest.TestCase, payload: dict) -> None:
    """No NaN or inf anywhere, and the payload must serialize strictly."""
    json.dumps(payload, allow_nan=False)


class TestFormulas(unittest.TestCase):
    def test_own_a3_pro_matches_spec(self) -> None:
        own = rvo.own_usd_per_ph_day(A3["price_usd"], A3["TH"], A3["W"], RATE, 540)
        self.assertIsNotNone(own)
        self.assertAlmostEqual(own["usd_per_th"], 10900 / 660, places=9)
        self.assertAlmostEqual(own["j_per_th"], 8250 / 660, places=9)
        self.assertAlmostEqual(own["j_per_th"], 12.5, places=9)
        # $/TH × 1000 ÷ 540 = 30.58 ; J/TH × 24 × 0.085 = 25.50
        self.assertAlmostEqual(own["capex_usd_per_ph_day"], 10900 / 660 * 1000 / 540, places=9)
        self.assertAlmostEqual(own["capex_usd_per_ph_day"], 30.58, places=2)
        self.assertAlmostEqual(own["power_usd_per_ph_day"], 25.50, places=9)
        self.assertAlmostEqual(own["total_usd_per_ph_day"], 56.08, places=2)

    def test_rent_formula_units(self) -> None:
        # 0.43 BTC/EH/day × $50,000 ÷ 1000 = $21.50 per PH/day
        self.assertAlmostEqual(rvo.rent_usd_per_ph_day(0.43, 50_000), 21.5, places=9)
        # Naka's reading: ~$21.7 rent is about 0.434 BTC/EH/day at $50k.
        self.assertAlmostEqual(rvo.rent_usd_per_ph_day(0.4340, 50_000), 21.7, places=6)

    def test_rent_accepts_numeric_strings(self) -> None:
        self.assertAlmostEqual(rvo.rent_usd_per_ph_day("0.5", "40000"), 20.0, places=9)

    def test_verdict_rent_when_cheaper(self) -> None:
        self.assertEqual(rvo.verdict(21.7, 56.08), "RENT")

    def test_verdict_own_when_rent_is_higher(self) -> None:
        self.assertEqual(rvo.verdict(80.0, 56.08), "OWN")

    def test_verdict_tie_is_own(self) -> None:
        self.assertEqual(rvo.verdict(56.08, 56.08), "OWN")

    def test_verdict_none_when_either_side_missing(self) -> None:
        self.assertIsNone(rvo.verdict(None, 56.08))
        self.assertIsNone(rvo.verdict(21.7, None))
        self.assertIsNone(rvo.verdict(float("nan"), 56.08))
        self.assertIsNone(rvo.verdict(21.7, float("inf")))

    def test_own_rejects_bad_inputs(self) -> None:
        bad = [
            (None, 660, 8250, RATE),
            (10900, 0, 8250, RATE),
            (10900, 660, 0, RATE),
            (10900, -1, 8250, RATE),
            (10900, 660, 8250, None),
            (10900, 660, 8250, -0.01),
            (10900, 660, 8250, float("nan")),
            (float("inf"), 660, 8250, RATE),
            ("abc", 660, 8250, RATE),
            (True, 660, 8250, RATE),
        ]
        for args in bad:
            self.assertIsNone(rvo.own_usd_per_ph_day(*args), args)
        self.assertIsNone(rvo.own_usd_per_ph_day(10900, 660, 8250, RATE, 0))

    def test_rent_rejects_bad_inputs(self) -> None:
        for ask, px in [
            (None, 50_000),
            (0.43, None),
            (0, 50_000),
            (0.43, 0),
            (-0.43, 50_000),
            (float("nan"), 50_000),
            (0.43, float("inf")),
            ("n/a", 50_000),
        ]:
            self.assertIsNone(rvo.rent_usd_per_ph_day(ask, px), (ask, px))

    def test_fleet_power_context(self) -> None:
        f = rvo.fleet_power_usd_per_ph_day({"count": 2, "TH_each": 195, "W_each": 3420}, RATE)
        self.assertEqual(f["total_th"], 390)
        self.assertEqual(f["total_w"], 6840)
        self.assertAlmostEqual(f["j_per_th"], 3420 / 195, places=9)
        self.assertAlmostEqual(f["power_usd_per_ph_day"], 3420 / 195 * 24 * 0.085, places=9)
        self.assertIsNone(rvo.fleet_power_usd_per_ph_day(None, RATE))
        self.assertIsNone(rvo.fleet_power_usd_per_ph_day({"count": 2, "TH_each": 0, "W_each": 3420}, RATE))


class TestBestAsk(unittest.TestCase):
    def test_stats_best_ask_sat_to_btc(self) -> None:
        # Braiins prices are sat per EH per day, as strings.
        self.assertAlmostEqual(rvo.best_ask_btc_per_eh_day({"best_ask_price_sat": "43152000"}), 0.43152, places=9)

    def test_orderbook_fallback_uses_lowest_ask(self) -> None:
        book = {"asks": [{"price_sat": "43313000"}, {"price_sat": "43095000"}, {"price_sat": "bad"}]}
        self.assertAlmostEqual(rvo.best_ask_btc_per_eh_day({}, book), 0.43095, places=9)

    def test_missing_or_garbage_gives_none(self) -> None:
        self.assertIsNone(rvo.best_ask_btc_per_eh_day(None))
        self.assertIsNone(rvo.best_ask_btc_per_eh_day({"best_ask_price_sat": ""}))
        self.assertIsNone(rvo.best_ask_btc_per_eh_day({"best_ask_price_sat": "0"}))
        self.assertIsNone(rvo.best_ask_btc_per_eh_day({"best_ask_price_sat": "nan"}))
        self.assertIsNone(rvo.best_ask_btc_per_eh_day({}, {"asks": []}))


class TestConfigSources(unittest.TestCase):
    def test_committed_inputs_match_corex_invoices_and_spec(self) -> None:
        cfg = load_signal_config()
        self.assertAlmostEqual(cfg["power_rate_usd_kWh"], 0.085)
        self.assertEqual(cfg["payback_horizon_days"], 540)
        ref = cfg["rent_vs_own"]["reference_machine"]
        self.assertEqual(ref["name"], "Bitdeer A3 Pro")
        self.assertEqual((ref["price_usd"], ref["TH"], ref["W"]), (10900, 660, 8250))
        fleet = cfg["fleet"]
        self.assertEqual((fleet["count"], fleet["TH_each"], fleet["W_each"]), (2, 195, 3420))

    def test_every_new_input_block_names_a_source_and_date(self) -> None:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        self.assertIn("CoreX", raw["fleet"]["_source"])
        self.assertIn("2026-12-09", raw["fleet"]["_source"])
        self.assertIn("CoreX", raw["rent_vs_own"]["reference_machine"]["_source"])
        self.assertIn("6/12", raw["rent_vs_own"]["reference_machine"]["_source"] + raw["notes"]["rent_vs_own"])
        self.assertIn("CoreX", raw["notes"]["power_rate_usd_kWh"])
        self.assertIn("2026-07-01", raw["notes"]["power_rate_usd_kWh"])

    def test_default_payload_matches_spec_reference_numbers(self) -> None:
        p = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=0.434, btc_usd=50_000)
        self.assertEqual(p["verdict"], "RENT")
        self.assertAlmostEqual(p["own_usd_per_ph_day"], 56.08, places=2)
        self.assertAlmostEqual(p["own_capex_usd_per_ph_day"], 30.58, places=2)
        self.assertAlmostEqual(p["own_power_usd_per_ph_day"], 25.50, places=2)
        self.assertAlmostEqual(p["rent_usd_per_ph_day"], 21.7, places=6)
        self.assertEqual(p["label"], "signal only")
        self.assertTrue(p["signal_only"])
        _assert_clean(self, p)

    def test_no_buy_hooks_in_module(self) -> None:
        src = Path(rvo.__file__).read_text(encoding="utf-8").lower()
        for needle in ("post(", "urlopen(", "place_bid", "/bids", "authorization"):
            self.assertNotIn(needle, src, needle)


class TestBuildPayload(unittest.TestCase):
    def test_own_wins_when_rent_is_higher(self) -> None:
        p = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=1.5, btc_usd=50_000)  # $75/PH/day
        self.assertEqual(p["verdict"], "OWN")
        self.assertTrue(p["ok"])

    def test_missing_rent_is_unavailable_not_nan(self) -> None:
        p = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=None, btc_usd=50_000, errors=["braiins stats: HTTP 503"])
        self.assertFalse(p["ok"])
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["verdict"])
        self.assertIsNone(p["rent_usd_per_ph_day"])
        # Own never needs the network.
        self.assertAlmostEqual(p["own_usd_per_ph_day"], 56.08, places=2)
        self.assertIn("HTTP 503", p["error"])
        _assert_clean(self, p)

    def test_missing_config_inputs_are_unavailable(self) -> None:
        cfg = {"power_rate_usd_kWh": 0.085, "payback_horizon_days": 540}
        p = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=0.43, btc_usd=50_000, config=cfg)
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["own_usd_per_ph_day"])
        self.assertIsNone(p["verdict"])
        _assert_clean(self, p)

    def test_nan_and_inf_inputs_never_leak(self) -> None:
        p = rvo.build_rent_vs_own(best_ask_btc_per_eh_day=float("nan"), btc_usd=float("inf"))
        self.assertEqual(p["status"], "unavailable")
        for v in p.values():
            if isinstance(v, float):
                self.assertTrue(math.isfinite(v))
        _assert_clean(self, p)


class TestFetchFailurePath(unittest.TestCase):
    def setUp(self) -> None:
        rvo.clear_cache()

    def tearDown(self) -> None:
        rvo.clear_cache()

    def test_happy_path(self) -> None:
        get = _fake_get_json(
            stats={"best_ask_price_sat": "43152000"},
            prices={"USD": 50_000},
        )
        p = rvo.rent_vs_own_live(get_json=get, use_cache=False)
        self.assertEqual(p["verdict"], "RENT")
        self.assertAlmostEqual(p["rent_usd_per_ph_day"], 0.43152 * 50_000 / 1000, places=9)
        self.assertAlmostEqual(p["best_ask_btc_per_eh_day"], 0.43152, places=9)
        self.assertEqual(p["btc_usd"], 50_000)
        _assert_clean(self, p)

    def test_braiins_http_error_is_unavailable(self) -> None:
        get = _fake_get_json(
            prices={"USD": 50_000},
            errs={rvo.BRAIINS_STATS_URL: "HTTP 503: down", rvo.BRAIINS_ORDERBOOK_URL: "HTTP 503: down"},
        )
        p = rvo.rent_vs_own_live(get_json=get, use_cache=False)
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["verdict"])
        self.assertIsNone(p["rent_usd_per_ph_day"])
        self.assertIn("braiins", p["error"])
        self.assertAlmostEqual(p["own_usd_per_ph_day"], 56.08, places=2)
        _assert_clean(self, p)

    def test_stats_fail_but_orderbook_works(self) -> None:
        get = _fake_get_json(
            book={"asks": [{"price_sat": "43095000"}]},
            prices={"USD": 50_000},
            errs={rvo.BRAIINS_STATS_URL: "request timed out"},
        )
        p = rvo.rent_vs_own_live(get_json=get, use_cache=False)
        self.assertEqual(p["verdict"], "RENT")
        self.assertAlmostEqual(p["best_ask_btc_per_eh_day"], 0.43095, places=9)

    def test_btc_price_failure_is_unavailable(self) -> None:
        get = _fake_get_json(
            stats={"best_ask_price_sat": "43152000"},
            errs={PRICES_URL: "URL error: boom"},
        )
        p = rvo.rent_vs_own_live(get_json=get, use_cache=False)
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["rent_usd_per_ph_day"])
        self.assertIn("btc price", p["error"])
        _assert_clean(self, p)

    def test_garbage_json_is_unavailable(self) -> None:
        get = _fake_get_json(stats={"best_ask_price_sat": "NaN"}, book={"asks": [{"price_sat": None}]}, prices={"USD": "x"})
        p = rvo.rent_vs_own_live(get_json=get, use_cache=False)
        self.assertEqual(p["status"], "unavailable")
        _assert_clean(self, p)

    def test_exception_in_fetcher_does_not_crash(self) -> None:
        def boom(url, timeout):
            raise RuntimeError("socket exploded")

        p = rvo.rent_vs_own_live(get_json=boom, use_cache=False)
        self.assertEqual(p["status"], "unavailable")
        self.assertIsNone(p["verdict"])
        self.assertTrue(p["signal_only"])
        _assert_clean(self, p)

    def test_result_is_cached_within_ttl(self) -> None:
        calls = []

        def get(url, timeout):
            calls.append(url)
            if url == rvo.BRAIINS_STATS_URL:
                return {"best_ask_price_sat": "43152000"}, None
            return {"USD": 50_000}, None

        t = [100.0]
        first = rvo.rent_vs_own_live(get_json=get, now=lambda: t[0])
        n = len(calls)
        again = rvo.rent_vs_own_live(get_json=get, now=lambda: t[0] + 30)
        self.assertEqual(len(calls), n)
        self.assertIs(first, again)
        t[0] += 61
        rvo.rent_vs_own_live(get_json=get, now=lambda: t[0])
        self.assertGreater(len(calls), n)


if __name__ == "__main__":
    unittest.main()
