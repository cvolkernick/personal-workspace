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

REAL_WEEKLY = (
    "weekly_gig_actuals_2026-11-09_to_11-15.json",
    "weekly_gig_actuals_2026-12-07_to_12-13.json",
    "weekly_gig_actuals_2026-12-21_to_12-27.json",
    "weekly_gig_actuals_2027-01-04_to_2027-01-10.json",
)


def _copy_producer(dest: Path, *, instacart: bool = False, uber: bool = False, legacy_weekly: bool = False) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "gig_daily_avg.json", dest / "gig_daily_avg.json")
    weekly_names = (
        (
            "weekly_gig_actuals_2026-12-07.json",
            "weekly_gig_actuals_2026-12-21.json",
            "weekly_gig_actuals_2027-01-04.json",
        )
        if legacy_weekly
        else REAL_WEEKLY
    )
    for name in weekly_names:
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
        self.assertEqual(avg["instacart"], 13.06)

    def test_zero_instacart_stays_zero(self):
        _copy_producer(self.data, instacart=True)
        body = gig_loader.get_gig_daily("2027-01-05", "2027-01-05")
        self.assertEqual(body["rows"][0]["instacart"], 0.0)
        self.assertTrue(body["has_instacart_column"])

    def test_get_gig_average_from_producer_json(self):
        body = gig_loader.get_gig_average()
        fixture = json.loads((FIX / "gig_daily_avg.json").read_text())
        self.assertEqual(body["avg"], fixture["avg_28d"])
        self.assertEqual(body["lyft"], 39.79)
        self.assertEqual(body["grubhub"], 44.54)
        self.assertEqual(body["instacart"], 13.06)
        self.assertIsNone(body["uber"])
        self.assertEqual(body["as_of"], "2027-01-02T07:58:09-05:00")
        self.assertEqual(body["target"], 150)
        self.assertEqual(body["window_start"], "2026-12-06")
        self.assertEqual(body["window_end"], "2027-01-02")
        self.assertEqual(body["avg_7d"], 148.5)
        self.assertEqual(body["avg_90d"], 132.4)
        self.assertEqual(body["source"], "gig_daily_avg.json")
        self.assertEqual(body["window_days"], 28)
        # CSV means would not match the producer JSON.
        self.assertNotEqual(body["lyft"], 41.26)
        self.assertNotEqual(body["grubhub"], 46.19)
        self.assertNotEqual(body["instacart"], 13.54)

    def test_uber_avg_only_when_key_exists(self):
        path = self.data / "gig_daily_avg.json"
        payload = json.loads(path.read_text())
        payload["uber_28d_avg"] = 8.25
        path.write_text(json.dumps(payload), encoding="utf-8")
        body = gig_loader.get_gig_average(28)
        self.assertEqual(body["uber"], 8.25)

    def test_average_falls_back_to_csv_only_when_json_missing(self):
        (self.data / "gig_daily_avg.json").unlink()
        body = gig_loader.get_gig_average(28)
        self.assertEqual(body["source"], "computed_from_csv")
        self.assertIsNotNone(body["avg"])
        self.assertIsNone(body["uber"])
        self.assertIsNone(body["instacart"])

    def test_get_gig_week_short_and_full_filenames(self):
        short = gig_loader.get_gig_week("2026-12-21")
        self.assertEqual(short["total"], 110.47)
        self.assertEqual(short["combined"], 110.47)
        self.assertEqual(short["week_start"], "2026-12-21")
        self.assertEqual(short["week_end"], "2026-12-27")
        self.assertEqual(short["as_of"], "2026-12-28T07:58:09-05:00")
        self.assertEqual(short["boundary"], "X Money settle time in ET")
        self.assertEqual(short["source_file"], "weekly_gig_actuals_2026-12-21_to_12-27.json")
        self.assertEqual(short["lyft"], 55.20)
        full = gig_loader.get_gig_week("2027-01-04")
        self.assertEqual(full["total"], 1060.00)
        self.assertEqual(full["source_file"], "weekly_gig_actuals_2027-01-04_to_2027-01-10.json")
        self.assertEqual(full["week_end"], "2027-01-10")
        dict_week = gig_loader.get_gig_week("2026-11-09")
        self.assertEqual(dict_week["total"], 430.30)
        self.assertEqual(dict_week["lyft"], 210.10)
        self.assertEqual(dict_week["grubhub"], 180.20)
        self.assertEqual(dict_week["instacart"], 40.00)
        self.assertEqual(dict_week["doordash"], 0.0)
        self.assertEqual(dict_week["source_file"], "weekly_gig_actuals_2026-11-09_to_11-15.json")

    def test_legacy_weekly_filename_still_reads(self):
        for path in self.data.glob("weekly_gig_actuals_*.json"):
            path.unlink()
        _copy_producer(self.data, legacy_weekly=True)
        body = gig_loader.get_gig_week("2027-01-04")
        self.assertEqual(body["total"], 1060.00)
        missed = gig_loader.get_gig_week("2026-12-21")
        self.assertEqual(missed["total"], 110.47)

    def test_in_progress_week_falls_back_to_daily_csv(self):
        body = gig_loader.get_gig_week("2026-12-28")
        self.assertEqual(body["source"], "daily_csv")
        self.assertEqual(body["total"], 142.00)
        self.assertEqual(body["days_covered"], 1)
        self.assertEqual(body["week_start"], "2026-12-28")

    def test_filename_parser_short_and_full_end(self):
        start, end = gig_loader.parse_weekly_filename("weekly_gig_actuals_2026-12-21_to_12-27.json")
        self.assertEqual(start.isoformat(), "2026-12-21")
        self.assertEqual(end.isoformat(), "2026-12-27")
        start, end = gig_loader.parse_weekly_filename("weekly_gig_actuals_2026-11-09_to_11-15.json")
        self.assertEqual(start.isoformat(), "2026-11-09")
        self.assertEqual(end.isoformat(), "2026-11-15")
        start, end = gig_loader.parse_weekly_filename("weekly_gig_actuals_2027-01-04_to_2027-01-10.json")
        self.assertEqual(end.isoformat(), "2027-01-10")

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
        self.assertEqual(avg["lyft"], 39.79)
        self.assertEqual(avg["as_of"], "2027-01-02T07:58:09-05:00")
        self.assertEqual(week["total"], 1060.00)
        self.assertEqual(week["boundary"], "X Money settle time in ET")
        self.assertEqual(week["days_covered"], 2)


if __name__ == "__main__":
    unittest.main()
