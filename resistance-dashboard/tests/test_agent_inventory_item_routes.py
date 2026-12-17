"""HTTP routes for agent pantry item CRUD (POST create, PATCH edit, DELETE delete)."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from copy import deepcopy
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server as fitdash_server  # noqa: E402
from rt_dashboard import agent_write  # noqa: E402

READ = "read-agent-dummy"
WRITE = "inventory-agent-dummy"
CHRIS = "chris-google-sub-dummy"


def _pantry():
    return {"ingredients": [
        {"id": "oats", "name": "Oats", "in_stock": True, "stock": "in", "qty": 2},
        {"id": "rice", "name": "Rice", "in_stock": True, "stock": "low", "qty": 1},
    ]}


class ItemRoutesHttp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.audit = Path(self.tmp.name) / "audit.jsonl"
        self.mem = {"inv": _pantry()}
        mem = self.mem

        def commit(uid, inv, lines, _factory=None):
            agent_write.append_audit_jsonl(lines, self.audit)
            mem["inv"] = deepcopy(inv)
            return deepcopy(inv)

        self._patches = [
            mock.patch.dict("os.environ", {
                "FITDASH_AGENT_TOKEN": READ, "FITDASH_INVENTORY_AGENT_TOKEN": WRITE,
                "FITDASH_INVENTORY_AGENT_USER_ID": CHRIS, "FITDASH_SERVICE_LOOPBACK": "1",
                "FITDASH_INVENTORY_AUDIT_PATH": str(self.audit)}),
            mock.patch.object(fitdash_server, "load_dashboard_data", return_value={"meta": {}, "health": {}}),
            mock.patch.object(fitdash_server, "_auth_required", return_value=True),
            mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=False),
            mock.patch("rt_dashboard.dashboard_cache.load_health_cache", return_value=(None, None, {})),
            mock.patch("rt_dashboard.inventory_store.load_workspace_inventory",
                       side_effect=lambda: (deepcopy(mem["inv"]), "fitness/nutrition/inventory.json")),
            mock.patch.object(agent_write, "_default_commit", side_effect=commit),
            mock.patch("rt_dashboard.recipe_store.assert_ingredient_not_in_use", return_value=None),
        ]
        for p in self._patches:
            p.start()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), fitdash_server.DashboardHandler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for p in reversed(self._patches):
            p.stop()
        self.tmp.cleanup()

    def req(self, method, path, token=None, body=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        if token:
            r.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def ids(self):
        return [i["id"] for i in self.mem["inv"]["ingredients"]]

    def test_full_lifecycle_create_read_edit_delete(self):
        st, out = self.req("POST", "/api/agent/inventory/items", WRITE,
                           {"name": "MCP Test Beans", "stock": "low", "qty": 3, "unit": "cans"})
        self.assertEqual(st, 201, out)
        st, body = self.req("GET", "/api/agent/inventory", READ)
        self.assertEqual(st, 200)
        row = next(i for i in body["data"]["items"] if i["id"] == "mcp-test-beans")
        self.assertEqual((row["stock"], row["qty"], row["unit"]), ("low", 3, "cans"))

        st, out = self.req("PATCH", "/api/agent/inventory/items/mcp-test-beans", WRITE,
                           {"name": "MCP Test Black Beans", "stock": "out", "qty": 0, "unit": "bags"})
        self.assertEqual(st, 200, out)
        self.assertEqual((out["item"]["name"], out["item"]["stock"], out["item"]["qty"], out["item"]["unit"]),
                         ("MCP Test Black Beans", "out", 0, "bags"))

        st, out = self.req("DELETE", "/api/agent/inventory/items/mcp-test-beans", WRITE)
        self.assertEqual(st, 200, out)
        self.assertEqual(self.ids(), ["oats", "rice"])
        st, body = self.req("GET", "/api/agent/inventory", READ)
        self.assertNotIn("mcp-test-beans", [i["id"] for i in body["data"]["items"]])
        self.assertEqual(len(self.audit.read_text().splitlines()), 3)

    def test_auth_and_errors(self):
        p = "/api/agent/inventory/items"
        self.assertEqual(self.req("POST", p, None, {"name": "X"})[0], 401)
        self.assertEqual(self.req("POST", p, READ, {"name": "X"})[0], 401)
        self.assertEqual(self.req("PATCH", p + "/rice", READ, {"stock": "in"})[0], 401)
        self.assertEqual(self.req("DELETE", p + "/rice", None)[0], 401)
        self.assertEqual(self.req("POST", p, WRITE, {"name": "Rice"})[0], 409)
        self.assertEqual(self.req("PATCH", p + "/nope", WRITE, {"stock": "in"})[0], 404)
        self.assertEqual(self.req("PATCH", p + "/rice", WRITE, {"stock": "maybe"})[0], 400)
        self.assertEqual(self.req("DELETE", p + "/nope", WRITE)[0], 404)
        self.assertEqual(self.ids(), ["oats", "rice"])
        self.assertFalse(self.audit.exists())


if __name__ == "__main__":
    unittest.main()
