"""Agent pantry item CRUD: create / edit / delete one ingredient (FitDash MCP inventory tools)."""

from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard import agent_write as aw  # noqa: E402

CHRIS = "chris-google-sub"
INV_TOKEN = "inventory-agent-secret"
READ_TOKEN = "read-agent-secret"


class MemStore(aw.Store):
    def __init__(self, pantry):
        self.pantry = deepcopy(pantry)
        self.audit = []
        super().__init__(load=lambda uid: deepcopy(self.pantry), commit=self._commit)

    def _commit(self, uid, inv, lines):
        self.audit.extend(deepcopy(lines))
        self.pantry = deepcopy(inv)
        return deepcopy(inv)


def pantry():
    return {"ingredients": [
        {"id": "tilapia", "name": "Tilapia", "category": "protein", "in_stock": False, "serving_g": 170},
        {"id": "rice", "name": "Rice", "category": "carb", "stock": "low", "in_stock": True, "qty": 2},
    ]}


class Base(unittest.TestCase):
    def setUp(self):
        self.env = {"FITDASH_INVENTORY_AGENT_TOKEN": INV_TOKEN, "FITDASH_INVENTORY_AGENT_USER_ID": CHRIS,
                    "FITDASH_AGENT_TOKEN": READ_TOKEN}
        import os
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.store = MemStore(pantry())

    def tearDown(self):
        import os
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    @property
    def h(self):
        return {"Authorization": f"Bearer {INV_TOKEN}"}

    def ids(self):
        return [i["id"] for i in self.store.pantry["ingredients"]]

    def row(self, iid):
        return next(i for i in self.store.pantry["ingredients"] if i["id"] == iid)


class CreateTests(Base):
    def test_create_with_stock_qty_unit(self):
        st, out = aw.create_item(self.h, {"name": "MCP Test Beans", "stock": "low", "qty": 3, "unit": "cans"}, self.store)
        self.assertEqual(st, 201, out)
        self.assertEqual(out["item"]["id"], "mcp-test-beans")
        self.assertEqual(out["item"]["stock"], "low")
        self.assertEqual(out["item"]["qty"], 3)
        self.assertEqual(out["item"]["unit"], "cans")
        r = self.row("mcp-test-beans")
        self.assertEqual((r["stock"], r["in_stock"], r["qty"], r["unit"]), ("low", True, 3, "cans"))
        self.assertIn("created", self.store.audit[-1])

    def test_create_defaults_to_in(self):
        st, out = aw.create_item(self.h, {"name": "Oats"}, self.store)
        self.assertEqual(st, 201)
        self.assertEqual(out["item"]["stock"], "in")

    def test_create_duplicate_409(self):
        st, out = aw.create_item(self.h, {"name": "rice"}, self.store)
        self.assertEqual(st, 409)
        self.assertEqual(len(self.ids()), 2)

    def test_create_bad_stock_400(self):
        st, _ = aw.create_item(self.h, {"name": "Oats", "stock": "empty"}, self.store)
        self.assertEqual(st, 400)
        self.assertNotIn("oats", self.ids())

    def test_create_bad_qty_and_unknown_field(self):
        self.assertEqual(aw.create_item(self.h, {"name": "Oats", "qty": -1}, self.store)[0], 400)
        self.assertEqual(aw.create_item(self.h, {"name": "Oats", "price": 2}, self.store)[0], 400)
        self.assertEqual(aw.create_item(self.h, {"name": "  "}, self.store)[0], 400)

    def test_create_requires_inventory_token(self):
        self.assertEqual(aw.create_item({}, {"name": "Oats"}, self.store)[0], 401)
        self.assertEqual(aw.create_item({"Authorization": f"Bearer {READ_TOKEN}"}, {"name": "Oats"}, self.store)[0], 401)
        self.assertNotIn("oats", self.ids())


class EditTests(Base):
    def test_edit_name_stock_qty_unit(self):
        st, out = aw.edit_item(self.h, "rice", {"name": "Brown rice", "stock": "out", "qty": 0, "unit": "lb"}, self.store)
        self.assertEqual(st, 200, out)
        r = self.row("rice")
        self.assertEqual((r["name"], r["stock"], r["in_stock"], r["qty"], r["unit"]), ("Brown rice", "out", False, 0, "lb"))
        self.assertEqual(out["item"]["id"], "rice")

    def test_edit_low_sets_in_stock_true(self):
        aw.edit_item(self.h, "tilapia", {"stock": "LOW"}, self.store)
        r = self.row("tilapia")
        self.assertEqual((r["stock"], r["in_stock"]), ("low", True))

    def test_edit_clear_qty_unit(self):
        aw.edit_item(self.h, "rice", {"unit": "bags"}, self.store)
        aw.edit_item(self.h, "rice", {"qty": None, "unit": None}, self.store)
        r = self.row("rice")
        self.assertNotIn("qty", r)
        self.assertNotIn("unit", r)

    def test_edit_errors(self):
        self.assertEqual(aw.edit_item(self.h, "nope", {"stock": "in"}, self.store)[0], 404)
        self.assertEqual(aw.edit_item(self.h, "rice", {"stock": "gone"}, self.store)[0], 400)
        self.assertEqual(aw.edit_item(self.h, "rice", {}, self.store)[0], 400)
        self.assertEqual(aw.edit_item(self.h, "rice", {"category": "x"}, self.store)[0], 400)
        self.assertEqual(aw.edit_item(self.h, "rice", {"name": "Tilapia"}, self.store)[0], 409)
        self.assertEqual(aw.edit_item({}, "rice", {"stock": "in"}, self.store)[0], 401)
        self.assertEqual(self.row("rice")["stock"], "low")


class DeleteTests(Base):
    def test_delete(self):
        st, out = aw.delete_item(self.h, "Tilapia", self.store, recipe_check=lambda u, i: None)
        self.assertEqual(st, 200, out)
        self.assertEqual(self.ids(), ["rice"])
        self.assertIn("deleted", self.store.audit[-1])

    def test_delete_unknown_404(self):
        st, _ = aw.delete_item(self.h, "nope", self.store, recipe_check=lambda u, i: None)
        self.assertEqual(st, 404)

    def test_delete_in_use_409(self):
        def used(u, i):
            raise ValueError("ingredient in use by recipes: Bowl")
        st, out = aw.delete_item(self.h, "rice", self.store, recipe_check=used)
        self.assertEqual(st, 409)
        self.assertIn("rice", self.ids())

    def test_delete_requires_token(self):
        st, _ = aw.delete_item({"Authorization": f"Bearer {READ_TOKEN}"}, "rice", self.store, recipe_check=lambda u, i: None)
        self.assertEqual(st, 401)
        self.assertIn("rice", self.ids())


class ReadStockTests(unittest.TestCase):
    def test_agent_inventory_exposes_stock_and_unit(self):
        from rt_dashboard.agent_read import build_inventory
        data, _ = build_inventory({"payload": {"ingredients": [
            {"id": "a", "name": "A", "stock": "low", "in_stock": True, "qty": 1, "unit": "cans"},
            {"id": "b", "name": "B", "in_stock": False},
            {"id": "c", "name": "C", "in_stock": True},
        ]}}, [])
        got = {i["id"]: (i["stock"], i["unit"]) for i in data["items"]}
        self.assertEqual(got, {"a": ("low", "cans"), "b": ("out", None), "c": ("in", None)})


if __name__ == "__main__":
    unittest.main()
