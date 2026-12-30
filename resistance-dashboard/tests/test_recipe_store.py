"""Recipes: servings math, coach compose, drift, shopping, logs (#692)."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from rt_dashboard.recipe_store import (
    IngredientInUseError,
    RecipeNotADishError,
    add_recipe_logs_to_consumed,
    assert_ingredient_not_in_use,
    attach_recipes_to_plan,
    coach_preparation_steps,
    compose_from_meal_items,
    _line_macros,
    compute_recipe_macros,
    create_dish_from_items,
    dish_yield_label,
    fingerprint_ingredients,
    get_recipe,
    is_dish,
    list_recipes,
    mark_recipes_stale_for_ingredient,
    name_from_items,
    normalize_recipe,
    present_recipe,
    recipe_logs_as_food_entries,
    recipes_using_ingredient,
    require_dish,
    scale_servings,
    servings_of_dish_label,
    shopping_from_plans,
    upsert_recipe,
)


def _inv(*rows):
    return {"ingredients": list(rows)}


CHICKEN = {
    "id": "chicken",
    "name": "Chicken",
    "serving_g": 170,
    "calories": 280,
    "protein_g": 52,
    "carbs_g": 0,
    "fat_g": 6,
    "stock": "in",
}
RICE = {
    "id": "rice",
    "name": "Rice",
    "serving_g": 150,
    "calories": 200,
    "protein_g": 4,
    "carbs_g": 44,
    "fat_g": 0.5,
    "stock": "out",
}


class ComposeAndMacros(unittest.TestCase):
    def test_compose_uses_portion_g_as_batch(self):
        items = [
            {"id": "chicken", "name": "Chicken", "portion_g": 170},
            {"id": "rice", "name": "Rice", "portion_g": 150},
        ]
        rec = compose_from_meal_items(items, yield_servings=1)
        self.assertEqual(rec["source"], "coach")
        self.assertEqual(rec["yield_servings"], 1.0)
        self.assertEqual(rec["name"], "Chicken + Rice")
        ids = [x["ingredient_id"] for x in rec["ingredients"]]
        self.assertEqual(ids, ["chicken", "rice"])
        self.assertEqual(rec["ingredients"][0]["grams_batch"], 170)

    def test_does_not_invent_grams(self):
        rec = compose_from_meal_items(
            [{"id": "mystery", "name": "Mystery"}], yield_servings=1
        )
        self.assertEqual(rec["ingredients"], [])

    def test_per_serving_is_batch_divided_by_yield(self):
        rec = normalize_recipe(
            {
                "name": "Prep",
                "yield_servings": 4,
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 680}],
            }
        )
        computed = compute_recipe_macros(rec, _inv(CHICKEN))
        self.assertEqual(computed["ingredients"][0]["per_serving_g"], 170)
        # 680g / 170g serving / 4 = 1 serving of chicken macros
        self.assertEqual(computed["macros_per_serving"]["protein_g"], 52)
        self.assertEqual(computed["macros_batch"]["protein_g"], 208)

    def test_scale_fractional_servings(self):
        rec = normalize_recipe(
            {
                "name": "Bowl",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
            }
        )
        scaled = scale_servings(rec, 1.5, _inv(CHICKEN))
        self.assertEqual(scaled["servings"], 1.5)
        self.assertEqual(scaled["macros"]["protein_g"], 78)  # 52 * 1.5
        self.assertEqual(scaled["ingredients"][0]["grams"], 255)

    def test_missing_ingredient_marks_stale_no_invented_macros(self):
        rec = normalize_recipe(
            {
                "name": "Gone",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "deleted", "grams_batch": 100}],
            }
        )
        computed = compute_recipe_macros(rec, _inv(CHICKEN))
        self.assertTrue(computed["stale"])
        self.assertEqual(computed["stale_ingredient_ids"], ["deleted"])
        self.assertEqual(computed["macros_per_serving"]["calories"], 0)

    def test_normalize_retains_import_source_metadata(self):
        rec = normalize_recipe(
            {
                "name": "Imported bowl",
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
                "instructions": ["Cook the chicken."],
                "source_url": "https://example.com/bowl",
                "import_id": "imp-1",
            }
        )
        self.assertEqual(rec["source_url"], "https://example.com/bowl")
        self.assertEqual(rec["import_id"], "imp-1")
        self.assertEqual(rec["instructions"], ["Cook the chicken."])

    def test_honest_line_macros_leave_missing_fiber_unset(self):
        chicken = dict(CHICKEN)
        chicken.pop("fiber_g", None)
        honest = _line_macros(
            {"ingredient_id": "chicken", "grams_batch": 170},
            chicken,
            1,
            honest_missing=True,
        )
        self.assertIsNone(honest["fiber_g"])
        self.assertIn("fiber_g", honest["missing_macros"])
        legacy = _line_macros(
            {"ingredient_id": "chicken", "grams_batch": 170},
            chicken,
            1,
        )
        self.assertEqual(legacy["protein_g"], 52)

    def test_saved_import_keeps_missing_macros_incomplete(self):
        broccoli = {
            "id": "broccoli",
            "name": "Broccoli",
            "serving_g": 100,
            "calories": 35,
            "protein_g": 2.4,
            "carbs_g": 7.2,
            "fat_g": 0.4,
            "fiber_g": 3.3,
        }
        imported = normalize_recipe(
            {
                "name": "Imported broccoli",
                "import_id": "imp-1",
                "source_url": "https://example.com/broccoli",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "broccoli", "grams_batch": 80}],
                "instructions": ["Steam the broccoli."],
            }
        )
        computed = compute_recipe_macros(imported, _inv(broccoli))
        self.assertIsNone(computed["macros_per_serving"]["sugar_g"])
        self.assertIsNone(computed["macros_batch"]["sugar_g"])
        self.assertTrue(computed["macros_incomplete"])
        self.assertIn("sugar_g", computed["missing_macros"])
        self.assertNotEqual(computed["macros_per_serving"]["sugar_g"], 0)

        existing = normalize_recipe(
            {
                "name": "Broccoli side",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "broccoli", "grams_batch": 80}],
                "instructions": ["Steam the broccoli."],
            }
        )
        legacy = compute_recipe_macros(existing, _inv(broccoli))
        self.assertEqual(legacy["macros_per_serving"]["calories"], 28.0)
        self.assertEqual(legacy["macros_per_serving"]["sugar_g"], 0.0)
        self.assertNotIn("macros_incomplete", legacy)

    def test_fingerprint_stable_across_5g_rounding(self):
        a = [{"ingredient_id": "chicken", "grams_batch": 172}]
        b = [{"ingredient_id": "chicken", "grams_batch": 168}]
        self.assertEqual(
            fingerprint_ingredients(a, 1), fingerprint_ingredients(b, 1)
        )


class DriftAndShopping(unittest.TestCase):
    def test_recipes_using_ingredient(self):
        recs = [
            normalize_recipe(
                {
                    "id": "r1",
                    "name": "Bowl",
                    "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
                }
            ),
            normalize_recipe(
                {
                    "id": "r2",
                    "name": "Rice only",
                    "ingredients": [{"ingredient_id": "rice", "grams_batch": 150}],
                }
            ),
        ]
        hit = recipes_using_ingredient(recs, "chicken")
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["id"], "r1")
        self.assertEqual(recipes_using_ingredient(recs, "missing"), [])

    def test_ingredient_in_use_error_code(self):
        recs = [
            normalize_recipe(
                {
                    "id": "r1",
                    "name": "Bowl",
                    "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
                }
            )
        ]
        err = IngredientInUseError("chicken", recs)
        self.assertEqual(err.error_code, "ingredient_in_use")
        self.assertIn("Bowl", str(err))

    def test_shopping_restock_out_or_low_only(self):
        rec = compute_recipe_macros(
            normalize_recipe(
                {
                    "id": "r1",
                    "name": "Bowl",
                    "yield_servings": 1,
                    "ingredients": [
                        {"ingredient_id": "chicken", "grams_batch": 170},
                        {"ingredient_id": "rice", "grams_batch": 150},
                    ],
                }
            ),
            _inv(CHICKEN, RICE),
        )
        plan = {
            "meals": [
                {"recipe_id": "r1", "servings": 2, "recipe": rec},
            ]
        }
        lines = shopping_from_plans([plan], _inv(CHICKEN, RICE), [rec])
        ids = [x["id"] for x in lines]
        self.assertIn("rice", ids)
        self.assertIn("chicken", ids)
        rice = next(x for x in lines if x["id"] == "rice")
        chicken = next(x for x in lines if x["id"] == "chicken")
        self.assertEqual(rice["action"], "buy")
        self.assertEqual(rice["grams"], 120)
        self.assertIn("dry", rice["reason"])
        self.assertEqual(chicken["action"], "check")
        self.assertEqual(chicken["reason"], "have (qty unknown), check")


class LogsAndAttach(unittest.TestCase):
    def test_log_rows_look_like_food_logs(self):
        rows = recipe_logs_as_food_entries(
            [
                {
                    "date": "2026-09-14",
                    "name": "Bowl",
                    "servings": 1.5,
                    "recipe_id": "r1",
                    "macros": {"calories": 420, "protein_g": 78, "carbs_g": 66, "fat_g": 9},
                }
            ]
        )
        self.assertEqual(rows[0]["source"], "fitdash_recipe")
        self.assertEqual(rows[0]["serving_label"], "1.5 servings of Bowl")
        self.assertEqual(rows[0]["protein_g"], 78)

    def test_consumed_adds_recipe_logs(self):
        consumed = {"calories": 100, "protein_g": 10, "carbs_g": 5, "fat_g": 1}
        out = add_recipe_logs_to_consumed(
            consumed,
            [{"macros": {"calories": 50, "protein_g": 20, "carbs_g": 0, "fat_g": 2}}],
        )
        self.assertEqual(out["calories"], 150)
        self.assertEqual(out["protein_g"], 30)
        self.assertEqual(out["recipe_log_count"], 1)

    def test_attach_reuses_fingerprint(self):
        items = [{"id": "chicken", "name": "Chicken", "portion_g": 170}]
        meal = {"label": "Next meal", "items": items}
        plan = {"meals": [meal]}
        saved = {
            "id": "abc123",
            "name": "Chicken",
            "fingerprint": compose_from_meal_items(items)["fingerprint"],
            "yield_servings": 1,
            "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
            "instructions": ["Grill until 165F."],
        }
        with mock.patch(
            "rt_dashboard.recipe_store.get_recipe", return_value=None
        ), mock.patch(
            "rt_dashboard.recipe_store.find_recipe_by_fingerprint",
            return_value=saved,
        ), mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe"
        ) as upsert:
            out = attach_recipes_to_plan(plan, _inv(CHICKEN), "sub-1")
        upsert.assert_not_called()
        self.assertEqual(out["meals"][0]["recipe_id"], "abc123")
        self.assertEqual(out["meals"][0]["servings"], 1.0)

    def test_attach_skips_when_no_measurable_ingredients(self):
        plan = {"meals": [{"label": "Next meal", "items": [{"name": "Mystery"}]}]}
        out = attach_recipes_to_plan(plan, _inv(), "sub-1")
        self.assertIsNone(out["meals"][0].get("recipe_id"))

    def test_name_from_items(self):
        self.assertEqual(name_from_items([{"name": "A"}]), "A")
        self.assertEqual(
            name_from_items([{"name": "A"}, {"name": "B"}]), "A + B"
        )
        self.assertEqual(
            name_from_items([{"name": "A"}, {"name": "B"}, {"name": "C"}]),
            "A, B + 1 more",
        )


class DishNotGrouping(unittest.TestCase):
    def test_grouping_without_method_is_not_a_dish(self):
        rec = normalize_recipe(
            {
                "name": "Chicken + Rice",
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
            }
        )
        self.assertFalse(is_dish(rec))
        with self.assertRaises(RecipeNotADishError) as ctx:
            require_dish(rec)
        self.assertEqual(ctx.exception.error_code, "recipe_not_a_dish")

    def test_smoothie_with_method_is_a_dish(self):
        rec = normalize_recipe(
            {
                "name": "Berry protein smoothie",
                "yield_servings": 2,
                "ingredients": [{"ingredient_id": "banana", "grams_batch": 240}],
                "instructions": ["Blend until smooth.", "Chill 10 minutes."],
            }
        )
        self.assertTrue(is_dish(rec))
        require_dish(rec)
        computed = compute_recipe_macros(rec, _inv())
        self.assertTrue(computed["is_dish"])
        self.assertEqual(
            computed["yield_label"],
            "Makes 2 servings of Berry protein smoothie",
        )
        self.assertEqual(
            dish_yield_label(rec),
            "Makes 2 servings of Berry protein smoothie",
        )

    def test_log_label_is_servings_of_dish(self):
        rows = recipe_logs_as_food_entries(
            [
                {
                    "date": "2026-09-14",
                    "name": "Lentil soup",
                    "servings": 1,
                    "recipe_id": "r1",
                    "macros": {"calories": 320, "protein_g": 18, "carbs_g": 40, "fat_g": 6},
                }
            ]
        )
        self.assertEqual(rows[0]["name"], "Lentil soup")
        self.assertEqual(rows[0]["serving_label"], "1 serving of Lentil soup")
        self.assertEqual(
            servings_of_dish_label(1.5, "Lentil soup"),
            "1.5 servings of Lentil soup",
        )

    def test_attach_reuses_dish_fingerprint(self):
        items = [{"id": "chicken", "name": "Chicken", "portion_g": 170}]
        meal = {"label": "Next meal", "items": items}
        plan = {"meals": [meal]}
        saved = {
            "id": "abc123",
            "name": "Grilled chicken",
            "fingerprint": compose_from_meal_items(items)["fingerprint"],
            "yield_servings": 1,
            "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
            "instructions": ["Season chicken.", "Grill until 165F."],
        }
        with mock.patch(
            "rt_dashboard.recipe_store.get_recipe", return_value=None
        ), mock.patch(
            "rt_dashboard.recipe_store.find_recipe_by_fingerprint",
            return_value=saved,
        ), mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe"
        ) as upsert:
            out = attach_recipes_to_plan(plan, _inv(CHICKEN), "sub-1")
        upsert.assert_not_called()
        self.assertEqual(out["meals"][0]["recipe_id"], "abc123")
        self.assertEqual(out["meals"][0]["recipe_name"], "Grilled chicken")
        self.assertTrue(out["meals"][0]["is_dish"])

    def test_attach_does_not_wrap_loose_items_as_recipe(self):
        items = [
            {"id": "chicken", "name": "Chicken", "portion_g": 170},
            {"id": "rice", "name": "Rice", "portion_g": 150},
        ]
        plan = {"meals": [{"label": "Next meal", "items": items}]}
        with mock.patch(
            "rt_dashboard.recipe_store.get_recipe", return_value=None
        ), mock.patch(
            "rt_dashboard.recipe_store.find_recipe_by_fingerprint",
            return_value=None,
        ), mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe"
        ) as upsert:
            out = attach_recipes_to_plan(plan, _inv(CHICKEN, RICE), "sub-1")
        upsert.assert_not_called()
        self.assertIsNone(out["meals"][0].get("recipe_id"))
        self.assertFalse(out["meals"][0].get("is_dish"))
        self.assertEqual(len(out["meals"][0]["items"]), 2)

    def test_attach_skips_instructionless_fingerprint(self):
        items = [{"id": "chicken", "name": "Chicken", "portion_g": 170}]
        grouping = {
            "id": "old-group",
            "name": "Chicken + Rice",
            "fingerprint": compose_from_meal_items(items)["fingerprint"],
            "yield_servings": 1,
            "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
            "instructions": [],
        }
        plan = {"meals": [{"label": "Next meal", "items": items}]}
        with mock.patch(
            "rt_dashboard.recipe_store.get_recipe", return_value=None
        ), mock.patch(
            "rt_dashboard.recipe_store.find_recipe_by_fingerprint",
            return_value=grouping,
        ), mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe"
        ) as upsert:
            out = attach_recipes_to_plan(plan, _inv(CHICKEN), "sub-1")
        upsert.assert_not_called()
        self.assertIsNone(out["meals"][0].get("recipe_id"))
        self.assertFalse(out["meals"][0].get("is_dish"))


def _recipe_row(user_id, payload):
    return {
        "user_id": user_id,
        "id": payload["id"],
        "payload": json.dumps(payload, separators=(",", ":")),
        "updated_at": payload.get("updated_at") or "2026-09-01T00:00:00Z",
    }


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _RecipeStore:
    def __init__(self, rows, *, fail_delete=False):
        self.rows = list(rows)
        self.fail_delete = fail_delete

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        text = " ".join(str(sql).split()).upper()
        if text.startswith("CREATE"):
            return _Cursor([])
        if text.startswith("SELECT") and "AND ID = ?" in text:
            uid, rid = params
            hit = [r for r in self.rows if r["user_id"] == uid and r["id"] == rid]
            return _Cursor([{"payload": r["payload"]} for r in hit])
        if text.startswith("SELECT"):
            uid = params[0]
            hit = [r for r in self.rows if r["user_id"] == uid]
            return _Cursor([{"id": r["id"], "payload": r["payload"]} for r in hit])
        if text.startswith("DELETE"):
            if self.fail_delete:
                raise RuntimeError("delete failed")
            uid, rid = params
            self.rows = [
                r for r in self.rows if not (r["user_id"] == uid and r["id"] == rid)
            ]
            return _Cursor([])
        if "INSERT" in text:
            uid, rid, payload, updated = params
            self.rows = [
                r for r in self.rows if not (r["user_id"] == uid and r["id"] == rid)
            ]
            self.rows.append(
                {
                    "user_id": uid,
                    "id": rid,
                    "payload": payload,
                    "updated_at": updated,
                }
            )
            return _Cursor([])
        raise AssertionError(text)


def _stored(store, recipe_id):
    raw = next(r["payload"] for r in store.rows if r["id"] == recipe_id)
    return json.loads(raw)


class PhantomGroupingRemoval(unittest.TestCase):
    """#929: logged-plate groupings must not block ingredient removal."""

    def setUp(self):
        self.dish = {
            "id": "dish1",
            "name": "Overnight oats",
            "yield_servings": 1,
            "ingredients": [
                {"ingredient_id": "oats", "grams_batch": 40},
                {"ingredient_id": "milk", "grams_batch": 200},
            ],
            "instructions": ["Mix and chill overnight."],
            "source": "user",
            "created_at": "2026-09-01T00:00:00Z",
            "updated_at": "2026-09-01T00:00:00Z",
            "stale": False,
            "stale_ingredient_ids": [],
        }
        self.grouping = {
            "id": "grp1",
            "name": "Men's Vitamins, Natural Berry Flavor + Oats",
            "yield_servings": 1,
            "ingredients": [
                {"ingredient_id": "vit", "grams_batch": 1},
                {"ingredient_id": "oats", "grams_batch": 40},
            ],
            "instructions": [],
            "source": "user",
            "created_at": "2026-09-02T00:00:00Z",
            "updated_at": "2026-09-02T00:00:00Z",
            "stale": False,
            "stale_ingredient_ids": [],
        }
        self.store = _RecipeStore(
            [_recipe_row("sub-1", self.dish), _recipe_row("sub-1", self.grouping)]
        )
        self.patches = [
            mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=True),
            mock.patch("rt_dashboard.turso_http.connect", return_value=self.store),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_grouping_does_not_block_removal_and_is_deleted(self):
        assert_ingredient_not_in_use("sub-1", "vit")
        self.assertEqual([r["id"] for r in self.store.rows], ["dish1"])
        kept = _stored(self.store, "dish1")
        self.assertEqual(kept["ingredients"], self.dish["ingredients"])
        self.assertEqual(kept["instructions"], self.dish["instructions"])
        self.assertEqual(kept["name"], "Overnight oats")

    def test_dish_still_blocks_and_lists_only_the_dish(self):
        with self.assertRaises(IngredientInUseError) as ctx:
            assert_ingredient_not_in_use("sub-1", "oats")
        names = [r.get("name") for r in ctx.exception.recipes]
        self.assertEqual(names, ["Overnight oats"])
        self.assertNotIn("Men's Vitamins, Natural Berry Flavor + Oats", names)
        listed, src = list_recipes("sub-1")
        self.assertEqual(src, "turso")
        self.assertEqual([r["name"] for r in listed], ["Overnight oats"])
        self.assertTrue(all(r.get("is_dish") for r in listed))
        self.assertEqual([r["id"] for r in self.store.rows], ["dish1"])

    def test_blank_steps_are_a_grouping(self):
        self.grouping["instructions"] = ["", "  "]
        self.store.rows = [
            _recipe_row("sub-1", self.dish),
            _recipe_row("sub-1", self.grouping),
        ]
        listed, _src = list_recipes("sub-1")
        self.assertEqual([r["id"] for r in listed], ["dish1"])
        self.assertEqual([r["id"] for r in self.store.rows], ["dish1"])

    def test_delete_failure_still_hides_grouping_from_block_and_list(self):
        self.store.fail_delete = True
        assert_ingredient_not_in_use("sub-1", "vit")
        listed, _src = list_recipes("sub-1")
        self.assertEqual([r["name"] for r in listed], ["Overnight oats"])
        self.assertEqual(sorted(r["id"] for r in self.store.rows), ["dish1", "grp1"])

    def test_get_drops_grouping(self):
        self.assertIsNone(get_recipe("sub-1", "grp1"))
        self.assertEqual([r["id"] for r in self.store.rows], ["dish1"])
        loaded = get_recipe("sub-1", "dish1")
        self.assertEqual(loaded["name"], "Overnight oats")
        self.assertEqual(loaded["instructions"], ["Mix and chill overnight."])

    def test_upsert_refuses_instructionless_without_writing(self):
        before = list(self.store.rows)
        with self.assertRaises(RecipeNotADishError) as ctx:
            upsert_recipe(
                "sub-1",
                {
                    "name": "Men's Vitamins, Natural Berry Flavor, Oats + 1 more",
                    "ingredients": [
                        {"ingredient_id": "vit", "grams_batch": 1},
                        {"ingredient_id": "oats", "grams_batch": 40},
                    ],
                },
            )
        self.assertEqual(ctx.exception.error_code, "recipe_not_a_dish")
        with self.assertRaises(RecipeNotADishError):
            upsert_recipe(
                "sub-1",
                {
                    "name": "Vitamins + Oats",
                    "ingredients": [{"ingredient_id": "vit", "grams_batch": 1}],
                    "instructions": [],
                },
                require_method=False,
            )
        self.assertEqual(len(self.store.rows), len(before))

    def test_upsert_saves_a_dish_and_stale_mark_keeps_it(self):
        saved = upsert_recipe(
            "sub-1",
            {
                "name": "Berry smoothie",
                "yield_servings": 2,
                "ingredients": [{"ingredient_id": "vit", "grams_batch": 1}],
                "instructions": ["Blend until smooth."],
            },
        )
        self.assertTrue(saved["is_dish"])
        self.assertEqual(saved["instructions"], ["Blend until smooth."])
        n = mark_recipes_stale_for_ingredient("sub-1", "vit")
        self.assertEqual(n, 1)
        stale = _stored(self.store, saved["id"])
        self.assertTrue(stale["stale"])
        self.assertIn("vit", stale["stale_ingredient_ids"])
        self.assertEqual(stale["instructions"], ["Blend until smooth."])
        self.assertNotIn("grp1", [r["id"] for r in self.store.rows])


class PreparedDishCreation(unittest.TestCase):
    """#1069: a recipe is a method over the real batch, not a named pile."""

    def test_create_writes_ordered_steps_for_the_real_batch(self):
        items = [
            {"id": "chicken", "name": "Chicken", "portion_g": 170},
            {"id": "rice", "name": "Rice", "portion_g": 150},
        ]
        rec = create_dish_from_items(items, inventory=_inv(CHICKEN, RICE))
        self.assertTrue(is_dish(rec))
        self.assertIsNotNone(present_recipe(rec))
        steps = rec["instructions"]
        self.assertGreaterEqual(len(steps), 3)
        self.assertTrue(steps[0].startswith("Measure"))
        self.assertTrue(steps[-1].startswith("Portion"))
        blob = " ".join(steps)
        self.assertIn("170g Chicken", blob)
        self.assertIn("150g Rice", blob)
        self.assertIn("165F", blob)
        self.assertEqual(rec["ingredients"][0]["grams_batch"], 170)
        self.assertEqual(rec["ingredients"][1]["grams_batch"], 150)
        low = blob.lower()
        for banned in ("olive", "salt", "butter", "garlic", "onion", "oil", "water"):
            self.assertNotIn(banned, low)

    def test_rice_only_does_not_invent_a_poultry_temp(self):
        rec = create_dish_from_items(
            [{"id": "rice", "name": "Rice", "portion_g": 150}],
            inventory=_inv(RICE),
        )
        blob = " ".join(rec["instructions"])
        self.assertIn("150g Rice", blob)
        self.assertNotIn("165", blob)
        self.assertNotIn("Chicken", blob)
        self.assertEqual(rec["ingredients"][0]["grams_batch"], 150)

    def test_servings_quantity_is_not_turned_into_grams(self):
        rec = create_dish_from_items(
            [{"id": "eggs", "name": "Eggs", "servings": 2}]
        )
        self.assertEqual(rec["ingredients"], [{"ingredient_id": "eggs", "servings_batch": 2}])
        blob = " ".join(rec["instructions"])
        self.assertIn("2 servings Eggs", blob)
        self.assertNotIn("g Eggs", blob)

    def test_grouping_is_not_presented_or_saved(self):
        draft = compose_from_meal_items(
            [{"id": "chicken", "name": "Chicken", "portion_g": 170}]
        )
        self.assertEqual(draft["instructions"], [])
        self.assertFalse(is_dish(draft))
        self.assertIsNone(present_recipe(draft))
        empty = create_dish_from_items([{"name": "Mystery"}])
        self.assertFalse(is_dish(empty))
        self.assertIsNone(present_recipe(empty))

    def test_stale_method_is_not_presented_as_current(self):
        stale = {
            "name": "Bowl",
            "instructions": ["Use 170g Chicken."],
            "instructions_stale": True,
            "ingredients": [{"ingredient_id": "chicken", "grams_batch": 200}],
        }
        shown = present_recipe(stale)
        self.assertEqual(shown["instructions"], [])
        self.assertEqual(shown["stale_instructions"], ["Use 170g Chicken."])

    def test_explicit_method_is_kept_and_grams_stay(self):
        rec = create_dish_from_items(
            [{"id": "oats", "name": "Oats", "portion_g": 40}],
            instructions=["Mix and chill overnight."],
        )
        self.assertEqual(rec["instructions"], ["Mix and chill overnight."])
        self.assertEqual(rec["ingredients"][0]["grams_batch"], 40)

    def test_coach_steps_do_not_change_when_lines_are_empty(self):
        self.assertEqual(coach_preparation_steps("Soup", []), [])


class PreparedDishSave(PhantomGroupingRemoval):
    def test_coach_save_fills_steps_from_inventory_names(self):
        saved = upsert_recipe(
            "sub-1",
            {
                "name": "Chicken + Rice",
                "source": "coach",
                "yield_servings": 1,
                "ingredients": [
                    {"ingredient_id": "chicken", "grams_batch": 170},
                    {"ingredient_id": "rice", "grams_batch": 150},
                ],
            },
            inventory=_inv(CHICKEN, RICE),
        )
        blob = " ".join(saved["instructions"])
        self.assertTrue(saved["is_dish"])
        self.assertFalse(saved["instructions_stale"])
        self.assertIn("170g Chicken", blob)
        self.assertIn("150g Rice", blob)
        self.assertEqual(saved["ingredients"][0]["grams_batch"], 170)
        self.assertEqual(saved["ingredients"][1]["grams_batch"], 150)
        self.assertIsNotNone(present_recipe(saved))

    def test_ingredient_edit_regenerates_instead_of_keeping_old_steps(self):
        saved = upsert_recipe(
            "sub-1",
            {
                "name": "Chicken",
                "source": "user",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
                "instructions": ["Blend until smooth."],
            },
            inventory=_inv(CHICKEN),
        )
        self.assertEqual(saved["instructions"], ["Blend until smooth."])
        edited = upsert_recipe(
            "sub-1",
            {
                "id": saved["id"],
                "name": "Chicken",
                "source": "user",
                "yield_servings": 1,
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 200}],
                "instructions": ["Blend until smooth."],
            },
            inventory=_inv(CHICKEN),
        )
        blob = " ".join(edited["instructions"])
        self.assertIn("200g Chicken", blob)
        self.assertNotIn("170g", blob)
        self.assertNotIn("Blend until smooth.", edited["instructions"])
        self.assertEqual(edited["ingredients"][0]["grams_batch"], 200)
        self.assertFalse(edited["instructions_stale"])

    def test_rewritten_method_that_cites_the_new_batch_is_kept(self):
        saved = upsert_recipe(
            "sub-1",
            {
                "name": "Chicken",
                "source": "user",
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 170}],
                "instructions": ["Grill 170g Chicken."],
            },
            inventory=_inv(CHICKEN),
        )
        edited = upsert_recipe(
            "sub-1",
            {
                "id": saved["id"],
                "name": "Chicken",
                "source": "user",
                "ingredients": [{"ingredient_id": "chicken", "grams_batch": 200}],
                "instructions": ["Grill 200g Chicken until done."],
            },
            inventory=_inv(CHICKEN),
        )
        self.assertEqual(edited["instructions"], ["Grill 200g Chicken until done."])
        self.assertEqual(edited["ingredients"][0]["grams_batch"], 200)


if __name__ == "__main__":
    unittest.main()
