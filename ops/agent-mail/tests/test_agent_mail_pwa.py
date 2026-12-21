from __future__ import annotations

import gzip
import json
import struct
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from mock_servers import TOKEN, start
from test_agent_mail_ui_proxy import Harness, assert_no_token

import agent_mail_autorefresh as autorefresh
import agent_mail_pwa as pwa

HTML = (
    b"<!doctype html>\n<html lang=\"en\">\n  <HEAD>\n    <meta charset=\"utf-8\" />\n"
    b"    <title>Unified Inbox \xe2\x80\x94 Agent Mail</title>\n  </HEAD>\n"
    b"  <body class=\"x\"><h1>Inbox</h1></body>\n</html>\n"
)
JSON_BODY = b'{"messages":[{"id":1,"subject":"hi</head>"}]}'
CSS_BODY = b"body{color:#000}</head>"
JS_BODY = b"console.log('</body>');"
PNG_SIG = b"\x89PNG\r\n\x1a\n"


class ContentUpstream:
    """Upstream that serves HTML (plain/gzip/chunked), JSON, CSS, JS by path."""

    def __init__(self):
        self.requests: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _handle(self):
                outer.requests.append({"method": self.command, "path": self.path,
                                       "auth": self.headers.get_all("Authorization") or []})
                path = self.path.split("?", 1)[0]
                headers = {"X-Upstream": "yes"}
                status = 200
                chunked = False
                if path in ("/mail", "/mail/", "/mail/unified-inbox", "/mail/p/x/inbox"):
                    body, ctype = HTML, "text/html; charset=utf-8"
                elif path == "/mail/gz":
                    body, ctype = gzip.compress(HTML, mtime=0), "text/html; charset=utf-8"
                    headers["Content-Encoding"] = "gzip"
                    headers["ETag"] = '"abc"'
                elif path == "/mail/chunked":
                    body, ctype, chunked = HTML, "text/html; charset=utf-8", True
                elif path == "/mail/preinjected":
                    body, ctype = pwa.inject_pwa_html(HTML), "text/html; charset=utf-8"
                elif path == "/mail/br":
                    body, ctype = b"\x1b\x2f\x00brotli-bytes", "text/html; charset=utf-8"
                    headers["Content-Encoding"] = "br"
                elif path == "/mail/missing":
                    status, body, ctype = 404, HTML, "text/html; charset=utf-8"
                elif path.startswith("/mail/api") or path.startswith("/api"):
                    body, ctype = JSON_BODY, "application/json"
                elif path.endswith(".css"):
                    body, ctype = CSS_BODY, "text/css"
                elif path.endswith(".js"):
                    body, ctype = JS_BODY, "text/javascript; charset=utf-8"
                elif path.endswith(".png"):
                    body, ctype = PNG_SIG + b"fake", "image/png"
                elif path.startswith("/web-dashboard"):
                    body, ctype = HTML, "text/html; charset=utf-8"
                else:
                    status, body, ctype = 404, b'{"detail":"nf"}', "application/json"
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for k, v in headers.items():
                    self.send_header(k, v)
                if chunked and self.command != "HEAD":
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))
                    return
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_POST = do_HEAD = _handle

        self.server = start(H)
        self.port = self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def h(tmp_path):
    x = Harness(tmp_path)
    x.up.stop()
    x.srv.upstream_port = 0
    up = ContentUpstream()
    x.srv.upstream_port = up.port
    x.cup = up
    yield x
    up.stop()
    x.close()


def png_dims(data: bytes) -> tuple[int, int]:
    assert data[:8] == PNG_SIG
    assert data[12:16] == b"IHDR"
    w, hgt = struct.unpack(">II", data[16:24])
    assert b"IDAT" in data and data[-8:-4] == b"IEND"
    return w, hgt


# ------------------------------------------------------------------ assets


def test_manifest(h):
    status, headers, body = h.req("GET", "/mail/manifest.webmanifest")
    assert status == 200
    assert headers["content-type"] == "application/manifest+json; charset=utf-8"
    m = json.loads(body)
    assert m["name"] == "Agent Mail"
    assert m["short_name"] == "Agent Mail"
    assert m["start_url"] == "/mail"
    assert m["scope"] == "/mail"
    assert m["display"] == "standalone"
    assert m["theme_color"] and m["background_color"]
    sizes = {i["sizes"] for i in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert all(i["type"] == "image/png" for i in m["icons"])
    assert int(headers["content-length"]) == len(body)
    assert h.cup.requests == []  # served by the proxy, not upstream
    assert_no_token(headers, body)


def test_service_worker(h):
    status, headers, body = h.req("GET", "/mail/sw.js")
    assert status == 200
    assert headers["content-type"] == "application/javascript; charset=utf-8"
    assert headers["cache-control"] == "no-cache"
    assert headers["service-worker-allowed"] == "/mail"
    js = body.decode("utf-8")
    assert "skipWaiting" in js and "clients.claim" in js
    assert "addEventListener('fetch'" in js
    assert "fetch(req" in js  # network
    assert "caches.match" not in js and "cache.put" not in js  # never serves/stores stale
    assert h.cup.requests == []


@pytest.mark.parametrize(
    "path,size",
    [
        ("/mail/icons/icon-192.png", 192),
        ("/mail/icons/icon-512.png", 512),
        ("/mail/icons/apple-touch-icon.png", 180),
    ],
)
def test_icons(h, path, size):
    status, headers, body = h.req("GET", path)
    assert status == 200
    assert headers["content-type"] == "image/png"
    assert png_dims(body) == (size, size)
    assert int(headers["content-length"]) == len(body)
    assert h.cup.requests == []


@pytest.mark.parametrize(
    "path",
    ["/mail/manifest.webmanifest", "/mail/sw.js", "/mail/icons/icon-192.png",
     "/mail/icons/icon-512.png", "/mail/icons/apple-touch-icon.png"],
)
def test_head_assets(h, path):
    g_status, g_headers, g_body = h.req("GET", path)
    status, headers, body = h.req("HEAD", path)
    assert status == g_status == 200
    assert body == b""
    assert headers["content-length"] == str(len(g_body))
    assert headers["content-type"] == g_headers["content-type"]


def test_manifest_icons_resolve(h):
    m = json.loads(h.req("GET", "/mail/manifest.webmanifest")[2])
    for icon in m["icons"]:
        status, headers, body = h.req("GET", icon["src"])
        assert status == 200 and headers["content-type"] == "image/png"


# ------------------------------------------------------------------ injection


INJECTED_BITS = [
    b'<link rel="manifest" href="/mail/manifest.webmanifest">',
    b'<link rel="apple-touch-icon" sizes="180x180" href="/mail/icons/apple-touch-icon.png">',
    b'<meta name="apple-mobile-web-app-capable" content="yes">',
    b'<meta name="mobile-web-app-capable" content="yes">',
    b'<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">',
    b'<meta name="apple-mobile-web-app-title" content="Agent Mail">',
    b'<meta name="theme-color" content="',
    b"navigator.serviceWorker.register('/mail/sw.js', { scope: '/mail' })",
    b'id="agent-mail-autorefresh"',
    b"setInterval(onInterval, INTERVAL_MS)",
]


def assert_injected_once(html: bytes):
    for bit in INJECTED_BITS:
        assert html.count(bit) == 1, bit
    assert html.count(pwa.INJECT_MARKER.encode()) == 1
    assert html.count(autorefresh.INJECT_MARKER.encode()) == 1
    # head tags land inside <head>, before the closing tag (case-insensitive)
    lower = html.lower()
    assert lower.index(b'rel="manifest"') < lower.index(b"</head")
    assert lower.index(b"serviceworker.register") < lower.rindex(b"</body")
    assert lower.index(b"agent-mail-autorefresh") < lower.rindex(b"</body")


@pytest.mark.parametrize("path", ["/mail", "/mail/", "/mail/unified-inbox", "/mail/p/x/inbox", "/mail?tab=1"])
def test_injection_plain_html(h, path):
    status, headers, body = h.req("GET", path)
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert_injected_once(body)
    assert int(headers["content-length"]) == len(body)
    assert "content-encoding" not in headers
    assert "transfer-encoding" not in headers
    assert h.cup.requests[-1]["auth"] == [f"Bearer {TOKEN}"]
    assert_no_token(headers, body)


def test_injection_gzip_html(h):
    status, headers, body = h.req("GET", "/mail/gz", headers={"Accept-Encoding": "gzip"})
    assert status == 200
    assert "content-encoding" not in headers
    assert "etag" not in headers
    assert_injected_once(body)
    assert int(headers["content-length"]) == len(body)


def test_injection_chunked_html(h):
    status, headers, body = h.req("GET", "/mail/chunked")
    assert status == 200
    assert "transfer-encoding" not in headers
    assert_injected_once(body)
    assert int(headers["content-length"]) == len(body)


def test_no_double_injection(h):
    status, headers, body = h.req("GET", "/mail/preinjected")
    assert status == 200
    assert_injected_once(body)
    expected = autorefresh.inject_autorefresh_html(pwa.inject_pwa_html(HTML))
    assert body == expected
    again = pwa.inject_pwa_html(pwa.inject_pwa_html(HTML))
    assert again == pwa.inject_pwa_html(HTML)
    assert autorefresh.inject_autorefresh_html(expected) == expected


def test_inject_without_head_or_body():
    out = pwa.inject_pwa_html(b"<p>fragment</p>")
    assert out.count(pwa.INJECT_MARKER.encode()) == 1
    assert b"serviceWorker" in out


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/mail/api/unified-inbox", JSON_BODY),
        ("/api/health", JSON_BODY),
        ("/mail/static/app.css", CSS_BODY),
        ("/mail/static/tailwind-3.4.17.min.js", JS_BODY),
        ("/mail/img/logo.png", PNG_SIG + b"fake"),
        ("/web-dashboard", HTML),
        ("/mail/br", b"\x1b\x2f\x00brotli-bytes"),
    ],
)
def test_non_html_or_non_mail_untouched(h, path, expected):
    status, headers, body = h.req("GET", path)
    assert status == 200
    assert body == expected
    assert pwa.INJECT_MARKER.encode() not in body
    assert autorefresh.INJECT_MARKER.encode() not in body
    assert int(headers["content-length"]) == len(expected)
    if path == "/mail/br":
        assert headers["content-encoding"] == "br"


def test_post_and_error_html_untouched(h):
    status, _, body = h.req("POST", "/mail", body=b"x")
    assert body == HTML
    status, _, body = h.req("GET", "/mail/missing")
    assert status == 404 and body == HTML


def test_head_html_passthrough(h):
    status, headers, body = h.req("HEAD", "/mail")
    assert status == 200 and body == b""
    assert headers["content-length"] == str(len(HTML))


# ------------------------------------------------------------------ security


@pytest.mark.parametrize("path", ["/mcp", "/mcp/", "/mcp/foo", "/MCP", "/mail/../mcp", "/mail/%2e%2e/mcp"])
def test_mcp_still_404(h, path):
    for method in ("GET", "HEAD", "POST"):
        status, _, _ = h.req(method, path)
        assert status == 404
    assert h.cup.requests == []


def test_pwa_paths_cannot_reach_mcp_via_traversal(h):
    status, _, _ = h.req("GET", "/mail/icons/../../mcp")
    assert status == 404
