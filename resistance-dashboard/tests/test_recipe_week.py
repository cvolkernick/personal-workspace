"""PR 3: saved meal-prep week and read-only GVG grocery list."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from api.workout._util import dispatch_client_route
from rt_dashboard.grocery_list import (
    classify_demand,
    pickup_split_hint,
    saved_week_grocery_payload,
)
from rt_dashboard.recipe_planner import WeekPlanError, generate_week_shopping_plan, load_week_targets
from rt_dashboard.recipe_week import (
    build_agent_grocery,
    generate_week,
    list_weeks,
    read_week,
    respond_agent_grocery,
    save_week,
)
from rt_dashboard.recipe_week_store import ENSURE_RECIPE_WEEKS_SQL, MemoryWeekStore, reset_memory_store
from rt_dashboard.recipe_store import load_nourish_doc, load_nourish_recipes

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "week-grocery-test-token"

TARGETS = {
    "payload": {
        "calories": 2100.0,
        "protein_g": 210.0,
        "carbs_g": 180.0,
        "fat_g": 55.0,
        "fiber_g": 35.0,
        "sugar_g": 50.0,
    },
    "updated_at": "2026-12-30T00:00:00Z",
    "source": "turso",
}


def _inventory():
    foods = []
    for food in load_nourish_doc().get("foods") or []:
        row = dict(food)
        row["in_stock"] = False
        row["qty"] = None
        foods.append(row)
    return {"ingredients": foods}


def _recipes():
    return load_nourish_recipes(_inventory())


class WeekBuildAndSave(unittest.TestCase):
    def setUp(self):
        reset_memory_store()
        self.store = MemoryWeekStore()
        self.inv = _inventory()
        self.recipes = _recipes()

    def test_week_build_has_seven_days_two_cook_days_and_daily_totals(self):
        plan = generate_week_shopping_plan(
            self.inv,
            {
                "calories": 2100.0,
                "protein_g": 210.0,
                "carbs_g": 180.0,
                "fat_g": 55.0,
                "fiber_g": 35.0,
                "sugar_g": 50.0,
            },
            self.recipes,
            week_start="2026-12-28",
        )
        self.assertEqual(len(plan["days"]), 7)
        self.assertEqual(len(plan["cooking_batches"]), 2)
        self.assertEqual(plan["cook_days"][0], 0)
        self.assertGreaterEqual(plan["cook_days"][1], 3)
        for day in plan["days"]:
            self.assertTrue(day["meals"])
            self.assertIn("calories", day["totals"])
            self.assertIn("protein_g", day["vs_targets"])
            self.assertIsNotNone(day["totals"]["calories"])
            self.assertIsNotNone(day["totals"]["protein_g"])
        self.assertFalse(plan["writes_stock"])
        self.assertFalse(plan["wrote_food_log"])
        self.assertTrue(plan["frozen_recipe_quantities"])

    def test_save_read_and_list_round_trip(self):
        saved = save_week(
            "chris",
            {"action": "save", "week_start": "2026-12-28"},
            inventory=self.inv,
            recipes=self.recipes,
            targets_record=TARGETS,
            store=self.store,
        )
        self.assertEqual(saved["status"], "saved")
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(len(saved["days"]), 7)
        got = read_week("chris", "2026-12-28", store=self.store)
        self.assertEqual(got["plan_revision"], 1)
        listed = list_weeks("chris", store=self.store)
        self.assertEqual(listed["weeks"][0]["week_start"], "2026-12-28")
        frozen = got["frozen_recipe_quantities"]
        rid = next(iter(frozen))
        frozen[rid]["ingredients"][0]["grams_batch"] = 1
        again = read_week("chris", "2026-12-28", store=self.store)
        self.assertNotEqual(again["frozen_recipe_quantities"][rid]["ingredients"][0]["grams_batch"], 1)

    def test_targets_unavailable_returns_error(self):
        with self.assertRaises(WeekPlanError) as ctx:
            load_week_targets("chris", {"payload": TARGETS["payload"], "source": "file"})
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        self.assertEqual(ctx.exception.status, 409)
        with mock.patch(
            "rt_dashboard.recipe_import.load_applied_targets",
            side_effect=__import__("rt_dashboard.recipe_import", fromlist=["RecipeImportError"]).RecipeImportError(
                "Applied nutrition targets are unavailable.",
                error="targets_unavailable",
                status=409,
            ),
        ):
            with self.assertRaises(WeekPlanError) as live:
                generate_week(
                    "chris",
                    {"week_start": "2026-12-28"},
                    inventory=self.inv,
                    recipes=self.recipes,
                )
        self.assertEqual(live.exception.error, "targets_unavailable")

    def test_missing_macro_is_not_counted_as_zero(self):
        inv = {
            "ingredients": [
                {
                    "id": "mystery-protein",
                    "name": "Mystery protein",
                    "serving_g": 100,
                    "protein_g": 20,
                    "carbs_g": 0,
                    "fat_g": 1,
                    "in_stock": False,
                }
            ]
        }
        recipes = [
            {
                "id": "mystery-bowl",
                "name": "Mystery bowl",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "mystery-protein", "grams_batch": 150}],
                "instructions": ["Cook it."],
                "fridge_days": 3,
            }
        ]
        with self.assertRaises(WeekPlanError) as ctx:
            generate_week_shopping_plan(
                inv,
                {
                    "calories": 2100.0,
                    "protein_g": 210.0,
                    "carbs_g": 180.0,
                    "fat_g": 55.0,
                },
                recipes,
                week_start="2026-12-28",
            )
        self.assertEqual(ctx.exception.error, "no_recipes")


class ClassifyDemandUnits(unittest.TestCase):
    def test_unitless_qty_is_check_and_not_subtracted(self):
        demand = {
            "chicken-breast": {
                "ingredient_id": "chicken-breast",
                "name": "Chicken breast",
                "recipe_grams": 500,
            }
        }
        inventory = {
            "ingredients": [
                {
                    "id": "chicken-breast",
                    "name": "Chicken breast",
                    "in_stock": True,
                    "qty": 5,
                    "unit": None,
                }
            ]
        }
        lines = classify_demand(demand, inventory)
        row = lines[0]
        self.assertEqual(row["status"], "check")
        self.assertEqual(row["section"], "check")
        self.assertIsNone(row["pantry_deducted_g"])
        self.assertEqual(row["grams_needed"], 500)
        self.assertEqual(row["net_grams"], 500)
        self.assertEqual(row["pantry_on_hand"], 5)

    def test_gram_qty_is_subtracted(self):
        demand = {
            "brown-rice": {
                "ingredient_id": "brown-rice",
                "name": "Brown rice",
                "recipe_grams": 250,
            }
        }
        inventory = {
            "ingredients": [
                {
                    "id": "brown-rice",
                    "name": "Brown rice",
                    "in_stock": True,
                    "qty": 100,
                    "unit": "g",
                }
            ]
        }
        row = classify_demand(demand, inventory)[0]
        self.assertEqual(row["status"], "buy")
        self.assertEqual(row["pantry_deducted_g"], 100)
        self.assertEqual(row["net_grams"], 150)


class GroceryPayload(unittest.TestCase):
    def setUp(self):
        reset_memory_store()
        self.store = MemoryWeekStore()
        self.inv = _inventory()
        self.recipes = _recipes()
        self.saved = save_week(
            "chris",
            {"action": "save", "week_start": "2026-12-28"},
            inventory=self.inv,
            recipes=self.recipes,
            targets_record=TARGETS,
            store=self.store,
        )

    def test_payload_shape_check_status_and_split(self):
        pantry = {
            "ingredients": [
                {
                    "id": "boneless-skinless-chicken-breast",
                    "name": "Boneless skinless chicken breast",
                    "in_stock": True,
                    "qty": 5,
                    "unit": None,
                },
                {
                    "id": "brown-rice",
                    "name": "Brown rice",
                    "in_stock": True,
                    "qty": 100,
                    "unit": "g",
                },
            ]
        }
        payload = saved_week_grocery_payload(
            self.saved,
            pantry,
            pantry_as_of="2026-12-17T00:00:00Z",
        )
        self.assertEqual(payload["week_start"], "2026-12-28")
        self.assertEqual(payload["plan_revision"], 1)
        self.assertTrue(payload["generated_at"])
        self.assertEqual(payload["store"]["city"], "Lehigh Acres")
        self.assertTrue(payload["lines"])
        for line in payload["lines"]:
            for key in (
                "item",
                "quantity",
                "grams_needed",
                "venue",
                "status",
            ):
                self.assertIn(key, line)
            self.assertIn(line["venue"], ("walmart", "costco", "other"))
        chicken = next(
            (
                row
                for row in payload["lines"]
                if row["ingredient_id"] == "boneless-skinless-chicken-breast"
            ),
            None,
        )
        self.assertIsNotNone(chicken)
        self.assertEqual(chicken["status"], "check")
        self.assertIsNone(chicken["pantry_deducted_g"])
        self.assertEqual(chicken["net_grams"], chicken["grams_needed"])
        rice = next(row for row in payload["buy"] if row["ingredient_id"] == "brown-rice")
        self.assertEqual(rice["pantry_deducted_g"], 100)
        self.assertLess(rice["net_grams"], rice["grams_needed"])
        self.assertEqual(rice["venue"], "costco")
        self.assertEqual(chicken["venue"], "costco")
        banana = next((row for row in payload["buy"] if row["ingredient_id"] == "banana"), None)
        if banana is not None:
            self.assertEqual(banana["venue"], "walmart")
        self.assertIsNotNone(payload["estimated_total"])
        self.assertTrue(payload["estimated_total_is_estimate"])
        self.assertGreater(payload["estimated_line_count"], 0)
        self.assertTrue(payload["pickup_split"]["based_on_estimates"])
        for row in payload["buy"]:
            self.assertEqual(row["price_source"], "estimate")
        self.assertFalse(payload["writes_stock"])
        self.assertFalse(payload["writes_cart"])
        self.assertFalse(payload["writes_hold"])
        self.assertFalse(payload["wrote_food_log"])
        if payload["estimated_total"] > 50:
            self.assertEqual(payload["pickup_split"]["pickups"], 2)
            self.assertEqual(payload["pickup_split"]["dropped"], [])
            assigned = set(payload["pickup_split"]["pickup_1"]) | set(payload["pickup_split"]["pickup_2"])
            buy_ids = {row["ingredient_id"] for row in payload["buy"]}
            self.assertTrue(buy_ids <= assigned)

    def test_over_50_split_never_drops_food(self):
        lines = [
            {"ingredient_id": "oats", "item": "Oats", "status": "buy"},
            {"ingredient_id": "brown-rice", "item": "Brown rice", "status": "buy"},
            {"ingredient_id": "chicken", "item": "Chicken breast", "status": "buy"},
            {"ingredient_id": "broccoli", "item": "Broccoli", "status": "buy"},
        ]
        split = pickup_split_hint(lines, 72.5)
        self.assertTrue(split["needed"])
        self.assertEqual(split["pickups"], 2)
        self.assertEqual(split["dropped"], [])
        assigned = set(split["pickup_1"]) | set(split["pickup_2"])
        self.assertEqual(assigned, {"oats", "brown-rice", "chicken", "broccoli"})

    def test_fallback_prices_are_marked_estimate(self):
        payload = saved_week_grocery_payload(self.saved, {"ingredients": []})
        self.assertTrue(payload["buy"])
        for row in payload["buy"]:
            self.assertEqual(row["price_source"], "estimate")
            self.assertIsNotNone(row["estimated_price"])
        self.assertTrue(payload["estimated_total_is_estimate"])
        self.assertEqual(payload["estimated_line_count"], len(payload["buy"]))
        self.assertTrue(payload["pickup_split"]["based_on_estimates"])

        posted = {
            row["ingredient_id"]: [
                {
                    "offer_id": f"walmart:{row['ingredient_id']}",
                    "name": row["item"],
                    "price": 1.25,
                    "venue": "walmart",
                }
            ]
            for row in payload["buy"]
        }
        live = saved_week_grocery_payload(self.saved, {"ingredients": []}, offers=posted)
        self.assertTrue(live["buy"])
        for row in live["buy"]:
            self.assertEqual(row["price_source"], "offer")
        self.assertFalse(live["estimated_total_is_estimate"])
        self.assertEqual(live["estimated_line_count"], 0)
        self.assertFalse(live["pickup_split"]["based_on_estimates"])

    def test_missing_price_is_flagged_not_zero(self):
        payload = saved_week_grocery_payload(
            self.saved,
            {"ingredients": []},
            offers={"oats": [{"offer_id": "walmart:oats", "name": "Oats", "venue": "walmart"}]},
        )
        oats = next((row for row in payload["buy"] if row["ingredient_id"] == "oats"), None)
        if oats is not None:
            self.assertIn("price_missing", oats["flags"])
            self.assertIsNone(oats["estimated_price"])
            self.assertIsNone(payload["estimated_total"])
            self.assertIn("oats", payload["price_missing"])


class GroceryAuthAndWrites(unittest.TestCase):
    def setUp(self):
        reset_memory_store()
        self.store = MemoryWeekStore()
        save_week(
            "chris",
            {"action": "save", "week_start": "2026-12-28"},
            inventory=_inventory(),
            recipes=_recipes(),
            targets_record=TARGETS,
            store=self.store,
        )

    def test_agent_grocery_requires_token(self):
        with mock.patch.dict(os.environ, {"FITDASH_AGENT_TOKEN": TOKEN}, clear=False):
            status, body = respond_agent_grocery({}, "week=2026-12-28", store=self.store, user_id="chris", inventory=_inventory())
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "auth_required")

    def test_week_endpoints_require_auth(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            status, body = dispatch_client_route({}, "", "GET", path="/api/recipes/week")
            self.assertEqual(status, 401)
            self.assertEqual(body["error"], "auth_required")
            status, body = dispatch_client_route(
                {}, "", "POST", payload={"action": "save", "week_start": "2026-12-28"}, path="/api/recipes/week"
            )
            self.assertEqual(status, 401)
            status, body = dispatch_client_route({}, "week=2026-12-28", "GET", path="/api/agent/grocery")
            self.assertEqual(status, 401)

    def test_grocery_get_writes_nothing(self):
        headers = {"Authorization": f"Bearer {TOKEN}"}
        with mock.patch.dict(os.environ, {"FITDASH_AGENT_TOKEN": TOKEN}, clear=False), mock.patch(
            "rt_dashboard.inventory_store.persist_inventory"
        ) as persist, mock.patch(
            "rt_dashboard.inventory_store.persist_inventory_result"
        ) as persist_result, mock.patch(
            "rt_dashboard.restock_cart.save_hold"
        ) as save_hold, mock.patch(
            "rt_dashboard.recipe_store.log_recipe_servings"
        ) as log_recipe:
            status, body = respond_agent_grocery(
                headers,
                "week=2026-12-28&venue=walmart",
                store=self.store,
                user_id="chris",
                inventory=_inventory(),
                pantry_as_of="2026-12-17T00:00:00Z",
            )
        self.assertEqual(status, 200)
        persist.assert_not_called()
        persist_result.assert_not_called()
        save_hold.assert_not_called()
        log_recipe.assert_not_called()
        self.assertFalse(body["writes_stock"])
        self.assertFalse(body["writes_cart"])
        self.assertFalse(body["writes_hold"])
        self.assertFalse(body["wrote_food_log"])
        self.assertEqual(body["week_start"], "2026-12-28")

    def test_build_agent_grocery_uses_saved_week_only(self):
        payload = build_agent_grocery(
            week="2026-12-28",
            user_id="chris",
            store=self.store,
            inventory=_inventory(),
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["plan_revision"], 1)


class SchemaAndDocs(unittest.TestCase):
    def test_ddl_is_additive(self):
        self.assertIn("CREATE TABLE IF NOT EXISTS nutrition_recipe_weeks", ENSURE_RECIPE_WEEKS_SQL)
        self.assertNotIn("DROP TABLE", ENSURE_RECIPE_WEEKS_SQL)
        self.assertNotIn("ALTER TABLE", ENSURE_RECIPE_WEEKS_SQL)
        for col in (
            "user_id",
            "week_start",
            "revision",
            "status",
            "target_snapshot",
            "days",
            "cooking_batches",
            "frozen_recipe_quantities",
        ):
            self.assertIn(col, ENSURE_RECIPE_WEEKS_SQL)

    def test_vercel_rewrites(self):
        vercel = (ROOT / "vercel.json").read_text(encoding="utf-8")
        self.assertIn("/api/recipes/week", vercel)
        self.assertIn("/api/agent/grocery", vercel)

    def test_import_ui_stays_inside_existing_recipes_card(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        start = html.find('id="recipes-section"')
        end = html.find("</section>", start)
        section = html[start:end]
        self.assertIn('id="recipe-import"', section)
        self.assertIn('id="recipe-form"', section)
        self.assertIn('id="recipes-list"', section)


class ReadWithoutTable(unittest.TestCase):
    def test_get_without_table_returns_no_saved_week_and_creates_nothing(self):
        from rt_dashboard.recipe_week_store import TursoWeekStore

        statements = []

        class _Conn:
            def execute(self, sql, params=()):
                statements.append(str(sql))
                raise RuntimeError("no such table: nutrition_recipe_weeks")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        store = TursoWeekStore()
        with mock.patch.dict(os.environ, {"FITDASH_AGENT_TOKEN": TOKEN}, clear=False), mock.patch(
            "rt_dashboard.recipe_week_store._turso",
            return_value=(lambda: _Conn(), lambda: True),
        ):
            self.assertIsNone(store.get("chris", "2026-12-28", saved_only=True))
            self.assertIsNone(store.latest_saved("chris"))
            self.assertEqual(store.list_weeks("chris"), [])
            status, body = respond_agent_grocery(
                {"Authorization": f"Bearer {TOKEN}"},
                "week=2026-12-28",
                store=store,
                user_id="chris",
                inventory=_inventory(),
            )
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")
        joined = "\n".join(statements).upper()
        self.assertNotIn("CREATE TABLE", joined)
        self.assertTrue(statements)
        self.assertTrue(all("SELECT" in sql.upper() for sql in statements))

    def test_db_error_is_not_treated_as_missing_week(self):
        from rt_dashboard.recipe_week import respond_week
        from rt_dashboard.recipe_week_store import TursoWeekStore

        class _Conn:
            def execute(self, sql, params=()):
                raise RuntimeError("database is locked")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        store = TursoWeekStore()
        with mock.patch(
            "rt_dashboard.recipe_week_store._turso",
            return_value=(lambda: _Conn(), lambda: True),
        ):
            with self.assertRaises(RuntimeError):
                store.get("chris", "2026-12-28")
            with self.assertRaises(RuntimeError):
                store.latest_saved("chris")
            with self.assertRaises(RuntimeError):
                store.list_weeks("chris")
            with self.assertRaises(RuntimeError):
                store.next_revision("chris", "2026-12-28")
            status, body = respond_week(
                "chris",
                method="GET",
                query="week=2026-12-28",
                store=store,
            )
        self.assertEqual(status, 500)
        self.assertEqual(body["ok"], False)
        self.assertEqual(body["error"], "week_store_error")
        self.assertNotEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
