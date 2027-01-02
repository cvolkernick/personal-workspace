"""Cash Streams MCP: fixture reads, null vs 0, read-only tool list."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
REPO = HERE.parents[1]
FIX = HERE / "tests" / "fixtures"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "resistance-dashboard"))

import gig_loader  # noqa: E402
from rt_dashboard.lifequest_mcp import McpStdioClient  # noqa: E402

MUTATING = (
    "write",
    "set_",
    "create",
    "delete",
    "update",
    "edit",
    "post",
    "put",
    "patch",
    "transfer",
    "pay",
    "send",
    "move",
    "buy",
    "sell",
)


def _copy_producer(dest: Path, *, instacart: bool = False, uber: bool = False) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "gig_daily_avg.json", dest / "gig_daily_avg.json")
    for name in (
        "weekly_gig_actuals_2026-12-07.json",
        "weekly_gig_actuals_2026-12-21.json",
        "weekly_gig_actuals_2027-01-04.json",
    ):
        shutil.copy(FIX / name, dest / name)
    src = FIX / ("gig_earnings_daily_instacart.csv" if instacart else "gig_earnings_daily.csv")
    if uber:
        lines = src.read_text(encoding="utf-8").splitlines()
        header = lines[0].split(",")
        if "uber" not in header:
            header.insert(1, "uber")
        out = [",".join(header)]
        for line in lines[1:]:
            cols = line.split(",")
            cols.insert(1, "12.50")
            out.append(",".join(cols))
        (dest / "gig_earnings_daily.csv").write_text("\n".join(out) + "\n", encoding="utf-8")
    else:
        shutil.copy(src, dest / "gig_earnings_daily.csv")
    return dest


class GigLoaderFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        _copy_producer(self.data)
        self.env = os.environ.copy()
        os.environ["CASH_STREAMS_DATA_DIR"] = str(self.data)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        self.tmp.cleanup()

    def test_get_gig_daily_fixture_rows(self):
        body = gig_loader.get_gig_daily("2027-01-04", "2027-01-06")
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["rows"]), 3)
        first = body["rows"][0]
        self.assertEqual(first["date"], "2027-01-04")
        self.assertEqual(first["lyft"], 80.0)
        self.assertEqual(first["grubhub"], 75.0)
        self.assertEqual(first["total"], 155.0)
        self.assertIsNone(first["uber"])
        self.assertIsNone(first["instacart"])

    def test_missing_source_is_null_not_zero(self):
        body = gig_loader.get_gig_daily("2027-01-04", "2027-01-04")
        row = body["rows"][0]
        self.assertIsNone(row["uber"])
        self.assertIsNone(row["instacart"])
        self.assertNotEqual(row["uber"], 0)
        self.assertNotEqual(row["instacart"], 0)
        avg = gig_loader.get_gig_average(28)
        self.assertIsNone(avg["uber"])
        self.assertIsNone(avg["instacart"])

    def test_zero_instacart_stays_zero(self):
        _copy_producer(self.data, instacart=True)
        body = gig_loader.get_gig_daily("2027-01-05", "2027-01-05")
        self.assertEqual(body["rows"][0]["instacart"], 0.0)
        self.assertTrue(body["has_instacart_column"])

    def test_get_gig_average_from_fixture(self):
        body = gig_loader.get_gig_average()
        fixture = json.loads((FIX / "gig_daily_avg.json").read_text())
        self.assertEqual(body["avg"], fixture["avg_28d"])
        self.assertEqual(body["as_of"], fixture["as_of"])
        self.assertEqual(body["window_days"], 28)
        self.assertIsNotNone(body["lyft"])
        self.assertIsNotNone(body["grubhub"])

    def test_get_gig_week_official_actuals(self):
        body = gig_loader.get_gig_week("2027-01-04")
        self.assertEqual(body["total"], 1060.00)
        self.assertEqual(body["week_start"], "2027-01-04")
        self.assertEqual(body["as_of"], "2027-01-10")
        self.assertGreaterEqual(body["days_covered"] or 0, 1)
        missed = gig_loader.get_gig_week("2026-12-21")
        self.assertEqual(missed["total"], 110.47)

    def test_range_cap_and_bad_dates(self):
        with self.assertRaises(gig_loader.GigDataError):
            gig_loader.get_gig_daily("2026-01-01", "2026-12-31")
        with self.assertRaises(gig_loader.GigDataError):
            gig_loader.get_gig_daily("not-a-date", "2027-01-04")
        with self.assertRaises(gig_loader.GigDataError):
            gig_loader.get_gig_average(0)
        with self.assertRaises(gig_loader.GigDataError):
            gig_loader.get_gig_week("nope")

    def test_loader_does_not_write_files(self):
        before = {p.name: p.read_bytes() for p in self.data.iterdir()}
        gig_loader.get_gig_daily("2027-01-04", "2027-01-06")
        gig_loader.get_gig_average(28)
        gig_loader.get_gig_week("2027-01-04")
        after = {p.name: p.read_bytes() for p in self.data.iterdir()}
        self.assertEqual(before, after)


class CashStreamsMcpServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        _copy_producer(self.data, instacart=True)
        self.env = os.environ.copy()
        self.env["CASH_STREAMS_DATA_DIR"] = str(self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def _client(self):
        cmd = [sys.executable, str(HERE / "server.py")]
        return McpStdioClient(cmd, env=self.env, timeout=10)

    def test_tool_list_is_read_only(self):
        with self._client() as client:
            listed = client.list_tools()
        names = [t.get("name") for t in listed.get("tools") or []]
        self.assertEqual(sorted(names), ["get_gig_average", "get_gig_daily", "get_gig_week"])
        blob = " ".join(names).lower()
        for verb in MUTATING:
            self.assertNotIn(verb, blob)

    def test_server_tools_against_fixtures(self):
        with self._client() as client:
            daily = client.call_tool("get_gig_daily", {"start": "2027-01-04", "end": "2027-01-05"})
            avg = client.call_tool("get_gig_average", {"window_days": 28})
            week = client.call_tool("get_gig_week", {"week_start": "2027-01-04"})
        self.assertEqual(daily["rows"][0]["total"], 155.0)
        self.assertEqual(daily["rows"][0]["instacart"], 25.0)
        self.assertIsNone(daily["rows"][0]["uber"])
        self.assertEqual(avg["avg"], 141.25)
        self.assertEqual(week["total"], 1060.00)
        self.assertEqual(week["days_covered"], 2)


if __name__ == "__main__":
    unittest.main()
