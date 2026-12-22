"""Regression: X Money · Assets (3326, renamed from Collateral 2026-12-15) must
appear in the FCC Cash tab "Cash accounts" card without double-counting.

Live cause (Pi treasury_latest 2026-12-21 23:43 ET): YNAB still names the pocket
"Collateral – 3326" and its balance is $0.00, and the pie card dropped every
slice <= $0, so the account vanished from the card and chart legend. Latent
cause: treasury/ynab_sync.pick_x_money_spaces matched the configured legacy
space name "Collateral", so a YNAB rename to "Assets – 3326" would drop the
pocket from x_money.spaces entirely.

These tests execute the real cashAllocationPools()/pieCard() JS from index.html.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "financial-command" / "index.html"

NODE_HARNESS = r"""
const fs = require("fs");
const html = fs.readFileSync(process.argv[1], "utf8");
function extractFn(marker) {
  const start = html.indexOf(marker);
  if (start < 0) throw new Error("missing " + marker);
  let i = html.indexOf("{", start + marker.length - 1);
  let depth = 0;
  for (let j = i; j < html.length; j++) {
    if (html[j] === "{") depth++;
    else if (html[j] === "}") { depth--; if (depth === 0) return html.slice(start, j + 1); }
  }
  throw new Error("unclosed " + marker);
}
const src = [
  extractFn("function f(x"),
  extractFn("function money(n)"),
  extractFn("function escapeHtml(s)"),
  html.slice(html.indexOf("const PIE_COLORS = ["), html.indexOf("const pieSVG = (slices)")),
  extractFn("const pieSVG = (slices) =>"),
  extractFn("const pieCard = (title, positions, ramp, opts) =>"),
  extractFn("const cashAllocationPools = () =>"),
].join("\n");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const run = new Function("snap", "ev", "xm", "inp", "rhc",
  src + "\nconst pools = cashAllocationPools();\n" +
  "return { pools, cash: pieCard('Cash accounts', pools.cashPools, null, { breakdown: true, zeroRows: pools.cashZeroRows || [] })," +
  " all: pieCard('Capital allocation', pools.allPools, null, { breakdown: true })," +
  " crypto: pieCard('Crypto & deposits', pools.cryptoPools, null, { breakdown: true }) };");
const out = run({}, { inputs: input.inp }, input.xm, input.inp, input.rhc || {});
process.stdout.write(JSON.stringify(out));
"""


def _rows(card_html: str) -> list[tuple[str, str, str]]:
    import re

    body = card_html.split("<tbody>", 1)[1].split("</tbody>", 1)[0] if "<tbody>" in card_html else ""
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", body):
        cells = [re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td>(.*?)</td>", tr)]
        rows.append(tuple(cells))
    return rows


# Live Pi payload shape, 2026-12-21 23:43 ET.
LIVE_INP = {
    "liquid_usdc": 248.55948261199342,
    "vault_usdc": 100.0,
    "card_security_deposit_usdc": 500.0,
    "rh_checking_cash": 0.0,
    "x_money_cash": 734.08,
}
LIVE_XM = {
    "account_name": "Main – 2201",
    "main_cash": 124.97,
    "cash": 734.08,
    "spaces": [
        {"account_id": "af", "account_name": "Auto Fleet – 0895", "last4": "0895", "cash": 569.01},
        {"account_id": "as", "account_name": "Collateral – 3326", "last4": "3326", "cash": 0.0},
        {"account_id": "ut", "account_name": "Utilities – 4867", "last4": "4867", "cash": 40.1},
    ],
}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestCashAccountsAssets3326(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harness = NODE_HARNESS

    def run_js(self, inp, xm, rhc=None):
        proc = subprocess.run(
            ["node", "-e", self.harness, str(INDEX)],
            input=json.dumps({"inp": inp, "xm": xm, "rhc": rhc or {}}),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_live_zero_balance_assets_listed_as_assets_total_unchanged(self):
        out = self.run_js(LIVE_INP, LIVE_XM)
        rows = _rows(out["cash"])
        labels = [r[0] for r in rows]
        self.assertIn("X Money · Assets", labels)
        self.assertNotIn("X Money · Collateral", labels)
        assets = [r for r in rows if r[0] == "X Money · Assets"]
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0][1], "$0.00")
        self.assertEqual(assets[0][2], "0.0%")
        total = [r for r in rows if r[0] == "Total"][0]
        self.assertEqual(total[1], "$982.64")
        pct = {r[0]: r[2] for r in rows}
        self.assertEqual(pct["X Money · Auto Fleet"], "57.9%")
        self.assertEqual(pct["Idle spot USDC"], "25.3%")
        self.assertEqual(pct["X Money · Main"], "12.7%")
        self.assertEqual(pct["X Money · Utilities"], "4.1%")
        # Zero pocket is not drawn as a pie slice / legend entry.
        self.assertNotIn("X Money · Assets", out["cash"].split("<tbody>")[0])

    def test_positive_assets_under_new_name_counted_once(self):
        xm = json.loads(json.dumps(LIVE_XM))
        xm["spaces"][1] = {"account_id": "as", "account_name": "Assets – 3326", "last4": "3326", "cash": 150.0}
        out = self.run_js(LIVE_INP, xm)
        rows = _rows(out["cash"])
        labels = [r[0] for r in rows]
        self.assertEqual(labels.count("X Money · Assets"), 1)
        self.assertNotIn("X Money · Collateral", labels)
        self.assertEqual([r for r in rows if r[0] == "Total"][0][1], "$1,132.64")
        for card in ("cash", "all"):
            self.assertEqual(out[card].count("X Money · Assets"), out[card].count("X Money · Assets"))
        all_labels = [r[0] for r in _rows(out["all"])]
        self.assertEqual(all_labels.count("X Money · Assets"), 1)
        self.assertEqual([r for r in _rows(out["all"]) if r[0] == "Total"][0][1], "$1,732.64")

    def test_legacy_collateral_name_positive_relabelled_assets(self):
        xm = json.loads(json.dumps(LIVE_XM))
        xm["spaces"][1]["cash"] = 483.78
        out = self.run_js(LIVE_INP, xm)
        labels = [r[0] for r in _rows(out["cash"])]
        self.assertEqual(labels.count("X Money · Assets"), 1)
        self.assertNotIn("X Money · Collateral", labels)

    def test_duplicate_collateral_and_assets_entries_not_double_counted(self):
        xm = json.loads(json.dumps(LIVE_XM))
        xm["spaces"][1]["cash"] = 200.0
        xm["spaces"].append({"account_name": "Assets 3326", "cash": 200.0})
        out = self.run_js(LIVE_INP, xm)
        rows = _rows(out["cash"])
        self.assertEqual([r[0] for r in rows].count("X Money · Assets"), 1)
        self.assertEqual([r for r in rows if r[0] == "Total"][0][1], "$1,182.64")
        all_rows = _rows(out["all"])
        self.assertEqual([r[0] for r in all_rows].count("X Money · Assets"), 1)

    def test_assets_never_lands_in_crypto_or_hy_ltv_buffer(self):
        xm = json.loads(json.dumps(LIVE_XM))
        xm["spaces"][1]["cash"] = 100.0
        out = self.run_js(LIVE_INP, xm)
        crypto = {r[0]: r[1] for r in _rows(out["crypto"])}
        self.assertEqual(crypto["HY LTV Buffer"], "$100.00")
        self.assertNotIn("X Money · Assets", crypto)
        self.assertEqual([r for r in _rows(out["crypto"]) if r[0] == "Total"][0][1], "$600.00")


class TestYnabSpaceRenameAssets(unittest.TestCase):
    ACCTS = [
        {"name": "RH Checking – 3646", "type": "checking", "id": "rh"},
        {"name": "Main – 2201", "type": "checking", "id": "main"},
        {"name": "Auto Fleet – 0895", "type": "checking", "id": "af"},
        {"name": "Utilities – 4867", "type": "checking", "id": "util"},
        {"name": "EveryDay Checking – 8680", "type": "checking", "id": "navy"},
    ]

    def pick(self, extra):
        import sys

        sys.path.insert(0, str(ROOT))
        from treasury.ynab_sync import pick_x_money_spaces

        return [
            s["name"]
            for s in pick_x_money_spaces(
                self.ACCTS + extra,
                ["Auto Fleet", "Collateral", "Utilities"],
                exclude_ids={"rh", "main"},
                exclude_last4=["8680"],
            )
        ]

    def test_renamed_assets_space_still_picked_by_legacy_config(self):
        self.assertEqual(
            self.pick([{"name": "Assets – 3326", "type": "checking", "id": "as"}]),
            ["Auto Fleet – 0895", "Assets – 3326", "Utilities – 4867"],
        )

    def test_legacy_collateral_space_still_picked(self):
        self.assertEqual(
            self.pick([{"name": "Collateral – 3326", "type": "checking", "id": "as"}]),
            ["Auto Fleet – 0895", "Collateral – 3326", "Utilities – 4867"],
        )

    def test_last4_only_name_picked_once(self):
        got = self.pick([{"name": "X Money – 3326", "type": "savings", "id": "as"}])
        self.assertEqual(got.count("X Money – 3326"), 1)
        self.assertEqual(len(got), 3)


if __name__ == "__main__":
    unittest.main()
