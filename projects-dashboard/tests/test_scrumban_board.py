#!/usr/bin/env python3
"""Unit & integration tests for the 2D Scrumban board."""

from __future__ import annotations

import io
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scrumban_board as sb  # noqa: E402
import server as dashboard_server  # noqa: E402


class _FakeResponse:
    def __init__(self, body: object, headers: dict[str, str] | None = None) -> None:
        self._raw = json.dumps(body).encode("utf-8")
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestScrumbanConfigAndClassification(unittest.TestCase):
    def test_default_config_has_seven_repos(self) -> None:
        cfg = sb.load_config(env={})
        repos = [r["repo"] for r in cfg["repos"]]
        self.assertEqual(
            repos,
            [
                "cvolkernick/personal-workspace",
                "cvolkernick/panamerica-auto-rentals",
                "cvolkernick/booking-engine",
                "cvolkernick/gethelpfrom-ai",
                "cvolkernick/mikrafts",
                "cvolkernick/atlasgo-demo",
                "cvolkernick/1cd-app-stripe",
            ],
        )

    def test_env_repo_allowlist_override(self) -> None:
        cfg_csv = sb.load_config(env={"SCRUMBAN_REPOS": "cvolkernick/mikrafts, cvolkernick/booking-engine"})
        self.assertEqual([r["repo"] for r in cfg_csv["repos"]], ["cvolkernick/mikrafts", "cvolkernick/booking-engine"])
        self.assertEqual(cfg_csv["repos"][0]["default_lane"], "lane:ventures")
        self.assertEqual(cfg_csv["repos"][1]["default_lane"], "lane:panamerica")

        cfg_json = sb.load_config(env={"SCRUMBAN_REPOS": '["cvolkernick/atlasgo-demo"]'})
        self.assertEqual([r["repo"] for r in cfg_json["repos"]], ["cvolkernick/atlasgo-demo"])

    def test_legacy_and_repo_default_lane_mapping(self) -> None:
        # Explicit lane:* wins over legacy and default
        self.assertEqual(sb.classify_lane(["fitdash", "lane:fcc"], default_lane="lane:ventures"), "lane:fcc")
        # Legacy unprefixed labels map cleanly
        self.assertEqual(sb.classify_lane(["fcc"]), "lane:fcc")
        self.assertEqual(sb.classify_lane(["fitdash"]), "lane:fitdash")
        self.assertEqual(sb.classify_lane(["panamerica"]), "lane:panamerica")
        self.assertEqual(sb.classify_lane(["horizon"]), "lane:horizon")
        self.assertEqual(sb.classify_lane(["youtube"]), "lane:growth")
        # Repo default fallback
        self.assertEqual(sb.classify_lane(["bug"], default_lane="lane:panamerica"), "lane:panamerica")
        self.assertEqual(sb.classify_lane(["enhancement"], default_lane="lane:ventures"), "lane:ventures")
        # Unassigned fallback so zero issues are dropped
        self.assertEqual(sb.classify_lane(["random-tag"], default_lane="unassigned"), "unassigned")

    def test_age_warning_thresholds(self) -> None:
        # In Progress: > 48h amber, > 96h red
        self.assertIsNone(sb.compute_age_warning("in_progress", 48.0))
        w1 = sb.compute_age_warning("in_progress", 49.0)
        self.assertIsNotNone(w1)
        assert w1 is not None
        self.assertEqual(w1["level"], "amber")
        self.assertIn("48h", w1["reason"])
        w2 = sb.compute_age_warning("in_progress", 100.0)
        assert w2 is not None
        self.assertEqual(w2["level"], "red")

        # Pending Review: > 7d (168h) amber, > 14d (336h) red
        self.assertIsNone(sb.compute_age_warning("pending_review", 168.0))
        w3 = sb.compute_age_warning("pending_review", 170.0)
        assert w3 is not None
        self.assertEqual(w3["level"], "amber")
        self.assertIn("7d", w3["reason"])
        w4 = sb.compute_age_warning("pending_review", 360.0)
        assert w4 is not None
        self.assertEqual(w4["level"], "red")

        # Ready: > 21d (504h) amber, > 35d (840h) red
        self.assertIsNone(sb.compute_age_warning("ready", 504.0))
        w5 = sb.compute_age_warning("ready", 510.0)
        assert w5 is not None
        self.assertEqual(w5["level"], "amber")
        self.assertIn("21d", w5["reason"])
        w6 = sb.compute_age_warning("ready", 900.0)
        assert w6 is not None
        self.assertEqual(w6["level"], "red")

        # Backlog / Done never trigger age warning
        self.assertIsNone(sb.compute_age_warning("backlog", 2000.0))
        self.assertIsNone(sb.compute_age_warning("done", 2000.0))


class TestScrumbanProjection(unittest.TestCase):
    def test_pr_exclusion_linked_prs_needs_chris_and_wip_counts(self) -> None:
        now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)

        def ago(h: float) -> str:
            return (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")

        cfg = sb.load_config(
            env={"SCRUMBAN_REPOS": "cvolkernick/personal-workspace,cvolkernick/booking-engine"}
        )
        bundles = {
            "cvolkernick/personal-workspace": {
                "open_issues": [
                    # Must be excluded because pull_request is present
                    {
                        "number": 999,
                        "title": "PR disguised as issue",
                        "state": "open",
                        "pull_request": {"url": "https://api.github.com/repos/cvolkernick/personal-workspace/pulls/999"},
                        "labels": [{"name": "status:in-progress"}],
                        "updated_at": ago(2),
                    },
                    {
                        "number": 10,
                        "title": "P2 needs chris item",
                        "state": "open",
                        "labels": [{"name": "needs-chris"}, {"name": "P2"}, {"name": "status:blocked"}],
                        "body": "Decision: Pick option A or B",
                        "updated_at": ago(5),
                    },
                    {
                        "number": 11,
                        "title": "P0 needs chris item",
                        "state": "open",
                        "labels": [{"name": "needs-chris"}, {"name": "P0"}, {"name": "lane:fcc"}, {"name": "status:in-progress"}, {"name": "budget:x-ultra"}, {"name": "est:M"}, {"name": "risk:dangerous"}],
                        "body": "Poker spread: 10% vs 15%",
                        "updated_at": ago(60),
                    },
                    {
                        "number": 12,
                        "title": "Second x-ultra in progress",
                        "state": "open",
                        "labels": [{"name": "lane:platform"}, {"name": "status:in-progress"}, {"name": "budget:x-ultra"}],
                        "updated_at": ago(4),
                    },
                    {
                        "number": 13,
                        "title": "Third x-ultra in progress (over pool limit)",
                        "state": "open",
                        "labels": [{"name": "lane:platform"}, {"name": "status:in-progress"}, {"name": "budget:x-ultra"}],
                        "updated_at": ago(3),
                    },
                ],
                "closed_issues": [
                    {
                        "number": 14,
                        "title": "Closed 2 days ago (included in Done 7d)",
                        "state": "closed",
                        "labels": [{"name": "lane:platform"}],
                        "closed_at": ago(48),
                        "updated_at": ago(48),
                    },
                    {
                        "number": 15,
                        "title": "Closed 10 days ago (excluded from Done 7d)",
                        "state": "closed",
                        "labels": [{"name": "lane:platform"}],
                        "closed_at": ago(240),
                        "updated_at": ago(240),
                    },
                ],
                "open_prs": [
                    {
                        "number": 500,
                        "title": "Fix FCC issue",
                        "html_url": "https://github.com/cvolkernick/personal-workspace/pull/500",
                        "draft": False,
                        "body": "Fixes #11 and Refs cvolkernick/booking-engine#2",
                    }
                ],
                "pr_ci": {500: "success"},
            },
            "cvolkernick/booking-engine": {
                "open_issues": [
                    {
                        "number": 2,
                        "title": "Checkout preview UI",
                        "state": "open",
                        "labels": [{"name": "status:in-progress"}, {"name": "budget:antigravity"}],
                        "updated_at": ago(2),
                    }
                ],
                "closed_issues": [],
                "open_prs": [],
                "pr_ci": {},
            },
        }

        board = sb.project_board(bundles, cfg, now=now)
        card_ids = {c["id"] for c in board["cards"]}
        # PR #999 excluded; old closed #15 excluded; recent closed #14 included
        self.assertNotIn("cvolkernick/personal-workspace#999", card_ids)
        self.assertNotIn("cvolkernick/personal-workspace#15", card_ids)
        self.assertIn("cvolkernick/personal-workspace#14", card_ids)

        # Needs Chris sorted P0 -> P2
        nc = board["needs_chris"]
        self.assertEqual([x["number"] for x in nc], [11, 10])
        self.assertEqual(nc[0]["reason"], "10% vs 15%")
        self.assertEqual(nc[1]["reason"], "Pick option A or B")

        # Linked PR attached to both same-repo #11 and cross-repo booking-engine#2
        by_id = {c["id"]: c for c in board["cards"]}
        self.assertEqual(by_id["cvolkernick/personal-workspace#11"]["linked_prs"][0]["number"], 500)
        self.assertEqual(by_id["cvolkernick/personal-workspace#11"]["linked_prs"][0]["ci_state"], "success")
        self.assertEqual(by_id["cvolkernick/booking-engine#2"]["linked_prs"][0]["number"], 500)
        # Repo default lane applied to booking-engine#2
        self.assertEqual(by_id["cvolkernick/booking-engine#2"]["lane"], "lane:panamerica")

        # Budget WIP breakdown: x-ultra has 3/2 (over), antigravity has 1/2, muse has 0/2
        budgets = board["kpi"]["budgets"]
        self.assertEqual(budgets["x-ultra"]["count"], 3)
        self.assertTrue(budgets["x-ultra"]["over"])
        self.assertEqual(budgets["antigravity"]["count"], 1)
        self.assertFalse(budgets["antigravity"]["over"])
        self.assertEqual(budgets["muse"]["count"], 0)

    def test_needs_chris_empty_returns_zero(self) -> None:
        cfg = sb.load_config(env={"SCRUMBAN_REPOS": "cvolkernick/mikrafts"})
        board = sb.project_board({"cvolkernick/mikrafts": {"open_issues": [], "closed_issues": [], "open_prs": []}}, cfg)
        self.assertEqual(board["needs_chris"], [])
        self.assertEqual(board["kpi"]["total_needs_chris"], 0)


class TestETagAndTTLCache(unittest.TestCase):
    def test_etag_304_and_60s_ttl_cache(self) -> None:
        seen_headers: list[dict[str, str]] = []
        calls = {"count": 0}

        def fake_opener(req: urllib.request.Request, timeout: int = 20) -> _FakeResponse:
            calls["count"] += 1
            hdrs = {k.lower(): v for k, v in req.header_items()}
            seen_headers.append(hdrs)
            if hdrs.get("if-none-match") == 'W/"abc123"':
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, io.BytesIO(b""))
            return _FakeResponse([], headers={"ETag": 'W/"abc123"'})

        fake_time = [100.0]
        client = sb.GitHubETagClient("test-token", opener=fake_opener)
        svc = sb.ScrumbanService(
            client_factory=lambda: client,
            ttl_seconds=60.0,
            clock=lambda: fake_time[0],
            env={"SCRUMBAN_REPOS": "cvolkernick/mikrafts"},
        )

        # 1st call: cold fetch (open_issues, closed_issues, open_prs = 3 requests)
        b1 = svc.get_board(refresh=False)
        self.assertFalse(b1["cache"]["hit"])
        self.assertEqual(calls["count"], 3)
        self.assertEqual(b1["cache"]["etag_hits"], 0)

        # 2nd call at +30s: served from 60s TTL cache (0 network calls)
        fake_time[0] = 130.0
        b2 = svc.get_board(refresh=False)
        self.assertTrue(b2["cache"]["hit"])
        self.assertEqual(calls["count"], 3)

        # 3rd call with manual refresh=True: bypasses TTL, sends If-None-Match -> 304
        b3 = svc.get_board(refresh=True)
        self.assertFalse(b3["cache"]["hit"])
        self.assertEqual(calls["count"], 6)
        self.assertEqual(b3["cache"]["etag_hits"], 3)
        self.assertTrue(any(h.get("if-none-match") == 'W/"abc123"' for h in seen_headers[3:]))

        # 4th call after 60s TTL expires (+70s): re-fetches with ETag -> 304
        fake_time[0] = 200.0
        b4 = svc.get_board(refresh=False)
        self.assertFalse(b4["cache"]["hit"])
        self.assertEqual(b4["cache"]["etag_hits"], 3)


class TestETagCacheBounded(unittest.TestCase):
    """Regression: the ETag cache must not grow without bound (workflow-dashboard leak)."""

    @staticmethod
    def _opener(req: urllib.request.Request, timeout: int = 20) -> _FakeResponse:
        return _FakeResponse([{"number": 1}], headers={"ETag": 'W/"e"'})

    def test_cache_is_capped_when_since_changes_every_refresh(self) -> None:
        client = sb.GitHubETagClient("t", opener=self._opener, etag_cache_max=50)
        for i in range(500):
            # closed-issue URL carries a fresh `since=` timestamp on every refresh
            client.get_json(f"/repos/o/r/issues?state=closed&since=2026-12-21T00%3A{i // 60:02d}%3A{i % 60:02d}Z")
        self.assertLessEqual(len(client._etag_cache), 50)
        self.assertEqual(len(client._etag_cache), 50)

    def test_default_cap_applies(self) -> None:
        client = sb.GitHubETagClient("t", opener=self._opener)
        for i in range(sb.ETAG_CACHE_MAX_ENTRIES + 25):
            client.get_json(f"/repos/o/r/commits/{i:040x}/status")
        self.assertEqual(len(client._etag_cache), sb.ETAG_CACHE_MAX_ENTRIES)

    def test_recently_used_entry_survives_eviction(self) -> None:
        client = sb.GitHubETagClient("t", opener=self._opener, etag_cache_max=3)
        for key in ("a", "b", "c"):
            client.get_json(f"/x/{key}")
        client.get_json("/x/a")  # touch "a" so it becomes most-recently used
        client.get_json("/x/d")  # evicts least-recently used ("b")
        keys = {u.rsplit("/", 1)[-1] for u in client._etag_cache}
        self.assertEqual(keys, {"a", "c", "d"})


class TestServerIntegration(unittest.TestCase):
    def test_http_endpoints(self) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.ProjectsHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/scrumban?fixture=1", timeout=5) as r:
                self.assertEqual(r.status, 200)
                data = json.loads(r.read().decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["repos"]), 7)
                self.assertEqual(len(data["columns"]), 6)
                self.assertEqual(len(data["lanes"]), 8)
                self.assertGreater(len(data["needs_chris"]), 0)

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/scrumban/refresh?fixture=1",
                data=b"{}",
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.status, 200)
                refreshed = json.loads(r.read().decode("utf-8"))
                self.assertTrue(refreshed["ok"])

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/scrumban/", timeout=5) as r:
                self.assertEqual(r.status, 200)
                body = r.read().decode("utf-8")
                self.assertIn("2D Scrumban Board", body)
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestScrumbanPwa(unittest.TestCase):
    """Installable PWA assets for /scrumban/ (manifest, icons, service worker, HTML tags)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.ProjectsHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _get(self, path: str) -> tuple[int, str, bytes, dict]:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(), dict(r.headers)

    def test_manifest(self) -> None:
        status, ctype, body, _ = self._get("/scrumban/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("application/manifest+json"), ctype)
        data = json.loads(body.decode("utf-8"))
        self.assertEqual(data["name"], "Scrumban Board")
        self.assertEqual(data["short_name"], "Scrumban")
        self.assertEqual(data["start_url"], "/scrumban/")
        self.assertEqual(data["scope"], "/scrumban/")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["theme_color"].lower(), "#0b0f14")
        self.assertEqual(data["background_color"].lower(), "#0b0f14")
        sizes = {icon["sizes"] for icon in data["icons"]}
        self.assertIn("192x192", sizes)
        self.assertIn("512x512", sizes)
        for icon in data["icons"]:
            self.assertEqual(icon["type"], "image/png")
            self.assertTrue(icon["src"].startswith("/scrumban/"))

    def test_icons_are_valid_pngs_with_exact_dimensions(self) -> None:
        import struct

        expected = {
            "/scrumban/icon-192.png": (192, 192),
            "/scrumban/icon-512.png": (512, 512),
            "/scrumban/apple-touch-icon.png": (180, 180),
        }
        for path, dims in expected.items():
            status, ctype, body, _ = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertEqual(ctype, "image/png", path)
            self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n", path)
            self.assertEqual(body[12:16], b"IHDR", path)
            self.assertEqual(struct.unpack(">II", body[16:24]), dims, path)

    def test_service_worker(self) -> None:
        status, ctype, body, headers = self._get("/scrumban/sw.js")
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("application/javascript"), ctype)
        self.assertEqual(headers.get("Service-Worker-Allowed"), "/scrumban/")
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        js = body.decode("utf-8")
        self.assertGreater(len(js.strip()), 0)
        self.assertIn("addEventListener('fetch'", js)
        self.assertIn("fetch(req)", js)  # network first
        self.assertIn("caches.match", js)  # offline fallback only
        self.assertIn("/api/scrumban", js)

    def test_html_has_pwa_tags_and_registers_service_worker(self) -> None:
        status, ctype, body, _ = self._get("/scrumban/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn('<link rel="manifest" href="/scrumban/manifest.webmanifest"', html)
        self.assertIn('<meta name="theme-color" content="#0b0f14"', html)
        self.assertIn('<link rel="apple-touch-icon" href="/scrumban/apple-touch-icon.png"', html)
        self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes"', html)
        self.assertIn('<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"', html)
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Scrumban"', html)
        self.assertIn("serviceWorker.register('/scrumban/sw.js'", html)
        self.assertIn("scope: '/scrumban/'", html)


if __name__ == "__main__":
    unittest.main()
