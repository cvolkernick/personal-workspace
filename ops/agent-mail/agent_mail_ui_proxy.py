#!/usr/bin/env python3
"""agent-mail-ui-proxy: header-injecting reverse proxy for the Agent Mail web UI.

Listens on loopback ``127.0.0.1:8766`` only. Private tailnet-only
``tailscale serve --https=8443`` points here, so Chris can open the Agent Mail
web UI (``/mail``) from his tailnet without putting the bearer token in a URL,
bookmark, or browser.

* Forwards an allowlist of UI paths (``/mail``, ``/web-dashboard``, their
  sub-paths, ``/static/*``, ``/assets/*``, ``/api/*``, ``/favicon.ico``; ``/``
  redirects to ``/mail``) to ``http://127.0.0.1:8765``.
* Strips any client-supplied ``Authorization`` header and injects
  ``Authorization: Bearer <~/.agent-mail/bearer>`` on the upstream request.
* Hard-blocks ``/mcp`` and everything under it (case-insensitive, after URL
  decoding and dot-segment normalization, including ``/mail/../mcp``) with 404,
  never contacting upstream. Anything not on the allowlist is also 404.
* The token is never written to responses, URLs, or logs.
* Installable PWA: serves ``/mail/manifest.webmanifest``, ``/mail/sw.js`` and
  ``/mail/icons/*.png`` directly (see ``agent_mail_pwa.py``), and injects the
  manifest/meta tags + service-worker registration into ``text/html``
  responses for ``/mail`` and ``/mail/...`` (gzip upstream HTML is decoded,
  injected, and returned with an accurate ``Content-Length``). Every other
  response is streamed through byte-for-byte unchanged.
* Silent live auto-refresh: the same HTML injection also adds a
  dependency-free script (see ``agent_mail_autorefresh.py``) that polls the
  current page every 60s and quietly swaps ``<main>`` / ``<body>`` when the
  markup changed, without interrupting typing, dialogs, or text selection.

Stdlib only. Python 3.9+.
"""

from __future__ import annotations

import argparse
import http.client
import logging
import os
import posixpath
import signal
import sys
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional
from urllib.parse import unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_mail_common import BearerSource, agent_mail_home, setup_logging  # noqa: E402
import agent_mail_autorefresh as autorefresh  # noqa: E402
import agent_mail_pwa as pwa  # noqa: E402

DEFAULT_LISTEN_HOST = "127.0.0.1"
DEFAULT_LISTEN_PORT = 8766
DEFAULT_UPSTREAM_HOST = "127.0.0.1"
DEFAULT_UPSTREAM_PORT = 8765

ALLOWED_PREFIXES = ("/mail", "/web-dashboard", "/static", "/assets", "/api")
ALLOWED_EXACT = ("/favicon.ico",)
ALLOWED_METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
MAX_BODY = 32 * 1024 * 1024
MAX_HTML_INJECT = 16 * 1024 * 1024
# Headers dropped from an HTML response whose body was modified by injection.
INJECT_STRIP_RESPONSE = {
    "content-encoding",
    "etag",
    "content-md5",
    "digest",
    "content-digest",
    "repr-digest",
    "accept-ranges",
}

HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
}
STRIP_REQUEST = HOP_BY_HOP | {"authorization", "host", "content-length", "cookie2"}
STRIP_RESPONSE = HOP_BY_HOP | {"authorization", "www-authenticate", "content-length"}

log = logging.getLogger("agent-mail-ui-proxy")


def normalize_path(raw_path: str) -> str:
    """URL-decode (repeatedly), drop params, resolve dot segments, lowercase."""
    path = raw_path or "/"
    for _ in range(3):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    path = path.replace("\\", "/")
    path = path.split(";", 1)[0]
    while "//" in path:
        path = path.replace("//", "/")
    if not path.startswith("/"):
        path = "/" + path
    trailing = path.endswith("/") and path != "/"
    norm = posixpath.normpath(path)
    if trailing and not norm.endswith("/"):
        norm += "/"
    return norm.lower()


def is_mcp_path(norm: str) -> bool:
    p = norm.rstrip("/") or "/"
    if p == "/mcp" or p.startswith("/mcp/"):
        return True
    return False


def is_allowed_path(norm: str) -> bool:
    p = norm.rstrip("/") or "/"
    if p in ALLOWED_EXACT:
        return True
    return any(p == pre or p.startswith(pre + "/") for pre in ALLOWED_PREFIXES)


def classify(raw_target: str) -> str:
    """Return 'root', 'proxy', 'mcp', or 'deny' for a request target."""
    path = urlsplit(raw_target).path if "://" in raw_target else raw_target.split("?", 1)[0]
    norm = normalize_path(path)
    if is_mcp_path(norm):
        return "mcp"
    if norm == "/":
        return "root"
    if is_allowed_path(norm):
        return "proxy"
    return "deny"


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, bearer: BearerSource, upstream_host: str, upstream_port: int, timeout: float):
        super().__init__(addr, handler)
        self.bearer = bearer
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.upstream_timeout = timeout


class ProxyHandler(BaseHTTPRequestHandler):
    server: ProxyServer
    protocol_version = "HTTP/1.1"
    server_version = "agent-mail-ui-proxy/1.0"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:  # never logs headers
        log.info("%s %s", self.address_string(), fmt % args)

    def _send_simple(self, status: int, body: bytes = b"", headers: Optional[dict] = None) -> None:
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status >= 400 or self.close_connection:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _read_body(self) -> Optional[bytes]:
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(65536).strip()
                size = int(line.split(b";", 1)[0] or b"0", 16)
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65536)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                    break
                total += size
                if total > MAX_BODY:
                    raise ValueError("body too large")
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(chunks)
        length = self.headers.get("Content-Length")
        if not length:
            return None
        n = int(length)
        if n > MAX_BODY:
            raise ValueError("body too large")
        return self.rfile.read(n) if n else b""

    def _dispatch(self) -> None:
        kind = classify(self.path)
        try:
            body = self._read_body()
        except (ValueError, OSError):
            self._send_simple(400, b"bad request\n")
            return
        if kind in ("mcp", "deny"):
            self._send_simple(404, b"not found\n", {"Content-Type": "text/plain; charset=utf-8"})
            return
        if kind == "root":
            self._send_simple(302, b"", {"Location": "/mail"})
            return
        if self._serve_pwa_asset():
            return
        self._proxy(body)

    def _serve_pwa_asset(self) -> bool:
        """Serve PWA manifest/SW/icons directly. Returns True if handled."""
        raw = self.path
        path = urlsplit(raw).path if "://" in raw else raw.split("?", 1)[0]
        norm = normalize_path(path)
        asset = pwa.pwa_response(norm)
        if asset is None:
            return False
        if self.command not in ("GET", "HEAD"):
            self._send_simple(405, b"method not allowed\n", {"Allow": "GET, HEAD"})
            return True
        status, ctype, data, extra = asset
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        return True

    def _inject_candidate(self, resp) -> bool:
        if self.command != "GET" or resp.status != 200:
            return False
        raw = self.path
        path = urlsplit(raw).path if "://" in raw else raw.split("?", 1)[0]
        if not pwa.is_mail_page_path(normalize_path(path)):
            return False
        if not pwa.is_html_content_type(resp.getheader("Content-Type")):
            return False
        enc = (resp.getheader("Content-Encoding") or "").strip().lower()
        return enc in ("", "identity", "gzip", "x-gzip")

    def _proxy(self, body: Optional[bytes]) -> None:
        token = self.server.bearer.get()
        if not token:
            self._send_simple(503, b"agent mail bearer unavailable\n", {"Content-Type": "text/plain; charset=utf-8"})
            return
        headers: dict[str, str] = {}
        connection_tokens = {
            t.strip().lower() for t in (self.headers.get("Connection") or "").split(",") if t.strip()
        }
        for key in self.headers.keys():
            lk = key.lower()
            if lk in STRIP_REQUEST or lk in connection_tokens:
                continue
            headers[key] = ", ".join(self.headers.get_all(key) or [])
        headers["Host"] = f"{self.server.upstream_host}:{self.server.upstream_port}"
        headers["Authorization"] = f"Bearer {token}"
        xff = self.headers.get("X-Forwarded-For")
        client_ip = self.client_address[0]
        headers["X-Forwarded-For"] = f"{xff}, {client_ip}" if xff else client_ip
        headers.setdefault("X-Forwarded-Proto", self.headers.get("X-Forwarded-Proto") or "https")
        if body is not None:
            headers["Content-Length"] = str(len(body))

        conn = http.client.HTTPConnection(
            self.server.upstream_host, self.server.upstream_port, timeout=self.server.upstream_timeout
        )
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            log.warning("upstream error for %s %s: %s", self.command, urlsplit(self.path).path, exc.__class__.__name__)
            self._send_simple(502, b"upstream unavailable\n", {"Content-Type": "text/plain; charset=utf-8"})
            return
        try:
            if self._inject_candidate(resp):
                self._send_injected_html(resp, token)
                return
            self.send_response(resp.status, resp.reason)
            resp_conn_tokens = {
                t.strip().lower() for t in (resp.getheader("Connection") or "").split(",") if t.strip()
            }
            has_length = resp.getheader("Content-Length") is not None
            no_body = self.command == "HEAD" or resp.status in (204, 304) or 100 <= resp.status < 200
            for key, value in resp.getheaders():
                lk = key.lower()
                if lk in STRIP_RESPONSE or lk in resp_conn_tokens:
                    continue
                if token and token in value:
                    # Never reflect the bearer back to the client.
                    continue
                self.send_header(key, value)
            if no_body:
                if has_length and self.command == "HEAD":
                    self.send_header("Content-Length", resp.getheader("Content-Length"))
                elif resp.status in (204, 304):
                    pass
            elif has_length:
                self.send_header("Content-Length", resp.getheader("Content-Length"))
            else:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if not no_body:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            conn.close()

    def _passthrough(self, resp, token: str, payload: bytes, has_length: bool, chunked: bool) -> None:
        """Send an unmodified upstream response body (used when injection is skipped)."""
        self.send_response(resp.status, resp.reason)
        resp_conn_tokens = {
            t.strip().lower() for t in (resp.getheader("Connection") or "").split(",") if t.strip()
        }
        for key, value in resp.getheaders():
            lk = key.lower()
            if lk in STRIP_RESPONSE or lk in resp_conn_tokens:
                continue
            if token and token in value:
                continue
            self.send_header(key, value)
        if has_length:
            self.send_header("Content-Length", resp.getheader("Content-Length"))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(payload)
        if chunked:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        self.wfile.flush()

    def _send_injected_html(self, resp, token: str) -> None:
        has_length = resp.getheader("Content-Length") is not None
        raw = resp.read(MAX_HTML_INJECT + 1)
        if len(raw) > MAX_HTML_INJECT:
            # Too large to buffer safely: stream the original bytes unchanged.
            self._passthrough(resp, token, raw, has_length, chunked=True)
            return
        enc = (resp.getheader("Content-Encoding") or "").strip().lower()
        html = raw
        if enc in ("gzip", "x-gzip"):
            try:
                html = pwa.gunzip_limited(raw, MAX_HTML_INJECT)
            except (OSError, EOFError, zlib.error, ValueError):
                self._passthrough(resp, token, raw, has_length, chunked=False)
                return
        out = autorefresh.inject_autorefresh_html(pwa.inject_pwa_html(html))
        modified = out != html

        self.send_response(resp.status, resp.reason)
        resp_conn_tokens = {
            t.strip().lower() for t in (resp.getheader("Connection") or "").split(",") if t.strip()
        }
        for key, value in resp.getheaders():
            lk = key.lower()
            if lk in STRIP_RESPONSE or lk in resp_conn_tokens:
                continue
            if modified and lk in INJECT_STRIP_RESPONSE:
                continue
            if token and token in value:
                continue
            self.send_header(key, value)
        body = out if modified else raw
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def __getattr__(self, name: str):
        if name.startswith("do_") and name[3:] in ALLOWED_METHODS:
            return self._dispatch
        raise AttributeError(name)

    def do_TRACE(self) -> None:
        self._send_simple(405, b"method not allowed\n")

    def do_CONNECT(self) -> None:
        self._send_simple(405, b"method not allowed\n")


def make_server(
    listen_host: str = DEFAULT_LISTEN_HOST,
    listen_port: int = DEFAULT_LISTEN_PORT,
    bearer_path=None,
    upstream_host: str = DEFAULT_UPSTREAM_HOST,
    upstream_port: int = DEFAULT_UPSTREAM_PORT,
    timeout: float = 60.0,
) -> ProxyServer:
    bearer_path = bearer_path or (agent_mail_home() / "bearer")
    return ProxyServer(
        (listen_host, listen_port),
        ProxyHandler,
        BearerSource(bearer_path, log),
        upstream_host,
        upstream_port,
        timeout,
    )


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Agent Mail UI header-injecting proxy (loopback only)")
    p.add_argument("--host", default=os.environ.get("AGENT_MAIL_UI_PROXY_HOST", DEFAULT_LISTEN_HOST))
    p.add_argument("--port", type=int, default=int(os.environ.get("AGENT_MAIL_UI_PROXY_PORT", DEFAULT_LISTEN_PORT)))
    p.add_argument("--upstream-host", default=os.environ.get("AGENT_MAIL_UPSTREAM_HOST", DEFAULT_UPSTREAM_HOST))
    p.add_argument("--upstream-port", type=int, default=int(os.environ.get("AGENT_MAIL_UPSTREAM_PORT", DEFAULT_UPSTREAM_PORT)))
    p.add_argument("--home", default=None)
    p.add_argument("--log-level", default=os.environ.get("AGENT_MAIL_LOG_LEVEL", "INFO"))
    args = p.parse_args(argv)
    global log
    log = setup_logging("agent-mail-ui-proxy", args.log_level)
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        log.error("refusing to bind non-loopback host %s; tailscale serve fronts this proxy", args.host)
        return 2
    bearer_path = agent_mail_home(args.home) / "bearer"
    server = make_server(args.host, args.port, bearer_path, args.upstream_host, args.upstream_port)

    def stop(_sig, _frm):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log.info(
        "listening on http://%s:%s -> http://%s:%s (bearer file %s; /mcp blocked)",
        args.host, server.server_address[1], args.upstream_host, args.upstream_port, bearer_path,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
