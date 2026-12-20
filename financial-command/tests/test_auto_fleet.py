"""FCC Auto Fleet tab v1: /api/auto-fleet, auto-fleet.html, nav, lockdown.

Synthetic fixture numbers only.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import re
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FCC = ROOT / "financial-command"
NAV_PAGES = (
    "index.html",
    "capital-flows.html",
    "cash-streams.html",
    "runway.html",
    "watchlist.html",
    "interest-spectrum.html",
    "bias-spectrum.html",
    "position.html",
    "auto-fleet.html",
)
SNAP_URL = "/treasury/snapshots/panamerica_fleet_latest.json"


def _load_fcc_server():
    spec = importlib.util.spec_from_file_location("fcc_server_auto_fleet", FCC / "server.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _snapshot(as_of: datetime) -> dict:
    def view(kind, month=None):
        return {
            "period": {"kind": kind, "label": kind, "month": month, "start": None, "end": None},
            "today": "2026-12-12",
            "summary": {"managementFeeCents": 100, "grossRevenueCents": 300, "managerPayCents": 50, "netProfitCents": 250},
            "managementFees": {"label": "Mgmt", "months": [{"month": "2026-12", "feeCents": 100}]},
            "managerPay": {"label": "Pay", "months": [{"month": "2026-12", "payCents": 50}]},
            "retainedExtras": {"label": "Extras", "months": []},
            "renterReimbursements": {"label": "Reimb", "months": []},
            "expenses": [{"name": "line item", "note": "free text"}],
        }

    return {
        "as_of": as_of.isoformat(),
        "current_month": "2026-12",
        "source_url": "https://api.example.test/api/portal/team/business-financials",
        "views": {"month": view("month", "2026-12"), "ytd": view("ytd"), "all": view("all")},
        "token": "synthetic-should-never-leak",
    }


class TestAutoFleetHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.snap_path = Path(cls.tmp.name) / "panamerica_fleet_latest.json"
        cls.mod.AUTO_FLEET_SNAPSHOT = cls.snap_path
        cls.port = _free_port()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), cls.mod.FCCHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cls.tmp.cleanup()

    def tearDown(self) -> None:
        if self.snap_path.exists():
            self.snap_path.unlink()

    def _get(self, path: str) -> tuple[int, str, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            return r.status, r.getheader("Content-Type") or "", r.read()
        finally:
            conn.close()

    def test_api_missing_snapshot(self) -> None:
        code, ctype, body = self._get("/api/auto-fleet")
        self.assertEqual(code, 200)
        self.assertIn("application/json", ctype)
        self.assertEqual(json.loads(body), {"ok": True, "available": False, "reason": "snapshot_missing"})

    def test_api_with_snapshot(self) -> None:
        as_of = datetime.now(timezone.utc) - timedelta(minutes=10)
        self.snap_path.write_text(json.dumps(_snapshot(as_of)))
        code, _, body = self._get("/api/auto-fleet")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertTrue(d["ok"])
        self.assertTrue(d["available"])
        self.assertFalse(d["stale"])
        self.assertGreaterEqual(d["age_minutes"], 9)
        self.assertEqual(d["current_month"], "2026-12")
        self.assertEqual(set(d["views"]), {"month", "ytd", "all"})
        self.assertEqual(d["views"]["month"]["summary"]["netProfitCents"], 250)
        text = body.decode()
        for needle in ("synthetic-should-never-leak", "token", "source_url", "expenses", "free text",
                       self.tmp.name, "snapshots"):
            self.assertNotIn(needle, text, needle)

    def test_api_stale_snapshot(self) -> None:
        as_of = datetime.now(timezone.utc) - timedelta(minutes=120)
        self.snap_path.write_text(json.dumps(_snapshot(as_of)))
        d = json.loads(self._get("/api/auto-fleet")[2])
        self.assertTrue(d["available"])
        self.assertTrue(d["stale"])

    def test_page_served(self) -> None:
        for path in ("/financial-command/auto-fleet.html", "/auto-fleet.html"):
            code, ctype, body = self._get(path)
            self.assertEqual(code, 200, path)
            self.assertIn("text/html", ctype, path)
            self.assertIn(b"<h1>Auto Fleet</h1>", body, path)
        # /auto-fleet is the repo's separate auto-fleet/ tree (car ops app),
        # not this page: the pretty alias must not shadow it or expose it.
        code, _, _ = self._get("/auto-fleet")
        self.assertEqual(code, 404)

    def test_raw_snapshot_is_404_even_when_present(self) -> None:
        real = ROOT / "treasury" / "snapshots" / "panamerica_fleet_latest.json"
        created = False
        if not real.exists():
            real.parent.mkdir(parents=True, exist_ok=True)
            real.write_text(json.dumps({"canary": "synthetic-lockdown-canary"}))
            created = True
        try:
            for path in (SNAP_URL, "/financial-command/../" + SNAP_URL.lstrip("/"), SNAP_URL + "?x=1"):
                code, _, body = self._get(path)
                self.assertEqual(code, 404, path)
                self.assertNotIn(b"synthetic-lockdown-canary", body)
            self.assertIsNone(self.mod.fcc_static_file(SNAP_URL))
        finally:
            if created:
                real.unlink()


class TestAutoFleetStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()

    def test_allowlist(self) -> None:
        self.assertIn("auto-fleet.html", self.mod.FCC_PAGES)
        hit = self.mod.fcc_static_file("/financial-command/auto-fleet.html")
        self.assertIsNotNone(hit)
        self.assertEqual(hit, (FCC / "auto-fleet.html").resolve())

    def test_nav_link_on_every_page_and_fleet_link_kept(self) -> None:
        for name in NAV_PAGES:
            html = (FCC / name).read_text(encoding="utf-8")
            m = re.search(r'<a[^>]*id="nav-auto-fleet"[^>]*>([^<]*)</a>', html)
            self.assertIsNotNone(m, name)
            self.assertIn('href="auto-fleet.html"', m.group(0), name)
            self.assertEqual(m.group(1).strip(), "Auto Fleet", name)
            fleet = re.search(r'<a[^>]*id="nav-fleet"[^>]*>', html)
            self.assertIsNotNone(fleet, name)
            self.assertIn('href="/fleet/"', fleet.group(0), name)
            # New tab sits right before the existing Fleet ops link.
            self.assertLess(html.find('id="nav-auto-fleet"'), html.find('id="nav-fleet"'), name)

    def test_index_more_card_and_footer(self) -> None:
        html = (FCC / "index.html").read_text(encoding="utf-8")
        at = html.find('id="auto-fleet-card"')
        self.assertGreater(at, 0)
        self.assertIn('data-m-panel="more"', html[at : at + 120])
        self.assertIn('id="link-auto-fleet-full"', html)
        self.assertIn('id="link-auto-fleet-footer"', html)

    def test_index_inline_auto_fleet_tab(self) -> None:
        html = (FCC / "index.html").read_text(encoding="utf-8")
        bar = html.split('id="mobile-tabbar"', 1)[1].split("</nav>", 1)[0]
        self.assertIn('data-m-tab="auto-fleet"', bar)
        self.assertIn(">Auto Fleet</span>", bar)
        self.assertLess(bar.find('data-m-tab="coach"'), bar.find('data-m-tab="auto-fleet"'))
        self.assertLess(bar.find('data-m-tab="auto-fleet"'), bar.find('data-m-tab="more"'))
        self.assertIn('id="nav-money"', bar)
        self.assertNotIn('data-m-tab="money"', bar)
        self.assertIn('id="auto-fleet-panel"', html)
        self.assertIn('data-m-panel="auto-fleet"', html)
        self.assertIn('body.m-shell[data-m-active="auto-fleet"]', html)
        self.assertIn('fetch("/api/auto-fleet"', html)
        tabs = re.search(r"const FCC_TABS = (\[.*?\]);", html)
        self.assertIsNotNone(tabs)
        assert tabs is not None
        self.assertIn('"auto-fleet"', tabs.group(1))
        self.assertNotIn("money", tabs.group(1))
        for key in (
            "managementFees",
            "managerPay",
            "retainedExtras",
            "renterReimbursements",
            "manualRevenueCents",
            "grossRevenueCents",
            "operatingExpensesCents",
            "netProfitCents",
        ):
            self.assertIn(key, html)
        panel = html.split('id="auto-fleet-panel"', 1)[1].split("</section>", 1)[0]
        for banned in ("ownerBalance", "balanceCents", "treasury/snapshots", "bearer"):
            self.assertNotIn(banned, panel)
        self.assertIn("Current Month", panel)
        self.assertIn('data-af-view="ytd"', panel)
        self.assertIn('data-af-view="all"', panel)
        self.assertIn('href="auto-fleet.html"', panel)

    def test_page_contract(self) -> None:
        html = (FCC / "auto-fleet.html").read_text(encoding="utf-8")
        self.assertIn('fetch("/api/auto-fleet"', html)
        for v in ('data-view="month" class="active"', 'data-view="ytd"', 'data-view="all"'):
            self.assertIn(v, html)
        for kpi in ("kpi-net", "kpi-gross", "kpi-fees", "kpi-pay", "kpi-reimb", "kpi-extras"):
            self.assertIn(f'id="{kpi}"', html)
        self.assertIn('id="empty-state"', html)
        self.assertIn('id="freshness"', html)
        for field in ("feeCents", "extrasCents", "reimbursementCents", "payCents"):
            self.assertIn(field, html)
        lower = html.lower()
        for banned in ("owner balance", "ownerbalance", "balancecents", "treasury/snapshots", "bearer"):
            self.assertNotIn(banned, lower)


if __name__ == "__main__":
    unittest.main()
