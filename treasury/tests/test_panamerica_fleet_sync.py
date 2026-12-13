"""FCC Auto Fleet tab v1: Panamerica business-financials Pi producer.

Synthetic fixture numbers only. No real owners, guests, plates, VINs,
booking IDs or per-owner balances anywhere in this file.
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from treasury import panamerica_fleet_sync as pfs  # noqa: E402

TOKEN = "synthetic-read-token-0000"


def _view(kind: str, month: str | None = None) -> dict:
    """Synthetic route payload, plus keys the sanitizer must strip."""
    period = {
        "month": {"kind": "month", "label": "Synthetic Month", "month": month, "start": "2026-12-01", "end": "2027-01-01"},
        "ytd": {"kind": "ytd", "label": "2026 year to date", "month": None, "start": "2026-01-01", "end": "2027-01-01"},
        "all": {"kind": "all", "label": "All time", "month": None, "start": None, "end": None},
    }[kind]
    return {
        "period": dict(period, secretNote="drop me"),
        "today": "2026-12-12",
        "summary": {
            "managementFeeCents": 10000,
            "manualRevenueCents": 0,
            "retainedExtrasCents": 2000,
            "renterReimbursementsCents": 3000,
            "grossRevenueCents": 15000,
            "managerPayCents": 4000,
            "operatingExpensesCents": 1000,
            "totalExpensesCents": 5000,
            "netProfitCents": 10000,
            "ownerBalanceCents": 999999,
        },
        "managementFees": {"label": "Mgmt", "months": [{"month": "2026-11", "feeCents": 6000, "ownerName": "X"}, {"month": "2026-12", "feeCents": 4000}]},
        "managerPay": {"label": "Pay", "months": [{"month": "2026-12", "payCents": 4000, "note": "free text"}]},
        "retainedExtras": {"label": "Extras", "months": [{"month": "2026-12", "extrasCents": 2000, "bookingId": "B-1"}]},
        "renterReimbursements": {"label": "Reimb", "months": [{"month": "2026-12", "turoCents": 1000, "wheelbaseCents": 2000, "reimbursementCents": 3000, "plate": "SYN"}]},
        "expenses": [{"name": "free text expense", "amountCents": 1000, "note": "drop"}],
        "revenues": [{"name": "free text revenue", "amountCents": 1}],
        "owners": [{"name": "Owner A", "balanceCents": 12345}],
    }


class _Resp:
    def __init__(self, body: bytes, status: int = 200):
        self._b = body
        self.status = status

    def read(self) -> bytes:
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Opener:
    def __init__(self, fail_on: str | None = None, code: int = 401, body: bytes | None = None):
        self.calls: list = []
        self.fail_on = fail_on
        self.code = code
        self.body = body

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        q = parse_qs(urlparse(req.full_url).query)
        if "month" in q:
            kind, month = "month", q["month"][0]
        else:
            kind, month = q["period"][0], None
        if self.fail_on == kind:
            raise HTTPError(req.full_url, self.code, "nope", hdrs=None, fp=io.BytesIO(b""))
        if self.body is not None:
            return _Resp(self.body)
        return _Resp(json.dumps(_view(kind, month)).encode())


class TestToken(unittest.TestCase):
    def test_env_token_stripped(self):
        self.assertEqual(pfs.load_token({"PANAMERICA_FLEET_READ_TOKEN": "  abc \n"}), "abc")

    def test_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tok"
            p.write_text("  filetok\n")
            self.assertEqual(pfs.load_token({"PANAMERICA_FLEET_TOKEN_FILE": str(p)}), "filetok")

    def test_env_wins_over_file(self):
        self.assertEqual(
            pfs.load_token({"PANAMERICA_FLEET_READ_TOKEN": "envtok", "PANAMERICA_FLEET_TOKEN_FILE": "/nonexistent"}),
            "envtok",
        )

    def test_missing_and_empty(self):
        with self.assertRaises(pfs.FleetSyncError):
            pfs.load_token({})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "tok"
            p.write_text("   \n")
            with self.assertRaises(pfs.FleetSyncError):
                pfs.load_token({"PANAMERICA_FLEET_TOKEN_FILE": str(p)})
        with self.assertRaises(pfs.FleetSyncError):
            pfs.load_token({"PANAMERICA_FLEET_TOKEN_FILE": "/nonexistent/tok"})


class TestConfig(unittest.TestCase):
    def test_api_base_default_and_override(self):
        self.assertEqual(pfs.api_base({}), "https://www.panamericafleet.com")
        self.assertEqual(pfs.api_base({"PANAMERICA_API_BASE": "https://example.test/"}), "https://example.test")
        self.assertEqual(pfs.api_base({"PANAMERICA_API_BASE": "http://127.0.0.1:8788"}), "http://127.0.0.1:8788")

    def test_api_base_rejects_plain_http_remote(self):
        with self.assertRaises(pfs.FleetSyncError):
            pfs.api_base({"PANAMERICA_API_BASE": "http://example.test"})
        with self.assertRaises(pfs.FleetSyncError):
            pfs.api_base({"PANAMERICA_API_BASE": "ftp://example.test"})

    def test_current_month_is_new_york(self):
        # 03:00 UTC Jan 1 is still Dec 31 in New York.
        self.assertEqual(pfs.current_month_ny(datetime(2027, 1, 1, 3, 0, tzinfo=timezone.utc)), "2026-12")
        self.assertEqual(pfs.current_month_ny(datetime(2027, 1, 1, 6, 0, tzinfo=timezone.utc)), "2027-01")


class TestSanitize(unittest.TestCase):
    def test_whitelist_strips_owner_and_free_text(self):
        out = pfs.sanitize_view(_view("month", "2026-12"))
        self.assertEqual(set(out), set(pfs.ALLOWED_TOP_KEYS))
        blob = json.dumps(out)
        for needle in ("expenses", "revenues", "owners", "ownerBalanceCents", "ownerName",
                       "free text", "bookingId", "plate", "secretNote", "Owner A", "note"):
            self.assertNotIn(needle, blob, needle)
        self.assertEqual(out["summary"]["netProfitCents"], 10000)
        self.assertEqual(out["managementFees"]["months"], [{"month": "2026-11", "feeCents": 6000}, {"month": "2026-12", "feeCents": 4000}])
        self.assertEqual(out["retainedExtras"]["months"], [{"month": "2026-12", "extrasCents": 2000}])
        self.assertEqual(
            out["renterReimbursements"]["months"][0],
            {"month": "2026-12", "turoCents": 1000, "wheelbaseCents": 2000, "reimbursementCents": 3000},
        )
        self.assertEqual(out["period"]["month"], "2026-12")

    def test_bad_values_dropped(self):
        v = _view("all")
        v["summary"]["grossRevenueCents"] = "15000"
        v["summary"]["netProfitCents"] = True
        v["managementFees"]["months"].append({"month": "not-a-month", "feeCents": 1})
        v["managementFees"]["months"].append("junk")
        out = pfs.sanitize_view(v)
        self.assertNotIn("grossRevenueCents", out["summary"])
        self.assertNotIn("netProfitCents", out["summary"])
        self.assertEqual(len(out["managementFees"]["months"]), 2)

    def test_rejects_non_object_or_missing_summary(self):
        with self.assertRaises(pfs.FleetSyncError):
            pfs.sanitize_view([1, 2])
        with self.assertRaises(pfs.FleetSyncError):
            pfs.sanitize_view({"period": {}})


class TestBuildAndWrite(unittest.TestCase):
    NOW = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
    ENV = {"PANAMERICA_FLEET_READ_TOKEN": TOKEN, "PANAMERICA_API_BASE": "https://api.example.test"}

    def test_three_views_with_headers(self):
        op = _Opener()
        snap = pfs.build_snapshot(env=self.ENV, now=self.NOW, opener=op)
        self.assertEqual(set(snap), {"as_of", "current_month", "source_url", "views"})
        self.assertEqual(snap["current_month"], "2026-12")
        self.assertEqual(snap["source_url"], "https://api.example.test/api/portal/team/business-financials")
        self.assertEqual(set(snap["views"]), {"month", "ytd", "all"})
        self.assertTrue(snap["as_of"].startswith("2026-12-12T15:00:00"))
        queries = sorted(urlparse(r.full_url).query for r in op.calls)
        self.assertEqual(queries, ["month=2026-12", "period=all", "period=ytd"])
        for r in op.calls:
            self.assertEqual(r.get_method(), "GET")
            self.assertEqual(urlparse(r.full_url).path, "/api/portal/team/business-financials")
            self.assertEqual(r.get_header("Authorization"), f"Bearer {TOKEN}")
            self.assertEqual(r.get_header("X-agent-name"), "fcc-auto-fleet-sync")
        self.assertNotIn(TOKEN, json.dumps(snap))
        self.assertNotIn("owners", json.dumps(snap))

    def test_http_error_message_has_no_token(self):
        op = _Opener(fail_on="ytd", code=401)
        with self.assertRaises(pfs.FleetSyncError) as cm:
            pfs.build_snapshot(env=self.ENV, now=self.NOW, opener=op)
        self.assertIn("401", str(cm.exception))
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_network_and_bad_json(self):
        def boom(req, timeout=None):
            raise URLError(OSError("down"))
        with self.assertRaises(pfs.FleetSyncError):
            pfs.build_snapshot(env=self.ENV, now=self.NOW, opener=boom)
        with self.assertRaises(pfs.FleetSyncError):
            pfs.build_snapshot(env=self.ENV, now=self.NOW, opener=_Opener(body=b"<html>"))

    def test_atomic_write_and_no_tmp_left(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "snapshots" / "panamerica_fleet_latest.json"
            snap = pfs.build_snapshot(env=self.ENV, now=self.NOW, opener=_Opener())
            pfs.write_snapshot_atomic(snap, out)
            self.assertEqual(json.loads(out.read_text()), snap)
            self.assertEqual([p.name for p in out.parent.iterdir()], [out.name])

    def test_failed_write_keeps_previous(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "panamerica_fleet_latest.json"
            out.write_text('{"prev": true}')
            with mock.patch.object(pfs.os, "replace", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    pfs.write_snapshot_atomic({"new": 1}, out)
            self.assertEqual(json.loads(out.read_text()), {"prev": True})
            self.assertEqual([p.name for p in Path(d).iterdir()], [out.name])

    def test_main_failure_leaves_snapshot_and_hides_token(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "panamerica_fleet_latest.json"
            out.write_text('{"prev": true}')

            def deny(req, timeout=None):
                raise HTTPError(req.full_url, 401, "unauthorized", hdrs=None, fp=io.BytesIO(b""))

            err = io.StringIO()
            with mock.patch.dict(os.environ, self.ENV, clear=False), \
                 mock.patch.object(pfs.urllib.request, "urlopen", deny), \
                 mock.patch("sys.stderr", err):
                rc = pfs.main(["--out", str(out)])
            self.assertEqual(rc, 1)
            self.assertEqual(json.loads(out.read_text()), {"prev": True})
            self.assertNotIn(TOKEN, err.getvalue())

    def test_main_success_writes(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "panamerica_fleet_latest.json"
            buf = io.StringIO()
            with mock.patch.dict(os.environ, self.ENV, clear=False), \
                 mock.patch.object(pfs.urllib.request, "urlopen", _Opener()), \
                 mock.patch("sys.stdout", buf):
                rc = pfs.main(["--out", str(out)])
            self.assertEqual(rc, 0)
            self.assertNotIn(TOKEN, buf.getvalue())
            self.assertEqual(set(json.loads(out.read_text())["views"]), {"month", "ytd", "all"})


class TestReader(unittest.TestCase):
    def _write(self, d: str, as_of: datetime | str | None, extra: dict | None = None) -> Path:
        p = Path(d) / "panamerica_fleet_latest.json"
        views = {k: _view(k, "2026-12" if k == "month" else None) for k in ("month", "ytd", "all")}
        body = {
            "as_of": as_of.isoformat() if isinstance(as_of, datetime) else as_of,
            "current_month": "2026-12",
            "source_url": "https://api.example.test/api/portal/team/business-financials",
            "views": views,
        }
        body.update(extra or {})
        p.write_text(json.dumps(body))
        return p

    def test_missing(self):
        with tempfile.TemporaryDirectory() as d:
            out = pfs.load_auto_fleet_payload(Path(d) / "nope.json")
            self.assertEqual(out, {"ok": True, "available": False, "reason": "snapshot_missing"})

    def test_fresh_and_stale(self):
        now = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, now - timedelta(minutes=12))
            out = pfs.load_auto_fleet_payload(p, now=now)
            self.assertTrue(out["available"])
            self.assertEqual(out["age_minutes"], 12.0)
            self.assertFalse(out["stale"])
            self.assertEqual(out["current_month"], "2026-12")
            p = self._write(d, now - timedelta(minutes=91))
            self.assertTrue(pfs.load_auto_fleet_payload(p, now=now)["stale"])
            p = self._write(d, None)
            out = pfs.load_auto_fleet_payload(p, now=now)
            self.assertTrue(out["stale"])
            self.assertIsNone(out["age_minutes"])

    def test_reader_resanitizes_and_hides_source(self):
        now = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            p = self._write(d, now, extra={"token": TOKEN, "owners": [{"balanceCents": 1}]})
            out = pfs.load_auto_fleet_payload(p, now=now)
            blob = json.dumps(out)
            for needle in (TOKEN, "owners", "source_url", "expenses", "revenues", str(d)):
                self.assertNotIn(needle, blob)
            self.assertEqual(
                set(out),
                {"ok", "available", "as_of", "age_minutes", "stale", "stale_after_minutes", "current_month", "views"},
            )

    def test_unreadable_and_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            p.write_text("{not json")
            self.assertEqual(pfs.load_auto_fleet_payload(p)["reason"], "snapshot_unreadable")
            p.write_text(json.dumps({"as_of": "2026-12-12T00:00:00+00:00", "views": {}}))
            self.assertEqual(pfs.load_auto_fleet_payload(p)["reason"], "snapshot_empty")


class TestDeployUnits(unittest.TestCase):
    DEPLOY = ROOT / "treasury" / "deploy"

    def test_timer_every_30_minutes(self):
        t = (self.DEPLOY / "panamerica-fleet-refresh.timer").read_text()
        for line in ("OnBootSec=2min", "OnUnitActiveSec=30min", "Persistent=true", "Unit=panamerica-fleet-refresh.service"):
            self.assertIn(line, t)

    def test_service_env_file_and_no_secret(self):
        s = (self.DEPLOY / "panamerica-fleet-refresh.service").read_text()
        self.assertIn("EnvironmentFile=-/home/prism-agent/.config/panamerica-fleet-read.env", s)
        self.assertIn("python3 -m treasury.panamerica_fleet_sync", s)
        self.assertIn("Type=oneshot", s)
        self.assertNotIn("Environment=PANAMERICA_FLEET_READ_TOKEN", s)

    def test_snapshot_is_gitignored_path(self):
        gi = (ROOT / ".gitignore").read_text()
        self.assertIn("/treasury/snapshots/", gi)


if __name__ == "__main__":
    unittest.main()
