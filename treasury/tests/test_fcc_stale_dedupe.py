"""Regression: the X Money Plaid warning must appear once in stale details."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury.policy import assess_data_quality  # noqa: E402


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _snapshot(now: datetime, *, plaid: bool = True, offline: bool = True) -> dict:
    fresh = _iso(now - timedelta(minutes=30))
    snap = {
        "coinbase": {"source": "live", "as_of": fresh, "liquid_usdc": 500.0},
        "robinhood": {"source": "live", "as_of": fresh},
        "one_card": {"source": "ynab", "as_of": fresh},
        "rh_checking": {"source": "ynab", "as_of": fresh},
        "x_money": {"source": "ynab", "as_of": fresh, "cash": 200.0},
        "expenses": {"source": "google_sheets", "as_of": fresh},
    }
    if plaid:
        snap["plaid_x_money"] = {
            "source": "plaid",
            "ok": not offline,
            "stale": offline,
            "as_of": fresh,
            "stale_reason": "Plaid X Money was not fetched on this offline run" if offline else "",
            "accounts": [
                {"slot": s, "available": None, "current": None}
                for s in ("main", "collateral", "utilities", "auto_fleet")
            ],
        }
    return snap


class TestXMoneyPlaidStaleDedupe(unittest.TestCase):
    def test_offline_plaid_pockets_listed_once(self):
        now = datetime.now(timezone.utc)
        dq = assess_data_quality(_snapshot(now), ltv=0.0)
        stale = dq["stale_details"]
        labels = [d["label"] for d in stale]
        ids = [d["id"] for d in stale]

        # The exact duplicate Chris saw on mobile.
        self.assertEqual(labels.count("X Money (Plaid pockets)"), 1, labels)
        self.assertNotIn("X Money (4 Plaid pockets)", labels)
        self.assertNotIn("plaid_x_money", ids)
        self.assertEqual(len(ids), len(set(ids)), ids)
        xm_like = [d for d in stale if "X Money" in str(d["label"]) and "Plaid" in str(d["label"])]
        self.assertEqual(len(xm_like), 1, labels)
        self.assertIn("not fetched", xm_like[0]["reason"])

        # source_details carries the canonical x_money entry only once too.
        src_ids = [d["id"] for d in dq["source_details"]]
        self.assertEqual(src_ids.count("x_money"), 1)
        self.assertNotIn("plaid_x_money", src_ids)

        # The feed-health table row stays (additive), and counts are unchanged.
        rows = {r["id"]: r for r in dq["feed_health"]}
        self.assertIn("plaid_x_money", rows)
        self.assertTrue(rows["plaid_x_money"]["stale"])
        self.assertIn("detail", rows["plaid_x_money"])
        self.assertEqual(dq["fresh_sources_count"], 5)
        self.assertEqual(dq["stale_sources_count"], 1)
        self.assertEqual(dq["total_sources_count"], 6)

    def test_fresh_plaid_pockets_have_no_stale_details(self):
        now = datetime.now(timezone.utc)
        dq = assess_data_quality(_snapshot(now, offline=False), ltv=0.0)
        self.assertEqual(dq["stale_details"], [])
        self.assertEqual(dq["fresh_sources_count"], 6)
        self.assertNotIn("plaid_x_money", [d["id"] for d in dq["source_details"]])

    def test_without_plaid_block_ynab_x_money_unchanged(self):
        now = datetime.now(timezone.utc)
        snap = _snapshot(now, plaid=False)
        snap["x_money"]["as_of"] = _iso(now - timedelta(days=2))
        dq = assess_data_quality(snap, ltv=0.0)
        ids = [d["id"] for d in dq["stale_details"]]
        self.assertEqual(ids, ["x_money"])
        self.assertIn("YNAB", dq["stale_details"][0]["label"])


if __name__ == "__main__":
    unittest.main()
