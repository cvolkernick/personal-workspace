"""Bundled app-tree catalog beats a stale LOCAL_WORKSPACE_DIR checkout.

Prod previously preferred ~/personal-workspace/fitness/exercises/catalog.json
when LOCAL_WORKSPACE_DIR was set, so a 19-row work/treasury copy hid
Back Extension (Free Weight) and shrank catalog_available. The server must
read resistance-dashboard's own catalog first.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rt_dashboard.github_client import GitHubError, GitHubLiftClient
from rt_dashboard.nutrition_store import read_nutrition_file
from rt_dashboard.workout_planner import CATALOG_PATH
from rt_dashboard.workout_store import (
    catalog_source_health_fields,
    load_catalog_and_goals,
)
from rt_dashboard.agent_read import build_plan


REQUIRED_AVAILABLE = (
    "back-extension-45",
    "preacher-curl-machine",
    "db-shrugs",
)


def _offline_client(local_dir: str) -> GitHubLiftClient:
    client = GitHubLiftClient(
        token="", local_fallback_dir=local_dir, prefer_local=True
    )
    client.get_file = mock.Mock(side_effect=GitHubError("offline"))
    return client


def _stale_catalog() -> dict:
    return {
        "updated_at": "2026-01-01",
        "notes": "stale 19-row checkout",
        "exercises": [
            {"id": f"stale-{i}", "name": f"Stale {i}", "available": True}
            for i in range(19)
        ],
    }


class BundledCatalogBeatsStaleCheckout(unittest.TestCase):
    def test_stale_19_row_local_checkout_does_not_win(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / CATALOG_PATH
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(_stale_catalog()))
            out = load_catalog_and_goals(_offline_client(d))
        src = out["sources"]["catalog"]
        self.assertIsInstance(src, dict)
        self.assertEqual(src["kind"], "bundled")
        self.assertEqual(src["source"], "bundled")
        self.assertGreaterEqual(src["rows"], 67)
        # Cable Crunch is retired, so the programmed library is one smaller.
        self.assertGreaterEqual(src["available"], 37)
        ids = {e["id"] for e in out["catalog"]["exercises"]}
        self.assertNotIn("stale-0", ids)
        for need in REQUIRED_AVAILABLE:
            self.assertIn(need, ids, need)
            row = next(e for e in out["catalog"]["exercises"] if e["id"] == need)
            self.assertIs(row["available"], True, need)

    def test_source_reports_path_kind_and_md5(self):
        with tempfile.TemporaryDirectory() as d:
            out = load_catalog_and_goals(_offline_client(d))
        src = out["sources"]["catalog"]
        self.assertEqual(src["kind"], "bundled")
        self.assertTrue(str(src["path"]).endswith("fitness/exercises/catalog.json"))
        self.assertRegex(src["md5"], r"^[0-9a-f]{32}$")
        self.assertGreater(src["rows"], 0)

    def test_health_and_plan_expose_sources_catalog(self):
        fields = catalog_source_health_fields()
        info = fields["sources"]["catalog"]
        self.assertEqual(info["kind"], "bundled")
        self.assertTrue(str(info["path"]).endswith("fitness/exercises/catalog.json"))
        data = {
            "workout_store": {
                "plan": {"message": "ok", "context": {"catalog_available": 38}},
                "sources": fields["sources"],
                "goals": {},
            },
            "nutrition_store": {},
            "meta": {},
        }
        body, _ = build_plan(
            data, {"today": {"date": "2026-12-07"}, "week": {"start": None, "end": None}}
        )
        self.assertEqual(body["sources"]["catalog"]["kind"], "bundled")
        self.assertEqual(
            body["week"]["workout_plan"]["context"]["catalog_source"]["kind"],
            "bundled",
        )
        self.assertEqual(
            body["week"]["workout_plan"]["context"]["catalog_available"], 38
        )

    def test_healthz_body_includes_catalog_source(self):
        from api.healthz import healthz_body

        body = healthz_body()
        src = body["sources"]["catalog"]
        self.assertEqual(src["kind"], "bundled")
        self.assertGreaterEqual(src["rows"], 67)
        self.assertIn("md5", src)

    def test_github_miss_is_logged_not_silent(self):
        with tempfile.TemporaryDirectory() as d, self.assertLogs(
            "fitdash.nutrition_store", level="WARNING"
        ) as logs:
            data, src = read_nutrition_file(
                _offline_client(d),
                CATALOG_PATH,
                {"exercises": []},
                prefer_local=False,
            )
        self.assertEqual(src, "default")
        self.assertTrue(any("GitHub read failed" in rec.getMessage() for rec in logs.records))


if __name__ == "__main__":
    unittest.main()
