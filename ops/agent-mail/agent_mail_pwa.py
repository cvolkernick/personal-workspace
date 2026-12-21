"""Installable-PWA support for the private Agent Mail web UI (``/mail``).

Used by ``agent_mail_ui_proxy.py``. Everything is generated from the Python
stdlib (``zlib`` + ``struct``), so the repository stays text-only: no binary
PNG files are committed. Icons are rendered deterministically and cached.

Assets served directly by the proxy (never forwarded upstream):
  GET/HEAD /mail/manifest.webmanifest     -> application/manifest+json
  GET/HEAD /mail/sw.js                    -> application/javascript (network-only SW)
  GET/HEAD /mail/icons/icon-192.png       -> image/png 192x192
  GET/HEAD /mail/icons/icon-512.png       -> image/png 512x512
  GET/HEAD /mail/icons/apple-touch-icon.png -> image/png 180x180

HTML pages under ``/mail`` get the manifest link, Apple/mobile web-app meta
tags, and a service-worker registration injected (idempotently).
"""

from __future__ import annotations

import json
import re
import struct
import zlib
from functools import lru_cache
from typing import Optional

# Palette: Tailwind indigo (primary-600) + white envelope, slate-900 splash.
INDIGO_TOP = (0x63, 0x66, 0xF1)
INDIGO_BOTTOM = (0x43, 0x38, 0xCA)
ENVELOPE = (0xFF, 0xFF, 0xFF)
FLAP_LINE = (0xA5, 0xB4, 0xFC)

THEME_COLOR = "#4f46e5"
BACKGROUND_COLOR = "#0f172a"

MANIFEST_PATH = "/mail/manifest.webmanifest"
SW_PATH = "/mail/sw.js"
ICON_PATHS = {
    "/mail/icons/icon-192.png": 192,
    "/mail/icons/icon-512.png": 512,
    "/mail/icons/apple-touch-icon.png": 180,
}
PWA_PATHS = frozenset({MANIFEST_PATH, SW_PATH, *ICON_PATHS})

MANIFEST_TYPE = "application/manifest+json; charset=utf-8"
SW_TYPE = "application/javascript; charset=utf-8"
PNG_TYPE = "image/png"

INJECT_MARKER = "<!-- agent-mail-pwa -->"


def manifest() -> dict:
    return {
        "name": "Agent Mail",
        "short_name": "Agent Mail",
        "description": "Private Agent Mail web UI (tailnet only)",
        "id": "/mail",
        "start_url": "/mail",
        "scope": "/mail",
        "display": "standalone",
        "orientation": "any",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "icons": [
            {"src": "/mail/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/mail/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/mail/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }


def manifest_bytes() -> bytes:
    return (json.dumps(manifest(), indent=2) + "\n").encode("utf-8")


SERVICE_WORKER_JS = r"""/* Agent Mail service worker - network-only.
 * Every request goes to the network; nothing is cached, so /mail pages and
 * mail/API payloads are never served stale. Only same-origin GET requests are
 * considered, and they are passed straight through to the network. */
'use strict';

self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) {
        return k.indexOf('agent-mail-pwa-') === 0;
      }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (event) {
  var req = event.request;
  if (req.method !== 'GET') return;
  // Network-only: fetch directly, never read from or write to any cache.
  event.respondWith(fetch(req, { cache: 'no-store' }));
});
"""


def service_worker_bytes() -> bytes:
    return SERVICE_WORKER_JS.encode("utf-8")


HEAD_SNIPPET = (
    INJECT_MARKER + "\n"
    '    <link rel="manifest" href="/mail/manifest.webmanifest">\n'
    '    <link rel="apple-touch-icon" sizes="180x180" href="/mail/icons/apple-touch-icon.png">\n'
    '    <link rel="icon" type="image/png" sizes="192x192" href="/mail/icons/icon-192.png">\n'
    '    <meta name="apple-mobile-web-app-capable" content="yes">\n'
    '    <meta name="mobile-web-app-capable" content="yes">\n'
    '    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n'
    '    <meta name="apple-mobile-web-app-title" content="Agent Mail">\n'
    f'    <meta name="theme-color" content="{THEME_COLOR}">\n'
    "    "
)

SW_REGISTER_SNIPPET = (
    "<script>\n"
    "if ('serviceWorker' in navigator) {\n"
    "  window.addEventListener('load', function () {\n"
    "    navigator.serviceWorker.register('/mail/sw.js', { scope: '/mail' }).catch(function () {});\n"
    "  });\n"
    "}\n"
    "</script>\n"
)

_HEAD_CLOSE = re.compile(rb"</head\s*>", re.IGNORECASE)
_HEAD_OPEN = re.compile(rb"<head(\s[^>]*)?>", re.IGNORECASE)
_BODY_CLOSE = re.compile(rb"</body\s*>", re.IGNORECASE)


def is_mail_page_path(norm: str) -> bool:
    """True for ``/mail`` and ``/mail/...`` (normalized path)."""
    p = norm.rstrip("/") or "/"
    return p == "/mail" or p.startswith("/mail/")


def is_html_content_type(value: Optional[str]) -> bool:
    return (value or "").split(";", 1)[0].strip().lower() == "text/html"


def already_injected(html: bytes) -> bool:
    return INJECT_MARKER.encode("ascii") in html


def inject_pwa_html(html: bytes) -> bytes:
    """Inject PWA tags/script into an HTML document. Idempotent."""
    if already_injected(html):
        return html
    head = HEAD_SNIPPET.encode("utf-8")
    m = _HEAD_CLOSE.search(html)
    if m:
        html = html[: m.start()] + head + html[m.start():]
    else:
        m = _HEAD_OPEN.search(html)
        if m:
            html = html[: m.end()] + b"\n    " + head + html[m.end():]
        else:
            html = b"<head>" + head + b"</head>\n" + html
    script = SW_REGISTER_SNIPPET.encode("utf-8")
    closes = list(_BODY_CLOSE.finditer(html))
    if closes:
        i = closes[-1].start()
        html = html[:i] + script + html[i:]
    else:
        html = html + b"\n" + script
    return html


def gunzip_limited(data: bytes, limit: int) -> bytes:
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(data, limit + 1)
    if len(out) > limit or d.unconsumed_tail:
        raise ValueError("decompressed body too large")
    out += d.flush()
    if len(out) > limit:
        raise ValueError("decompressed body too large")
    return out


# ---------------------------------------------------------------- PNG rendering


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def encode_png(width: int, height: int, rows: list[bytes]) -> bytes:
    raw = b"".join(b"\x00" + row for row in rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def _rounded_rect_cov(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float) -> float:
    """Approximate coverage (0..1) via signed distance, in normalized units."""
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    hx, hy = (x1 - x0) / 2 - r, (y1 - y0) / 2 - r
    dx, dy = abs(x - cx) - hx, abs(y - cy) - hy
    outside = ((max(dx, 0.0)) ** 2 + (max(dy, 0.0)) ** 2) ** 0.5
    inside = min(max(dx, dy), 0.0)
    return outside + inside - r  # signed distance


def _seg_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / (vx * vx + vy * vy)))
    return ((wx - t * vx) ** 2 + (wy - t * vy) ** 2) ** 0.5


def _cov(dist: float, aa: float) -> float:
    return max(0.0, min(1.0, 0.5 - dist / aa))


def _mix(a, b, t: float):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _render_icon(size: int) -> bytes:
    """Indigo tile with a white envelope; artwork kept inside the maskable safe zone."""
    # Envelope geometry (normalized 0..1).
    ex0, ey0, ex1, ey1 = 0.22, 0.31, 0.78, 0.69
    er = 0.035
    aa = 1.2 / size
    lw = 0.018  # flap stroke half-width-ish
    rows: list[bytes] = []
    inv = 1.0 / size
    for py in range(size):
        y = (py + 0.5) * inv
        row = bytearray()
        for px in range(size):
            x = (px + 0.5) * inv
            col = _mix(INDIGO_TOP, INDIGO_BOTTOM, (x + y) / 2)
            d = _rounded_rect_cov(x, y, ex0, ey0, ex1, ey1, er)
            env = _cov(d, aa)
            if env > 0:
                body = ENVELOPE
                # Lower fold shading: below the V of the flap use a subtle tint.
                col = _mix(col, body, env)
                # Flap: lines from top corners to center, and from bottom corners up.
                flap = min(
                    _seg_dist(x, y, ex0 + 0.01, ey0 + 0.015, 0.5, 0.515),
                    _seg_dist(x, y, ex1 - 0.01, ey0 + 0.015, 0.5, 0.515),
                )
                folds = min(
                    _seg_dist(x, y, ex0 + 0.01, ey1 - 0.015, 0.41, 0.50),
                    _seg_dist(x, y, ex1 - 0.01, ey1 - 0.015, 0.59, 0.50),
                )
                line = max(_cov(flap - lw, aa), _cov(folds - lw * 0.7, aa))
                # Keep strokes inside the envelope.
                line *= _cov(d + lw, aa)
                if line > 0:
                    col = _mix(col, FLAP_LINE, line)

            row += bytes(int(round(c)) for c in col)
        rows.append(bytes(row))
    return encode_png(size, size, rows)


@lru_cache(maxsize=None)
def icon_png(size: int) -> bytes:
    if size not in (180, 192, 512):
        raise ValueError(f"unsupported icon size {size}")
    return _render_icon(size)


def pwa_response(path: str) -> Optional[tuple[int, str, bytes, dict[str, str]]]:
    """Return ``(status, content_type, body, extra_headers)`` for a PWA asset path, or None."""
    if path == MANIFEST_PATH:
        return 200, MANIFEST_TYPE, manifest_bytes(), {"Cache-Control": "no-cache"}
    if path == SW_PATH:
        return (
            200,
            SW_TYPE,
            service_worker_bytes(),
            {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/mail"},
        )
    if path in ICON_PATHS:
        return 200, PNG_TYPE, icon_png(ICON_PATHS[path]), {"Cache-Control": "public, max-age=86400"}
    return None
