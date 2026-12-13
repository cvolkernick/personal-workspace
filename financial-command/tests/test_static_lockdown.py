"""Static lockdown for FCC (Chris 2026-12-12).

FCC serves only its own allowlisted UI assets from financial-command/.
Everything else in the repo (treasury/config.json, money snapshots, .git,
Python sources, runtime JSON, tests, deploy units, other products) is 404,
including traversal and symlinks that escape financial-command/.
"""

from __future__ import annotations

import http.client
import importlib.util
import os
import socket
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FCC = ROOT / "financial-command"


def _load_fcc_server():
    spec = importlib.util.spec_from_file_location("fcc_server_lockdown", FCC / "server.py")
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


# Legitimate FCC pages and assets (origin aliases and /financial-command/ URLs).
ALLOWED = (
    "/",
    "/financial-command/",
    "/financial-command/index.html",
    "/index.html",
    "/watchlist.html",
    "/financial-command/watchlist.html",
    "/financial-command/watchlist",
    "/capital-flows.html",
    "/cash-streams.html",
    "/runway.html",
    "/runway",
    "/auto-fleet.html",
    "/financial-command/auto-fleet.html",
    "/interest-spectrum.html",
    "/bias-spectrum.html",
    "/position.html",
    "/position/STRC",
    "/financial-command/vendor/d3.min.js",
    "/financial-command/vendor/d3-sankey.min.js",
    "/nav-fleet.js",
    "/nav-horizon.js",
    "/financial-command/nav-fleet.js",
    "/pwa.js",
    "/sw.js",
    "/manifest.webmanifest",
    "/favicon.ico",
    "/favicon.svg?v=btc2",
    "/favicon-32.png",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/icon-192.png",
    "/icon-512.png",
    "/financial-command/icon-512.png",
)

DENIED = (
    "/treasury/config.json",
    "/treasury/snapshots/robinhood_latest.json",
    "/treasury/snapshots/x_money_latest.json",
    "/treasury/snapshots/panamerica_fleet_latest.json",
    "/treasury/snapshots/fund_manager_decisions.jsonl",
    "/treasury/snapshots/",
    "/treasury/",
    "/treasury/policy.py",
    "/.git/HEAD",
    "/.git/config",
    "/.gitignore",
    "/README.md",
    "/Agents.md",
    "/prism_public.py",
    "/investment/positions.md",
    "/auto-fleet/",
    "/financial-command/server.py",
    "/financial-command/brief.py",
    "/financial-command/README.md",
    "/financial-command/BRIEF.md",
    "/financial-command/fcc",
    "/financial-command/start.command",
    "/financial-command/branches.txt",
    "/financial-command/current-branch.txt",
    "/financial-command/interest-spectrum.json",
    "/financial-command/treasury_latest.json",
    "/treasury_latest.json",
    "/financial-command/tests/test_nav.py",
    "/financial-command/tests/",
    "/financial-command/deploy/tailscale-serve-apply.sh",
    "/financial-command/docs/screenshots/1133-after.png",
    "/financial-command/brief-samples/sample-am.json",
    "/financial-command/vendor/",
    "/financial-command/__pycache__/server.cpython-311.pyc",
    "/financial-command/.fcc-static-denied/404",
    "/financial-command/../treasury/config.json",
    "/financial-command/%2e%2e/treasury/config.json",
    "/financial-command/..%2ftreasury%2fconfig.json",
    "/financial-command/vendor/../../treasury/config.json",
    "/../treasury/config.json",
    "/%2e%2e/%2e%2e/etc/passwd",
    "/financial-command/%00index.html",
    "/financial-command/..\\treasury\\config.json",
)


class TestFccStaticFileHelper(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()

    def test_allowlisted_assets_resolve_inside_fcc(self) -> None:
        f = self.mod.fcc_static_file
        base = FCC.resolve()
        for rel in ("index.html", "nav-fleet.js", "favicon.ico", "manifest.webmanifest", "vendor/d3.min.js"):
            hit = f("/financial-command/" + rel)
            self.assertIsNotNone(hit, rel)
            self.assertTrue(str(hit).startswith(str(base) + os.sep), rel)

    def test_everything_else_is_none(self) -> None:
        f = self.mod.fcc_static_file
        for path in (
            "/treasury/config.json",
            "/.git/HEAD",
            "/README.md",
            "/financial-command/server.py",
            "/financial-command/interest-spectrum.json",
            "/financial-command/tests/test_nav.py",
            "/financial-command/../treasury/config.json",
            "/financial-command/%2e%2e/treasury/config.json",
            "/financial-command/",
            "/financial-command/vendor",
            "/financial-command/.hidden.js",
            "",
        ):
            self.assertIsNone(f(path), path)


class TestFccStaticLockdownHttp(unittest.TestCase):
    LINK = FCC / "zz-lockdown-escape.js"
    DIR_LINK = FCC / "vendor" / "zz-escape-dir"

    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()
        cls.port = _free_port()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", cls.port), cls.mod.FCCHandler)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def tearDown(self) -> None:
        for p in (self.LINK, self.DIR_LINK):
            if p.is_symlink():
                p.unlink()

    def _req(self, method: str, raw_path: str) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            # skip_host keeps the raw path untouched by http.client normalisation.
            conn.putrequest(method, raw_path, skip_accept_encoding=True)
            conn.endheaders()
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_legit_fcc_static_files_are_200(self) -> None:
        for path in ALLOWED:
            for method in ("GET", "HEAD"):
                code, _ = self._req(method, path)
                self.assertEqual(code, 200, f"{method} {path}")

    def test_static_body_matches_fcc_file(self) -> None:
        code, body = self._req("GET", "/financial-command/vendor/d3.min.js")
        self.assertEqual(code, 200)
        self.assertEqual(body, (FCC / "vendor" / "d3.min.js").read_bytes())

    def test_repo_paths_and_traversal_are_404(self) -> None:
        secret = (ROOT / "treasury" / "config.json")
        secret_bytes = secret.read_bytes() if secret.is_file() else None
        for path in DENIED:
            for method in ("GET", "HEAD"):
                code, body = self._req(method, path)
                self.assertEqual(code, 404, f"{method} {path}")
                if secret_bytes:
                    self.assertNotIn(secret_bytes[:64], body, path)

    def test_symlink_escaping_fcc_is_404(self) -> None:
        target = ROOT / "treasury" / "config.json"
        try:
            self.LINK.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unsupported")
        code, _ = self._req("GET", "/financial-command/" + self.LINK.name)
        self.assertEqual(code, 404)
        code, _ = self._req("GET", "/" + self.LINK.name)
        self.assertEqual(code, 404)

    def test_symlinked_dir_escaping_fcc_is_404(self) -> None:
        try:
            self.DIR_LINK.symlink_to(ROOT / "treasury", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unsupported")
        code, _ = self._req("GET", "/financial-command/vendor/zz-escape-dir/policy.py")
        self.assertEqual(code, 404)

    def test_api_and_lens_routes_still_routed(self) -> None:
        # /api/* stays handled by do_GET (never the static path). Unknown
        # /api paths fall through to the locked static handler and 404.
        code, _ = self._req("GET", "/api/no-such-route")
        self.assertEqual(code, 404)
        code, _ = self._req("GET", "/fleet")
        self.assertEqual(code, 302)

    def test_no_directory_listing(self) -> None:
        for path in ("/financial-command/vendor/", "/treasury/snapshots/", "/.git/"):
            code, body = self._req("GET", path)
            self.assertEqual(code, 404, path)
            self.assertNotIn(b"Directory listing", body)


class TestFccHasNoSolana(unittest.TestCase):
    """FCC Solana overlay/integration removed (Chris 2026-12-12)."""

    def test_ui_and_server_have_no_solana(self) -> None:
        import re

        pat = re.compile(r"solana|solscan|\bSOL\b|sol_usd|solSnap", re.IGNORECASE)
        for name in (
            "server.py",
            "index.html",
            "watchlist.html",
            "capital-flows.html",
            "cash-streams.html",
            "runway.html",
            "interest-spectrum.html",
            "bias-spectrum.html",
            "position.html",
            "nav-fleet.js",
            "nav-horizon.js",
            "pwa.js",
            "sw.js",
        ):
            text = (FCC / name).read_text(encoding="utf-8")
            self.assertIsNone(pat.search(text), name)
        self.assertFalse((ROOT / "treasury" / "solana_sync.py").exists())


if __name__ == "__main__":
    unittest.main()
