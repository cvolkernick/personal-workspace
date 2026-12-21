"""Tests for FCC P1/P2 guardrails (#1481): never-clobber, 4 X Money pockets, ring-fencing, honest completeness_score, P2 cockpit."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.cash_streams import OTHER_INCOME_BAND
from treasury.fcc_guardrails import (
    adapt_coinbase_balances,
    adapt_snapshot_v2,
    adapt_x_money_pockets,
    compute_ring_fenced_liquidity,
    guard_snapshot_merge,
    is_excluded_payee,
    is_nicole,
    is_santander,
    load_blocked_write_log,
    safe_write_snapshot,
    sanitize_loan_label,
)
from treasury.policy import assess_data_quality, evaluate_treasury
from treasury.runway import build_short_term_cockpit
from treasury.x_money_glance import shape_plaid_x_money


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class TestNeverClobber(unittest.TestCase):
    def test_blocks_stale_empty_and_null_clobber_and_logs(self):
        with tempfile.TemporaryDirectory() as td:
            snap_path = Path(td) / "coinbase_latest.json"
            log_path = Path(td) / "blocked_writes.json"
            t_fresh = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
            t_stale = t_fresh - timedelta(hours=12)

            live = {"source": "live", "as_of": _iso(t_fresh), "liquid_usdc": 1200.50}
            ok, reason = safe_write_snapshot(snap_path, live, writer="coinbase", log_path=log_path)
            self.assertTrue(ok)
            self.assertIsNone(reason)

            # 1. Older timestamp blocked
            older = {"source": "live", "as_of": _iso(t_stale), "liquid_usdc": 10.0}
            ok2, r2 = safe_write_snapshot(snap_path, older, writer="solana-refresh", log_path=log_path)
            self.assertFalse(ok2)
            self.assertIn("stale", r2 or "")

            # 2. Empty/degraded overwrite blocked
            empty = {"source": "empty", "as_of": _iso(t_fresh + timedelta(minutes=5)), "liquid_usdc": None}
            ok3, r3 = safe_write_snapshot(snap_path, empty, writer="run_treasury --offline", log_path=log_path)
            self.assertFalse(ok3)
            self.assertIn("degraded", r3 or "")

            # 3. Partial writer null-clobbering live numeric mark blocked
            null_clobber = {"source": "live", "as_of": _iso(t_fresh), "liquid_usdc": None, "live_error": "timeout"}
            ok4, r4 = safe_write_snapshot(snap_path, null_clobber, writer="/api/coach", log_path=log_path)
            self.assertFalse(ok4)
            self.assertIn("null-clobber", r4 or "")

            # Disk file remains untouched with live value
            on_disk = json.loads(snap_path.read_text(encoding="utf-8"))
            self.assertAlmostEqual(on_disk["liquid_usdc"], 1200.50)

            # Blocked writes were recorded
            entries = load_blocked_write_log(log_path)
            self.assertEqual(len(entries), 3)
            self.assertEqual([e["writer"] for e in entries], ["solana-refresh", "run_treasury --offline", "/api/coach"])

            # 4. Strictly newer healthy payload succeeds atomically
            newer = {"source": "live", "as_of": _iso(t_fresh + timedelta(minutes=10)), "liquid_usdc": 1250.00}
            ok5, _ = safe_write_snapshot(snap_path, newer, writer="coinbase", log_path=log_path)
            self.assertTrue(ok5)
            self.assertAlmostEqual(json.loads(snap_path.read_text(encoding="utf-8"))["liquid_usdc"], 1250.00)

    def test_guard_snapshot_merge_preserves_fresher_sources(self):
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "blocked_writes.json"
            t_fresh = _iso(datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc))
            t_old = _iso(datetime(2026, 9, 14, 9, 0, tzinfo=timezone.utc))
            existing = {
                "snapshot": {
                    "coinbase": {"source": "live", "as_of": t_fresh, "liquid_usdc": 950.0},
                    "expenses": {"source": "google_sheets", "as_of": t_fresh, "summary": {}},
                }
            }
            incoming = {
                "coinbase": {"source": "live", "as_of": t_old, "liquid_usdc": 100.0},
                "expenses": {"source": "empty", "as_of": None, "live_error": "offline"},
            }
            merged, blocked = guard_snapshot_merge(existing, incoming, writer="run_treasury --offline", log_path=log_path)
            self.assertEqual(merged["coinbase"]["liquid_usdc"], 950.0)
            self.assertEqual(merged["expenses"]["source"], "google_sheets")
            self.assertEqual(len(blocked), 2)


class TestXMoneyPocketsAndRingFencing(unittest.TestCase):
    def test_four_pockets_avail_and_pending_never_blended_and_legacy_compatible(self):
        pins = [
            {"slot": "main", "label": "X Money Main", "account_id": "id-main"},
            {"slot": "auto_fleet", "label": "X Money Auto Fleet", "account_id": "id-fleet"},
            {"slot": "collateral", "label": "X Money Collateral", "account_id": "id-assets"},
            {"slot": "utilities", "label": "X Money Utilities", "account_id": "id-util"},
        ]
        payload = {
            "accounts": [
                {"account_id": "id-main", "name": "Main", "balances": {"current": 400.0, "available": 325.50}},
                {"account_id": "id-assets", "name": "Assets", "balances": {"current": 1000.0, "available": 950.0}},
                {"account_id": "id-util", "name": "Utilities", "balances": {"current": 220.0, "available": 220.0}},
                {"account_id": "id-fleet", "name": "Auto Fleet", "balances": {"current": 5000.0, "available": 4800.0}},
            ],
            "item": {"item_id": "it"},
        }
        now = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
        plaid = shape_plaid_x_money(payload, pins, now=now)
        self.assertTrue(plaid["ok"])
        by_slot = {a["slot"]: a for a in plaid["accounts"]}
        self.assertAlmostEqual(by_slot["main"]["available"], 325.50)
        self.assertAlmostEqual(by_slot["main"]["pending_debits"], 74.50)
        self.assertEqual(by_slot["collateral"]["display_label"], "X Money Assets (3326)")
        self.assertEqual(by_slot["collateral"]["canonical_slot"], "assets")
        self.assertTrue(by_slot["auto_fleet"]["ring_fenced"])

        # Schema adapter preserves legacy fields and computes ring-fencing
        legacy_snap = {
            "plaid_x_money": plaid,
            "x_money": {"source": "ynab", "cash": 400.0},
            "one_card": {"source": "ynab", "card_balance": 100.0},
            "expenses": {"source": "google_sheets"},
            "coinbase": {"source": "live", "liquid_usdc": 1100.0},
            "coinbase_manual": {"one_card_security_deposit_usdc": 500.0, "collateral_btc_usd": 12000.0},
        }
        v2 = adapt_snapshot_v2(legacy_snap)
        # Legacy fields untouched (rollback-safe)
        self.assertEqual(v2["x_money"]["cash"], 400.0)
        self.assertEqual(v2["one_card"]["card_balance"], 100.0)
        self.assertFalse(v2["x_money_pockets"]["blended"])
        self.assertEqual(len(v2["x_money_pockets"]["pockets"]), 4)

        rf = compute_ring_fenced_liquidity(v2)
        self.assertTrue(rf["auto_fleet_0895_ring_fenced"]["ring_fenced"])
        self.assertFalse(rf["auto_fleet_0895_ring_fenced"]["included_in_personal_cash"])
        self.assertFalse(rf["navy_federal_8680"]["funding_source"])
        # Assets 3326 stopgap = 950 - (315 + 426.66) = 208.34
        self.assertAlmostEqual(rf["assets_3326_stopgap"]["stopgap_cushion_for_main"], 208.34, places=2)
        # Coinbase free USDC excludes $500 One Card collateral + earmarks $900 Thais on 10th
        cb = adapt_coinbase_balances(v2)
        self.assertAlmostEqual(cb["liquid_usdc"], 1100.0)
        self.assertAlmostEqual(cb["one_card_collateral_usdc_excluded"], 500.0)
        self.assertAlmostEqual(cb["free_after_thais_earmark"], 200.0)
        self.assertIn("Thais", cb["earmark_note"])

    def test_honest_completeness_score_penalizes_stale_feeds(self):
        now = datetime.now(timezone.utc)
        fresh_ts = _iso(now - timedelta(minutes=10))
        stale_94d = _iso(now - timedelta(days=94))
        snap = {
            "coinbase": {"source": "live", "as_of": fresh_ts, "liquid_usdc": 500.0},
            "robinhood": {"source": "mcp", "as_of": fresh_ts, "equity_value": 1000.0},
            "one_card": {"source": "ynab", "as_of": stale_94d, "card_balance": 50.0, "card_available_credit": 450.0},
            "rh_checking": {"source": "ynab", "as_of": stale_94d, "cash": 10.0},
            "x_money": {"source": "ynab", "as_of": stale_94d, "cash": 200.0},
            "expenses": {"source": "google_sheets", "as_of": stale_94d},
            "coinbase_manual": {
                "loan_principal_usdc": 0,
                "vault_usdc": 100.0,
                "card_balance": 50.0,
                "card_available_credit": 450.0,
            },
        }
        dq = assess_data_quality(snap, ltv=0.0)
        self.assertEqual(dq["fresh_sources_count"], 2)
        self.assertEqual(dq["stale_sources_count"], 4)
        self.assertLess(dq["completeness_score"], 0.70)
        self.assertEqual(dq["status"], "red")

        ev = evaluate_treasury(snap)
        self.assertIn("ring_fenced_liquidity", ev)
        self.assertLess(ev["data_quality"]["completeness_score"], 0.70)


class TestExclusionsAndP2Cockpit(unittest.TestCase):
    def test_exclusion_and_loan_label_rules(self):
        self.assertTrue(is_excluded_payee("Wells Fargo Auto")[0])
        self.assertTrue(is_excluded_payee("2020 Tesla Loan")[0])
        self.assertTrue(is_excluded_payee("Affirm Monthly")[0])
        self.assertTrue(is_excluded_payee("January Technologies")[0])
        self.assertFalse(is_excluded_payee("Banfield Pet Hospital")[0])
        self.assertTrue(is_santander("Santander Consumer USA"))
        self.assertTrue(is_nicole("Nicole USDC Transfer"))
        cleaned = sanitize_loan_label("GM Financial - Past Due $420, 12 days past due, late fee $25")
        self.assertEqual(cleaned, "GM Financial loan payment")
        self.assertNotIn("past due", cleaned.lower())
        self.assertNotIn("fee", cleaned.lower())
        # Cash Streams never uses pooled "Other" label
        self.assertEqual(OTHER_INCOME_BAND["label"], "Unidentified credits")

    def test_p2_cockpit_prior_month_cross_check_and_ring_fencing(self):
        today = date(2026, 12, 21)
        txs = [
            {"date": "2026-11-23", "payee_name": "Banfield Pet Hospital", "amount": -84350, "account_id": "a-main"},
            {"date": "2026-11-24", "payee_name": "Coinbase One", "amount": -29990, "account_id": "a-main"},
            {"date": "2026-11-25", "payee_name": "Wells Fargo Auto 2020 Tesla", "amount": -650000, "account_id": "a-main"},
            {"date": "2026-11-25", "payee_name": "Affirm", "amount": -95000, "account_id": "a-main"},
            {"date": "2026-11-26", "payee_name": "Nicole", "amount": -70000, "account_id": "a-main"},
            {"date": "2026-11-26", "payee_name": "Santander Consumer Past Due $100", "amount": -80000, "account_id": "a-assets"},
            {"date": "2026-11-27", "payee_name": "Wheelbase Pro", "amount": -300000, "account_id": "a-fleet"},
            {"date": "2026-11-28", "payee_name": "FGUA Utility", "amount": -75000, "account_id": "a-util"},
        ]
        accounts = [
            {"id": "a-main", "name": "X Money Main 2201"},
            {"id": "a-assets", "name": "X Money Assets 3326"},
            {"id": "a-util", "name": "X Money Utilities 4867"},
            {"id": "a-fleet", "name": "X Money Auto Fleet 0895"},
        ]
        snap = {
            "plaid_x_money": {
                "source": "plaid",
                "ok": True,
                "stale": False,
                "as_of": "2026-12-21T09:00:00Z",
                "accounts": [
                    {"slot": "main", "label": "X Money Main", "current": 250.0, "available": 200.0},
                    {"slot": "collateral", "label": "X Money Collateral", "current": 900.0, "available": 900.0},
                    {"slot": "utilities", "label": "X Money Utilities", "current": 150.0, "available": 150.0},
                    {"slot": "auto_fleet", "label": "X Money Auto Fleet", "current": 2000.0, "available": 1900.0},
                ],
            },
            "coinbase": {"source": "live", "liquid_usdc": 1000.0},
        }
        cockpit = build_short_term_cockpit(
            today=today,
            transactions=txs,
            scheduled=[],  # YNAB 0 scheduled
            bill_events=[],  # Stale expense sheet
            accounts=accounts,
            snapshot=snap,
            sheet_state={"usable": False},
            ynab_stale=False,
            window_days=14,
        )
        self.assertTrue(cockpit["ynab_scheduled_zero"])
        self.assertTrue(cockpit["expense_sheet_stale"])
        self.assertLess(cockpit["completeness_score"], 1.0)

        payees = [b["payee"] for b in cockpit["upcoming_bills_14d"]]
        self.assertIn("Banfield Pet Hospital", payees)
        self.assertIn("Coinbase One", payees)
        self.assertIn("Wheelbase Pro", payees)
        self.assertIn("FGUA Utility", payees)
        self.assertIn("Santander loan payment", payees)
        # Excluded items never appear
        for p in payees:
            self.assertNotIn("wells fargo", p.lower())
            self.assertNotIn("affirm", p.lower())
            self.assertNotIn("nicole", p.lower())
            self.assertNotIn("past due", p.lower())

        sant_row = [b for b in cockpit["upcoming_bills_14d"] if "Santander" in b["payee"]][0]
        self.assertFalse(sant_row["auto_debit"])
        self.assertEqual(sant_row["payment_mode"], "manual_weekly_monday")

        # Auto Fleet ring-fenced, never pooled into Main
        by_slot = {a["slot"]: a for a in cockpit["accounts"]}
        self.assertTrue(by_slot["auto_fleet"]["ring_fenced"])
        self.assertAlmostEqual(by_slot["main"]["bills_14d"], 114.34, places=2)
        self.assertAlmostEqual(by_slot["auto_fleet"]["bills_14d"], 300.0, places=2)


if __name__ == "__main__":
    unittest.main()

