"""MCP ingredient inventory tools: list/read, create, edit, delete (HTTP mocked)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import inventory_tools as inv  # noqa: E402

READ = "read-token-aaa"
WRITE = "write-token-bbb"


@pytest.fixture(autouse=True)
def _tokens(monkeypatch, tmp_path):
    monkeypatch.delenv("FITDASH_INVENTORY_AGENT_TOKEN", raising=False)
    f = tmp_path / "invtok"
    f.write_text(WRITE)
    monkeypatch.setenv("FITDASH_INVENTORY_AGENT_TOKEN_FILE", str(f))


PANTRY = {"ok": True, "generated_at": "t", "data": {"updated_at": "u", "items": [
    {"id": "tilapia", "name": "Tilapia", "stock": "out", "in_stock": False, "qty": None, "unit": None},
    {"id": "rice", "name": "Rice", "stock": "low", "in_stock": True, "qty": 2, "unit": "lb"},
    {"id": "oats", "name": "Oats", "in_stock": True, "qty": None},
]}}


class Recorder:
    def __init__(self, responses):
        self.responses = responses
        self.seen = []

    def __call__(self, req):
        self.seen.append(req)
        key = (req.method, req.url.path)
        status, body = self.responses.get(key, (200, {"ok": True}))
        return httpx.Response(status, json=body)


def client(rec):
    return inv.InventoryClient("https://fitdash.test", None, 5, lambda: READ, transport=httpx.MockTransport(rec))


def test_list_all_reports_stock_flags_and_unit():
    rec = Recorder({("GET", "/api/agent/inventory"): (200, PANTRY)})
    out = client(rec).list_ingredients()
    assert out["count"] == 3
    assert {i["id"]: i["stock"] for i in out["items"]} == {"tilapia": "out", "rice": "low", "oats": "in"}
    assert out["stock_counts"] == {"in": 1, "low": 1, "out": 1}
    assert next(i for i in out["items"] if i["id"] == "rice")["unit"] == "lb"
    assert rec.seen[0].headers["authorization"] == f"Bearer {READ}"


def test_list_filters_and_read_one():
    rec = Recorder({("GET", "/api/agent/inventory"): (200, PANTRY)})
    c = client(rec)
    assert [i["id"] for i in c.list_ingredients(stock="LOW")["items"]] == ["rice"]
    assert [i["id"] for i in c.list_ingredients(query="oat")["items"]] == ["oats"]
    assert c.list_ingredients(ingredient_id="tilapia")["items"][0]["name"] == "Tilapia"
    with pytest.raises(inv.InventoryToolError, match="not found"):
        c.list_ingredients(ingredient_id="nope")
    with pytest.raises(inv.InventoryToolError, match="in, low, out"):
        c.list_ingredients(stock="empty")


def test_create_sends_fields_with_inventory_token():
    rec = Recorder({("POST", "/api/agent/inventory/items"): (201, {"ok": True, "item": {"id": "beans"}})})
    out = client(rec).create_ingredient("Beans", stock="Low", qty=3, unit=" cans ")
    assert out["item"]["id"] == "beans"
    req = rec.seen[0]
    assert req.headers["authorization"] == f"Bearer {WRITE}"
    assert json.loads(req.content) == {"name": "Beans", "updated_by": "mcp", "stock": "low", "qty": 3, "unit": "cans"}


def test_create_validation():
    c = client(Recorder({}))
    with pytest.raises(inv.InventoryToolError, match="name"):
        c.create_ingredient(" ")
    with pytest.raises(inv.InventoryToolError, match="stock"):
        c.create_ingredient("Beans", stock="some")
    with pytest.raises(inv.InventoryToolError, match="qty"):
        c.create_ingredient("Beans", qty=-2)
    with pytest.raises(inv.InventoryToolError, match="unit"):
        c.create_ingredient("Beans", unit="x" * 25)


def test_create_conflict_surfaces_error():
    rec = Recorder({("POST", "/api/agent/inventory/items"): (409, {"ok": False, "error": "conflict", "message": "ingredient already exists"})})
    with pytest.raises(inv.InventoryToolError, match="409.*already exists"):
        client(rec).create_ingredient("Rice")


def test_edit_partial_and_clear():
    rec = Recorder({("PATCH", "/api/agent/inventory/items/rice"): (200, {"ok": True, "item": {"id": "rice"}})})
    c = client(rec)
    c.edit_ingredient("rice", stock="out", qty=0)
    assert json.loads(rec.seen[-1].content) == {"updated_by": "mcp", "stock": "out", "qty": 0}
    c.edit_ingredient("rice", name="Brown rice", unit="bags")
    assert json.loads(rec.seen[-1].content) == {"updated_by": "mcp", "name": "Brown rice", "unit": "bags"}
    c.edit_ingredient("rice", clear_qty=True, clear_unit=True)
    assert json.loads(rec.seen[-1].content) == {"updated_by": "mcp", "qty": None, "unit": None}
    assert rec.seen[-1].headers["authorization"] == f"Bearer {WRITE}"


def test_edit_validation_and_404():
    c = client(Recorder({}))
    with pytest.raises(inv.InventoryToolError, match="nothing to change"):
        c.edit_ingredient("rice")
    with pytest.raises(inv.InventoryToolError, match="stock"):
        c.edit_ingredient("rice", stock="yes")
    with pytest.raises(inv.InventoryToolError, match="ingredient_id"):
        c.edit_ingredient("", stock="in")
    rec = Recorder({("PATCH", "/api/agent/inventory/items/nope"): (404, {"ok": False, "error": "not_found", "message": "ingredient not found"})})
    with pytest.raises(inv.InventoryToolError, match="404"):
        client(rec).edit_ingredient("nope", stock="in")


def test_delete():
    rec = Recorder({("DELETE", "/api/agent/inventory/items/beans"): (200, {"ok": True, "deleted": {"id": "beans"}})})
    out = client(rec).delete_ingredient("beans")
    assert out["deleted"]["id"] == "beans"
    assert rec.seen[0].method == "DELETE"
    rec2 = Recorder({("DELETE", "/api/agent/inventory/items/rice"): (409, {"ok": False, "error": "ingredient_in_use", "message": "in use"})})
    with pytest.raises(inv.InventoryToolError, match="409"):
        client(rec2).delete_ingredient("rice")


def test_401_names_token_without_leaking():
    rec = Recorder({("POST", "/api/agent/inventory/items"): (401, {"ok": False})})
    with pytest.raises(inv.InventoryToolError) as e:
        client(rec).create_ingredient("Beans")
    assert "inventory agent token" in str(e.value)
    assert WRITE not in str(e.value) and READ not in str(e.value)


def test_live_server_registers_inventory_tools():
    pytest.importorskip("mcp")
    spec = importlib.util.spec_from_file_location("fitdash_live_server", HERE / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import asyncio
    names = {t.name for t in asyncio.run(mod.mcp.list_tools())}
    assert {"list_ingredients", "create_ingredient", "edit_ingredient", "delete_ingredient"} <= names
