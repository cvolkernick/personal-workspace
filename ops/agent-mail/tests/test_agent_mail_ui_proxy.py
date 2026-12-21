from __future__ import annotations

import http.client
import os
import socket
import threading

import pytest

from mock_servers import TOKEN, MockUpstream

import agent_mail_ui_proxy as px


class Harness:
    def __init__(self, tmp_path):
        self.home = tmp_path / "am"
        self.home.mkdir()
        self.bearer = self.home / "bearer"
        self.bearer.write_text(TOKEN + "\n")
        os.chmod(self.bearer, 0o600)
        self.up = MockUpstream()
        self.srv = px.make_server("127.0.0.1", 0, self.bearer, "127.0.0.1", self.up.port)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def req(self, method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        out = (r.status, {k.lower(): v for k, v in r.getheaders()}, data)
        c.close()
        return out

    def raw(self, request: bytes) -> bytes:
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(request)
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
        s.close()
        return b"".join(chunks)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.up.stop()


@pytest.fixture
def h(tmp_path):
    x = Harness(tmp_path)
    yield x
    x.close()


def assert_no_token(headers, body):
    blob = "\n".join(f"{k}: {v}" for k, v in headers.items()) + body.decode("utf-8", "replace")
    assert TOKEN not in blob


def test_binds_loopback(h):
    assert h.srv.server_address[0] == "127.0.0.1"


@pytest.mark.parametrize(
    "path",
    [
        "/mail",
        "/mail/",
        "/mail/unified-inbox",
        "/mail/static/tailwind-3.4.17.min.js",
        "/mail/api/unified-inbox",
        "/web-dashboard",
        "/web-dashboard/app.js",
        "/static/x.css",
        "/assets/app.js",
        "/api/health",
        "/favicon.ico",
    ],
)
def test_ui_paths_inject_bearer_upstream(h, path):
    status, headers, body = h.req("GET", path)
    assert status == 200
    assert headers.get("x-upstream") == "yes"
    assert h.up.requests[-1]["path"] == path
    assert h.up.requests[-1]["auth"] == [f"Bearer {TOKEN}"]
    assert_no_token(headers, body)


def test_client_authorization_is_stripped_and_replaced(h):
    status, _, _ = h.req("GET", "/mail", headers={"Authorization": "Bearer attacker-token"})
    assert status == 200
    assert h.up.requests[-1]["auth"] == [f"Bearer {TOKEN}"]


def test_root_redirects_to_mail(h):
    status, headers, _ = h.req("GET", "/")
    assert status == 302 and headers["location"] == "/mail"
    assert h.up.requests == []


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"])
def test_methods_forwarded(h, method):
    body = b'{"message_ids":[1]}' if method in ("POST", "PUT", "PATCH") else None
    status, headers, data = h.req(method, "/mail/p/inbox/a/mark-read", body=body)
    assert status == 200
    assert h.up.requests[-1]["method"] == method
    if body:
        assert h.up.requests[-1]["body"] == body
    if method == "HEAD":
        assert data == b""


def test_chunked_request_body_forwarded(h):
    raw = (
        b"POST /mail/p/overseer/send HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
    )
    resp = h.raw(raw)
    assert resp.startswith(b"HTTP/1.1 200")
    assert h.up.requests[-1]["body"] == b"hello world"


MCP_PATHS = [
    "/mcp",
    "/mcp/",
    "/mcp/foo",
    "/MCP",
    "/Mcp/",
    "/mail/../mcp",
    "/mail/../mcp/",
    "/mail/%2e%2e/mcp",
    "/mail/..%2fmcp",
    "/%6dcp",
    "/%256dcp/x",
    "//mcp",
    "/./mcp",
    "/mcp?x=1",
    "/mcp;a=b",
]


@pytest.mark.parametrize("path", MCP_PATHS)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_mcp_hard_blocked_without_touching_upstream(h, path, method):
    status, headers, body = h.req(method, path, body=b"{}" if method == "POST" else None)
    assert status == 404
    assert h.up.requests == []
    assert_no_token(headers, body)


RAW_TRAVERSAL = [
    b"GET /mail/../mcp HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
    b"POST /mail/%2e%2e/mcp/ HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}",
    b"GET http://evil.example/mcp HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
]


@pytest.mark.parametrize("raw", RAW_TRAVERSAL)
def test_mcp_blocked_raw_requests(h, raw):
    resp = h.raw(raw)
    assert resp.startswith(b"HTTP/1.1 404")
    assert h.up.requests == []
    assert TOKEN.encode() not in resp


@pytest.mark.parametrize("path", ["/health/liveness", "/admin", "/mailx", "/mailbox", "/unknown"])
def test_non_allowlisted_paths_404(h, path):
    status, _, _ = h.req("GET", path)
    assert status == 404
    assert h.up.requests == []


def test_bearer_reloaded_on_change(h):
    h.req("GET", "/mail")
    h.bearer.write_text("rotated-token-xyz\n")
    os.utime(h.bearer, ns=(1, 1))  # force a distinct signature even on coarse mtime
    status, _, _ = h.req("GET", "/mail")
    assert h.up.requests[-1]["auth"] == ["Bearer rotated-token-xyz"]
    assert status == 401  # upstream rejects the rotated token; proxy still forwarded it


def test_missing_bearer_returns_503(h):
    h.bearer.unlink()
    status, _, body = h.req("GET", "/mail")
    assert status == 503
    assert h.up.requests == []


def test_upstream_reflecting_token_is_filtered(h):
    h.up.reflect_auth = True
    status, headers, body = h.req("GET", "/mail")
    assert status == 200
    assert "x-debug-auth" not in headers
    assert_no_token(headers, body)


def test_upstream_down_returns_502(h):
    h.up.stop()
    status, _, _ = h.req("GET", "/mail")
    assert status == 502


def test_normalize_and_classify():
    assert px.normalize_path("/mail/../mcp") == "/mcp"
    assert px.normalize_path("/mail/%2E%2E/MCP/") == "/mcp/"
    assert px.classify("/") == "root"
    assert px.classify("/mail") == "proxy"
    assert px.classify("/mcp") == "mcp"
    assert px.classify("/mcpfoo") == "deny"
