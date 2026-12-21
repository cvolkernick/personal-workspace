"""Installable-PWA assets for the standalone 2D Scrumban board (``/scrumban/``).

Everything here is generated from the Python stdlib (``zlib`` + ``struct``), so
the repository stays text-only: no binary PNG files are committed. Icons are
rendered deterministically and cached in memory.

Routes served by ``server.py``:
  GET /scrumban/manifest.webmanifest  -> application/manifest+json
  GET /scrumban/sw.js                 -> application/javascript (network-first SW)
  GET /scrumban/icon-192.png          -> image/png 192x192
  GET /scrumban/icon-512.png          -> image/png 512x512
  GET /scrumban/apple-touch-icon.png  -> image/png 180x180
"""

from __future__ import annotations

import json
import struct
import zlib
from functools import lru_cache

# Dark palette, matching projects-dashboard/scrumban.css (:root).
BG = (0x0B, 0x0F, 0x14)
PANEL = (0x12, 0x1A, 0x22)
BORDER = (0x2A, 0x3A, 0x4A)
TEXT = (0xE7, 0xEE, 0xF5)
ACCENT = (0x5B, 0x9F, 0xD4)
GREEN = (0x3D, 0xD6, 0x8C)
YELLOW = (0xF5, 0xC5, 0x42)
RED = (0xFF, 0x6B, 0x6B)
GLOW = (0x15, 0x20, 0x33)

THEME_COLOR = "#0b0f14"
BACKGROUND_COLOR = "#0b0f14"

MANIFEST_PATH = "/scrumban/manifest.webmanifest"
SW_PATH = "/scrumban/sw.js"
ICON_PATHS = {
    "/scrumban/icon-192.png": 192,
    "/scrumban/icon-512.png": 512,
    "/scrumban/apple-touch-icon.png": 180,
}

MANIFEST_TYPE = "application/manifest+json; charset=utf-8"
SW_TYPE = "application/javascript; charset=utf-8"
PNG_TYPE = "image/png"


def manifest() -> dict:
    return {
        "name": "Scrumban Board",
        "short_name": "Scrumban",
        "description": "Squad 2D Scrumban board over GitHub Issues",
        "id": "/scrumban/",
        "start_url": "/scrumban/",
        "scope": "/scrumban/",
        "display": "standalone",
        "orientation": "any",
        "theme_color": THEME_COLOR,
        "background_color": BACKGROUND_COLOR,
        "icons": [
            {"src": "/scrumban/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/scrumban/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/scrumban/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }


def manifest_bytes() -> bytes:
    return (json.dumps(manifest(), indent=2) + "\n").encode("utf-8")


SERVICE_WORKER_JS = r"""/* Scrumban Board service worker - network-first.
 * Always tries the network first so the board and /api/scrumban* data are never
 * served stale; the cache is only used as a fallback when the network fails
 * (offline). Only same-origin GET requests are handled. */
'use strict';

var CACHE_NAME = 'scrumban-pwa-v1';
var OFFLINE_HTML = '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Scrumban - offline</title><style>body{background:#0b0f14;color:#e7eef5;font-family:system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}</style></head><body><p>Scrumban Board is offline. Reconnect and reload.</p></body></html>';

function inScope(url) {
  var p = url.pathname;
  return p === '/scrumban' || p.indexOf('/scrumban/') === 0 ||
    p === '/scrumban.css' || p === '/scrumban.js' || p === '/favicon.svg' ||
    p === '/api/scrumban' || p.indexOf('/api/scrumban/') === 0;
}

self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) {
        return k.indexOf('scrumban-pwa-') === 0 && k !== CACHE_NAME;
      }).map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (event) {
  var req = event.request;
  if (req.method !== 'GET') return;
  var url;
  try { url = new URL(req.url); } catch (e) { return; }
  if (url.origin !== self.location.origin || !inScope(url)) return;

  event.respondWith(
    fetch(req).then(function (res) {
      if (res && res.ok && res.type === 'basic') {
        var copy = res.clone();
        caches.open(CACHE_NAME).then(function (cache) {
          return cache.put(req, copy);
        }).catch(function () {});
      }
      return res;
    }).catch(function () {
      return caches.match(req).then(function (cached) {
        if (cached) return cached;
        if (req.mode === 'navigate') {
          return new Response(OFFLINE_HTML, {
            status: 503,
            headers: { 'Content-Type': 'text/html; charset=utf-8' }
          });
        }
        return new Response(JSON.stringify({ ok: false, error: 'offline' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' }
        });
      });
    })
  );
});
"""


def service_worker_bytes() -> bytes:
    return SERVICE_WORKER_JS.encode("utf-8")


# ---------------------------------------------------------------- PNG rendering


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def encode_png(width: int, height: int, rows: list[bytes]) -> bytes:
    """Encode RGB rows (each ``width * 3`` bytes) as an 8-bit truecolour PNG."""
    raw = b"".join(b"\x00" + row for row in rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def _rounded_rect_hit(
    x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float
) -> bool:
    if x < x0 or x >= x1 or y < y0 or y >= y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _render_icon(size: int) -> bytes:
    """Dark Scrumban board glyph (3 columns of cards), kept inside the maskable safe zone."""
    cols = 3
    left, right = 0.20, 0.80
    top, bottom = 0.20, 0.80
    gap = 0.035
    col_w = (right - left - gap * (cols - 1)) / cols
    card_gap = 0.03
    col_cards = [
        [(ACCENT, 0.16), (TEXT, 0.12)],
        [(GREEN, 0.20), (YELLOW, 0.11), (TEXT, 0.10)],
        [(RED, 0.13), (ACCENT, 0.17)],
    ]
    header_colours = (ACCENT, GREEN, YELLOW)

    shapes: list[tuple] = []  # (x0, y0, x1, y1, radius, colour)
    for c in range(cols):
        x0 = left + c * (col_w + gap)
        x1 = x0 + col_w
        shapes.append((x0, top, x1, bottom, 0.025, PANEL))
        hy0 = top + 0.025
        hy1 = hy0 + 0.03
        shapes.append((x0 + 0.02, hy0, x1 - 0.02, hy1, 0.012, header_colours[c]))
        y = hy1 + 0.035
        for colour, h in col_cards[c]:
            shapes.append((x0 + 0.02, y, x1 - 0.02, y + h, 0.015, BORDER))
            shapes.append((x0 + 0.02, y, x0 + 0.032, y + h, 0.006, colour))
            y += h + card_gap

    rows: list[bytes] = []
    inv = 1.0 / size
    for py in range(size):
        y = (py + 0.5) * inv
        row = bytearray()
        for px in range(size):
            x = (px + 0.5) * inv
            colour = None
            for sx0, sy0, sx1, sy1, r, col in shapes:
                if _rounded_rect_hit(x, y, sx0, sy0, sx1, sy1, r):
                    colour = col
            if colour is None:
                d = ((x - 0.1) ** 2 + (y + 0.1) ** 2) ** 0.5
                t = max(0.0, 1.0 - d / 1.1) * 0.35
                colour = tuple(int(BG[i] + (GLOW[i] - BG[i]) * t) for i in range(3))
            row += bytes(colour)
        rows.append(bytes(row))
    return encode_png(size, size, rows)


@lru_cache(maxsize=None)
def icon_png(size: int) -> bytes:
    if size not in (180, 192, 512):
        raise ValueError(f"unsupported icon size {size}")
    return _render_icon(size)


def pwa_response(path: str) -> tuple[int, str, bytes, dict[str, str]] | None:
    """Return ``(status, content_type, body, extra_headers)`` for a PWA asset path, or None."""
    if path == MANIFEST_PATH:
        return 200, MANIFEST_TYPE, manifest_bytes(), {"Cache-Control": "no-cache"}
    if path == SW_PATH:
        return (
            200,
            SW_TYPE,
            service_worker_bytes(),
            {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/scrumban/"},
        )
    if path in ICON_PATHS:
        return 200, PNG_TYPE, icon_png(ICON_PATHS[path]), {"Cache-Control": "public, max-age=86400"}
    return None
