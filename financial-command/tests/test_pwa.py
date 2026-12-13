"""FCC PWA shell: origin-scoped standalone app like FitDash."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from unittest import mock
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FCC = ROOT / "financial-command"
SURFACES = (
    "index.html",
    "capital-flows.html",
    "cash-streams.html",
    "runway.html",
    "watchlist.html",
    "interest-spectrum.html",
    "bias-spectrum.html",
    "auto-fleet.html",
    "position.html",
)


def _load_fcc_server():
    spec = importlib.util.spec_from_file_location("fcc_server_pwa", FCC / "server.py")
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


class _SubresourceParser(HTMLParser):
    """Collect script/link/img URLs from an FCC HTML page."""

    def __init__(self) -> None:
        super().__init__()
        self.refs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        if tag == "script" and ad.get("src"):
            self.refs.append(ad["src"])
        elif tag == "link" and ad.get("href"):
            self.refs.append(ad["href"])
        elif tag in ("img", "source") and ad.get("src"):
            self.refs.append(ad["src"])


def _same_origin_paths(page_url: str, html: bytes) -> list[str]:
    parser = _SubresourceParser()
    parser.feed(html.decode("utf-8", errors="replace"))
    out: list[str] = []
    seen: set[str] = set()
    for raw in parser.refs:
        ref = (raw or "").strip()
        if not ref or ref.startswith(("#", "data:", "javascript:", "mailto:")):
            continue
        joined = urllib.parse.urljoin(page_url, ref)
        parsed = urllib.parse.urlparse(joined)
        if parsed.scheme not in ("http", "https"):
            continue
        page = urllib.parse.urlparse(page_url)
        if (parsed.hostname, parsed.port) != (page.hostname, page.port):
            continue
        path = parsed.path or "/"
        if path not in seen:
            seen.add(path)
            out.append(path)
    return out


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("not a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


class TestFccPwaFiles(unittest.TestCase):
    def test_manifest_is_standalone_origin_scope(self) -> None:
        raw = (FCC / "manifest.webmanifest").read_text(encoding="utf-8")
        data = json.loads(raw)
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertEqual(data["scope"], "/")
        self.assertEqual(data.get("id"), "/")
        self.assertFalse(data["start_url"].startswith("/api/"))
        self.assertEqual(data["theme_color"], "#0b0f14")
        self.assertEqual(data["background_color"], "#0b0f14")
        sizes = {icon["sizes"]: icon["src"] for icon in data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        self.assertTrue(sizes["192x192"].startswith("/"))
        self.assertTrue(sizes["512x512"].startswith("/"))
        self.assertFalse(sizes["192x192"].startswith("/api/"))

    def test_server_accepts_systemd_local_flag(self) -> None:
        src = (FCC / "server.py").read_text(encoding="utf-8")
        self.assertIn('"--local"', src)

    def test_sw_never_caches_api_or_json(self) -> None:
        src = (FCC / "sw.js").read_text(encoding="utf-8")
        self.assertIn('url.pathname.startsWith("/api/")', src)
        self.assertIn('url.pathname.endsWith(".json")', src)
        self.assertNotIn("treasury_latest.json", src)
        precache = src.split("const PRECACHE = [", 1)[1].split("];", 1)[0]
        self.assertNotIn(".json", precache)
        self.assertNotIn("/api/", precache)
        self.assertIn('const CACHE = CACHE_PREFIX + "v10";', src)
        self.assertNotIn('CACHE_PREFIX + "v9"', src)
        self.assertIn('"/auto-fleet.html"', precache)

    def test_sw_activate_only_prunes_fcc_shell_caches(self) -> None:
        src = (FCC / "sw.js").read_text(encoding="utf-8")
        self.assertIn('const CACHE_PREFIX = "fcc-shell-";', src)
        activate = src.split('addEventListener("activate"', 1)[1].split("addEventListener(", 1)[0]
        self.assertIn("k.startsWith(CACHE_PREFIX)", activate)
        self.assertNotIn(".filter((k) => k !== CACHE)", activate)

    def test_sw_fetch_skips_horizon_and_fleet(self) -> None:
        src = (FCC / "sw.js").read_text(encoding="utf-8")
        self.assertIn('p.startsWith("/horizon/")', src)
        self.assertIn('p.startsWith("/fleet/")', src)
        fetch = src.split('addEventListener("fetch"', 1)[1]
        self.assertLess(fetch.index("isSiblingApp(url)) return;"), fetch.index("event.respondWith("))

    def test_html_surfaces_link_manifest_and_register_sw(self) -> None:
        pwa = (FCC / "pwa.js").read_text(encoding="utf-8")
        self.assertIn("navigator.serviceWorker.register", pwa)
        self.assertIn('"/sw.js"', pwa)
        self.assertNotIn('"/financial-command/sw.js"', pwa)
        for name in SURFACES:
            html = (FCC / name).read_text(encoding="utf-8")
            self.assertIn('rel="manifest"', html, name)
            self.assertIn('href="/manifest.webmanifest"', html, name)
            self.assertNotIn("/financial-command/manifest.webmanifest", html, name)
            self.assertIn("pwa.js", html, name)
            self.assertNotIn('navigator.serviceWorker.register("/")', html, name)

    def test_pwa_js_gates_install_to_https_or_loopback(self) -> None:
        pwa = (FCC / "pwa.js").read_text(encoding="utf-8")
        self.assertIn('var CANONICAL_HTTPS_ORIGIN = "__FCC_PUBLIC_ORIGIN__";', pwa)
        self.assertNotIn("prism.example.ts.net", pwa)
        self.assertIn(
            "if (CANONICAL_HTTPS_ORIGIN && !isInstallOrigin() && isStandalone())",
            pwa,
        )
        self.assertIn("beforeinstallprompt", pwa)
        self.assertIn('location.protocol === "https:"', pwa)
        self.assertIn("display-mode: standalone", pwa)
        self.assertIn("isInstallOrigin()", pwa)
        self.assertIn('navigator.serviceWorker.register("/sw.js")', pwa)


class TestFccPwaInstallOrigin(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_fcc_server()

    def test_loopback_and_canonical_are_install(self) -> None:
        fn = self.mod.is_pwa_install_origin
        self.assertTrue(fn(host="127.0.0.1:8000"))
        self.assertTrue(fn(host="localhost:8000"))
        self.assertTrue(fn(host="[::1]:8000"))
        self.assertTrue(fn(host="192.0.2.10:8000", forwarded_proto="https"))
        with mock.patch.dict(
            os.environ, {"PRISM_PUBLIC_BASE": "https://fcc.unit.ts.net"}, clear=False
        ):
            self.assertEqual(self.mod.canonical_https_host(), "fcc.unit.ts.net")
            self.assertTrue(fn(host="fcc.unit.ts.net"))
            self.assertTrue(fn(host="fcc.unit.ts.net:443"))
            self.assertFalse(fn(host="fcc.unit.ts.net:8000"))

    def test_lan_http_is_not_install(self) -> None:
        fn = self.mod.is_pwa_install_origin
        self.assertFalse(fn(host="192.0.2.10:8000"))
        self.assertFalse(fn(host="gateway.example:8000"))
        self.assertFalse(fn(host="prism.example.ts.net:8000"))
        self.assertFalse(fn(host="10.0.0.5"))
        self.assertFalse(fn(host=""))

    def test_unset_or_invalid_base_is_not_canonical(self) -> None:
        fn = self.mod.is_pwa_install_origin
        with mock.patch.dict(os.environ, {"PRISM_PUBLIC_BASE": ""}, clear=False):
            self.assertEqual(self.mod.canonical_https_host(), "")
            self.assertFalse(fn(host="prism.example.ts.net"))
            self.assertFalse(fn(host="prism.example.ts.net:443"))
            self.assertFalse(fn(host=""))
        with mock.patch.dict(
            os.environ,
            {"PRISM_PUBLIC_BASE": "https://prism.example.ts.net"},
            clear=False,
        ):
            self.assertEqual(self.mod.prism_public_origin(), "")
            self.assertEqual(self.mod.canonical_https_host(), "")
            self.assertFalse(fn(host="prism.example.ts.net"))
            self.assertFalse(fn(host="prism.example.ts.net:443"))

    def test_public_base_overrides_canonical_host(self) -> None:
        fn = self.mod.is_pwa_install_origin
        env = {"PRISM_PUBLIC_BASE": "https://fcc.unit.ts.net"}
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(self.mod.canonical_https_host(), "fcc.unit.ts.net")
            self.assertTrue(fn(host="fcc.unit.ts.net"))
            self.assertTrue(fn(host="fcc.unit.ts.net:443"))
            self.assertFalse(fn(host="fcc.unit.ts.net:8000"))
            self.assertFalse(fn(host="prism.example.ts.net"))

    def test_lan_manifest_is_browser_display(self) -> None:
        data = self.mod.build_pwa_manifest(install_origin=False)
        self.assertEqual(data["display"], "browser")
        self.assertEqual(data["id"], "/lan-browse")
        self.assertEqual(data["start_url"], "/")
        install = self.mod.build_pwa_manifest(install_origin=True)
        self.assertEqual(install["display"], "standalone")
        self.assertEqual(install["id"], "/")


class TestFccPwaHttp(unittest.TestCase):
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

    def _get(self, path: str) -> tuple[int, str, bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, ctype, resp.read()
        except urllib.error.HTTPError as exc:
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
            return exc.code, ctype, exc.read()

    def _head(self, path: str) -> tuple[int, str, int]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                ctype = resp.headers.get("Content-Type", "")
                clen = int(resp.headers.get("Content-Length") or 0)
                return resp.status, ctype, clen
        except urllib.error.HTTPError as exc:
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
            clen = int(exc.headers.get("Content-Length") or 0) if exc.headers else 0
            return exc.code, ctype, clen

    def test_prefixed_manifest_is_json_standalone(self) -> None:
        code, ctype, body = self._get("/financial-command/manifest.webmanifest")
        self.assertEqual(code, 200)
        self.assertTrue(
            "json" in ctype.lower() or "manifest" in ctype.lower(),
            ctype,
        )
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertEqual(data["scope"], "/")

    def test_prefixed_sw_js_skips_api(self) -> None:
        code, _, body = self._get("/financial-command/sw.js")
        self.assertEqual(code, 200)
        src = body.decode("utf-8")
        self.assertIn('url.pathname.startsWith("/api/")', src)

    def test_manifest_icon_urls_are_pngs(self) -> None:
        _, _, body = self._get("/financial-command/manifest.webmanifest")
        data = json.loads(body.decode("utf-8"))
        for icon in data["icons"]:
            code, ctype, raw = self._get(icon["src"])
            self.assertEqual(code, 200, icon["src"])
            self.assertIn("image/png", ctype.lower(), icon["src"])
            width, height = _png_size(raw)
            declared = icon["sizes"].split("x")
            self.assertEqual(width, int(declared[0]), icon)
            self.assertEqual(height, int(declared[1]), icon)

    def test_root_pwa_aliases(self) -> None:
        for path in (
            "/",
            "/manifest.webmanifest",
            "/sw.js",
            "/icon-192.png",
            "/icon-512.png",
            "/pwa.js",
            "/nav-fleet.js",
            "/nav-horizon.js",
            "/favicon.svg",
            "/favicon.ico",
            "/favicon-32.png",
            "/apple-touch-icon.png",
            "/interest-spectrum.html",
            "/watchlist.html",
            "/capital-flows.html",
            "/cash-streams.html",
            "/runway.html",
            "/interest-spectrum",
        ):
            code, _, _ = self._get(path)
            self.assertEqual(code, 200, path)
        man_code, _, man_root = self._get("/manifest.webmanifest")
        _, _, man_pref = self._get("/financial-command/manifest.webmanifest")
        self.assertEqual(man_code, 200)
        self.assertEqual(man_root, man_pref)
        sw_code, ctype, sw_root = self._get("/sw.js")
        _, _, sw_pref = self._get("/financial-command/sw.js")
        self.assertEqual(sw_code, 200)
        self.assertEqual(sw_root, sw_pref)
        self.assertIn("javascript", ctype.lower())

    def test_entry_html_exposes_manifest_and_pwa_script(self) -> None:
        for path in ("/", "/financial-command/"):
            code, _, body = self._get(path)
            self.assertEqual(code, 200, path)
            self.assertIn(b'rel="manifest"', body)
            self.assertIn(b'href="/manifest.webmanifest"', body)
            self.assertIn(b"pwa.js", body)
        self.assertIn(b'navigator.serviceWorker.register("/sw.js")', (FCC / "pwa.js").read_bytes())

    def test_sw_allowed_header_is_origin(self) -> None:
        url = f"http://127.0.0.1:{self.port}/sw.js"
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.headers.get("Service-Worker-Allowed"), "/")

    def test_root_pwa_aliases_head_matches_get(self) -> None:
        """Android A2HS probes HEAD. FitDash HEAD==GET; FCC HEAD used to 404."""
        for path in (
            "/",
            "/manifest.webmanifest",
            "/sw.js",
            "/icon-192.png",
            "/icon-512.png",
            "/pwa.js",
            "/nav-fleet.js",
            "/nav-horizon.js",
            "/favicon.svg",
            "/favicon.ico",
            "/favicon-32.png",
            "/apple-touch-icon.png",
            "/interest-spectrum.html",
            "/watchlist.html",
            "/capital-flows.html",
            "/cash-streams.html",
            "/runway.html",
            "/bias-spectrum.html",
        ):
            get_code, get_ctype, get_body = self._get(path)
            head_code, head_ctype, head_len = self._head(path)
            self.assertEqual(get_code, 200, path)
            self.assertEqual(head_code, 200, f"HEAD {path}")
            self.assertEqual(head_len, len(get_body), f"HEAD Content-Length {path}")
            self.assertEqual(
                (head_ctype or "").split(";")[0].strip().lower(),
                (get_ctype or "").split(";")[0].strip().lower(),
                path,
            )
        head_code, _, head_len = self._head("/")
        get_code, _, get_body = self._get("/")
        self.assertEqual(head_code, 200)
        self.assertEqual(get_code, 200)
        self.assertEqual(head_len, len(get_body))
        self.assertGreater(head_len, 10_000)

    def test_origin_root_pages_have_no_404_subresources(self) -> None:
        """Installed PWA nav uses origin-root aliases. Nested relative assets 404."""
        pages = ["/", *(f"/{name}" for name in SURFACES)]
        missing: list[str] = []
        for page in pages:
            code, _, body = self._get(page)
            self.assertEqual(code, 200, page)
            page_url = f"http://127.0.0.1:{self.port}{page}"
            for asset in _same_origin_paths(page_url, body):
                asset_code, _, _ = self._get(asset)
                if asset_code != 200:
                    missing.append(f"{page} → {asset} ({asset_code})")
        self.assertEqual(missing, [])

    def test_head_sw_allowed_header_is_origin(self) -> None:
        url = f"http://127.0.0.1:{self.port}/sw.js"
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Service-Worker-Allowed"), "/")

    def _get_with_headers(
        self, path: str, headers: dict[str, str]
    ) -> tuple[int, str, bytes]:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, ctype, resp.read()
        except urllib.error.HTTPError as exc:
            ctype = exc.headers.get("Content-Type", "") if exc.headers else ""
            return exc.code, ctype, exc.read()

    def test_lan_host_manifest_is_browse_only(self) -> None:
        for host in (
            "192.0.2.10:8000",
            "gateway.example:8000",
            "prism.example.ts.net:8000",
        ):
            code, ctype, body = self._get_with_headers(
                "/manifest.webmanifest", {"Host": host}
            )
            self.assertEqual(code, 200, host)
            self.assertTrue("json" in ctype.lower() or "manifest" in ctype.lower(), ctype)
            data = json.loads(body.decode("utf-8"))
            self.assertEqual(data["display"], "browser", host)
            self.assertEqual(data["id"], "/lan-browse", host)

    def test_canonical_https_host_manifest_is_standalone(self) -> None:
        with mock.patch.dict(
            os.environ, {"PRISM_PUBLIC_BASE": "https://fcc.unit.ts.net"}, clear=False
        ):
            cases = (
                {"Host": "fcc.unit.ts.net"},
                {"Host": "fcc.unit.ts.net:443"},
                {
                    "Host": "192.0.2.10:8000",
                    "X-Forwarded-Proto": "https",
                },
            )
            for headers in cases:
                code, _, body = self._get_with_headers("/manifest.webmanifest", headers)
                self.assertEqual(code, 200, headers)
                data = json.loads(body.decode("utf-8"))
                self.assertEqual(data["display"], "standalone", headers)
                self.assertEqual(data["id"], "/", headers)

    def test_placeholder_host_manifest_stays_browse_only(self) -> None:
        with mock.patch.dict(os.environ, {"PRISM_PUBLIC_BASE": ""}, clear=False):
            code, _, body = self._get_with_headers(
                "/manifest.webmanifest", {"Host": "prism.example.ts.net"}
            )
        self.assertEqual(code, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["display"], "browser")
        self.assertEqual(data["id"], "/lan-browse")

    def test_lan_host_still_serves_html(self) -> None:
        code, ctype, body = self._get_with_headers(
            "/", {"Host": "192.0.2.10:8000"}
        )
        self.assertEqual(code, 200)
        self.assertIn("html", ctype.lower())
        self.assertIn(b"Financial Command Center", body)
        self.assertIn(b'href="/manifest.webmanifest"', body)

    def test_served_pwa_js_uses_public_base(self) -> None:
        with mock.patch.dict(os.environ, {"PRISM_PUBLIC_BASE": ""}, clear=False):
            code, ctype, body = self._get("/pwa.js")
        self.assertEqual(code, 200)
        self.assertIn("javascript", ctype.lower())
        self.assertIn(b'var CANONICAL_HTTPS_ORIGIN = "";', body)
        self.assertNotIn(b"prism.example.ts.net", body)
        self.assertNotIn(b"__FCC_PUBLIC_ORIGIN__", body)
        self.assertIn(
            b"if (CANONICAL_HTTPS_ORIGIN && !isInstallOrigin() && isStandalone())",
            body,
        )
        with mock.patch.dict(
            os.environ, {"PRISM_PUBLIC_BASE": "https://fcc.unit.ts.net"}
        ):
            code, _, swapped = self._get("/pwa.js")
            head_code, _, head_len = self._head("/pwa.js")
        self.assertEqual(code, 200)
        self.assertEqual(head_code, 200)
        self.assertIn(b'var CANONICAL_HTTPS_ORIGIN = "https://fcc.unit.ts.net";', swapped)
        self.assertNotIn(b"prism.example.ts.net", swapped)
        self.assertNotIn(b"__FCC_PUBLIC_ORIGIN__", swapped)
        self.assertEqual(head_len, len(swapped))
        with mock.patch.dict(
            os.environ, {"PRISM_PUBLIC_BASE": "https://prism.example.ts.net"}
        ):
            code, _, invalid = self._get("/pwa.js")
        self.assertEqual(code, 200)
        self.assertIn(b'var CANONICAL_HTTPS_ORIGIN = "";', invalid)
        self.assertNotIn(b"prism.example.ts.net", invalid)


_SW_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[process.argv.length - 1], "utf8");
const listeners = {};
const deleted = [];
let keys = ["fcc-shell-v1", "fcc-shell-v7", "horizon-shell-v1", "fleet-shell-v2", "other"];
const caches = {
  keys: async () => keys.slice(),
  delete: async (k) => { deleted.push(k); keys = keys.filter((x) => x !== k); return true; },
  open: async () => ({ addAll: async () => {}, put: async () => {} }),
  match: async () => undefined,
};
const self = {
  location: new URL("https://fcc.unit.ts.net/sw.js"),
  addEventListener: (t, fn) => { listeners[t] = fn; },
  skipWaiting: async () => {},
  clients: { claim: async () => {} },
};
vm.runInNewContext(src, { self, caches, URL, Promise, fetch: async () => ({ ok: true, clone() { return this; } }) });
(async () => {
  let wait;
  listeners.activate({ waitUntil: (p) => { wait = p; } });
  await wait;
  const responded = {};
  for (const path of [
    "/", "/financial-command/index.html", "/pwa.js",
    "/horizon", "/horizon/", "/horizon/daily-brief", "/horizon/daily-brief/api/editions",
    "/horizon/model", "/horizon/sw.js", "/fleet/", "/fleet/api/x", "/api/treasury",
  ]) {
    let hit = false;
    listeners.fetch({
      request: { method: "GET", url: "https://fcc.unit.ts.net" + path },
      respondWith: () => { hit = true; },
    });
    responded[path] = hit;
  }
  process.stdout.write(JSON.stringify({ deleted, keys, responded }));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class TestFccSwBehavior(unittest.TestCase):
    """Run sw.js under node with stubbed caches/fetch (#1119 follow-up)."""

    @classmethod
    def setUpClass(cls) -> None:
        out = subprocess.run(
            ["node", "-e", _SW_HARNESS, str(FCC / "sw.js")],
            capture_output=True, text=True, timeout=30, check=True,
        )
        cls.result = json.loads(out.stdout)

    def test_activate_deletes_only_old_fcc_shells(self) -> None:
        self.assertEqual(sorted(self.result["deleted"]), ["fcc-shell-v1", "fcc-shell-v7"])
        for keep in ("horizon-shell-v1", "fleet-shell-v2", "other"):
            self.assertIn(keep, self.result["keys"])

    def test_fetch_never_responds_for_horizon_or_fleet(self) -> None:
        r = self.result["responded"]
        for path in (
            "/horizon", "/horizon/", "/horizon/daily-brief",
            "/horizon/daily-brief/api/editions", "/horizon/model", "/horizon/sw.js",
            "/fleet/", "/fleet/api/x", "/api/treasury",
        ):
            self.assertFalse(r[path], path)
        for path in ("/", "/financial-command/index.html", "/pwa.js"):
            self.assertTrue(r[path], path)


if __name__ == "__main__":
    unittest.main()
