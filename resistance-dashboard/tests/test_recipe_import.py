"""Recipe import preview/save. Fixtures only — no network."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
import socket
from unittest import mock

from api.auth.session_util import SESSION_COOKIE, make_session
from api.workout._util import dispatch_client_route
from rt_dashboard.inventory_store import load_inventory_readonly
from rt_dashboard.recipe_import import (
    load_applied_targets,
    BLOCKED_MESSAGE,
    ENSURE_RECIPE_IMPORTS_SQL,
    MAX_IMPORT_BODY_BYTES,
    MemoryImportStore,
    RecipeImportError,
    add_new_ingredients_out_of_stock,
    applied_targets_from_record,
    assert_public_http_url,
    build_preview,
    compute_preview_macros,
    extract_jsonld_recipe,
    fetch_public_url,
    fit_lines_to_targets,
    fill_missing_fiber_sugar,
    lookup_usda,
    match_pantry_or_nourish,
    parse_ingredient_line,
    parse_plain_recipe_text,
    pantry_check_line,
    resolve_ingredient_line,
    save_import,
    usda_food_to_ingredient,
)
from rt_dashboard.recipe_store import _line_macros, normalize_recipe

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
JSONLD = (FIX / "recipe_import_jsonld.html").read_text(encoding="utf-8")
PLAIN = (FIX / "recipe_import_plain.txt").read_text(encoding="utf-8")
USDA_CHICKEN = json.loads((FIX / "recipe_import_usda_chicken.json").read_text(encoding="utf-8"))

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

CHICKEN = {
    "id": "chicken-breast",
    "name": "chicken breast",
    "serving_g": 100,
    "calories": 165,
    "protein_g": 31,
    "carbs_g": 0,
    "fat_g": 3.6,
    "fiber_g": 0,
    "sugar_g": 0,
    "qty": 5,
    "unit": None,
    "stock": "in",
    "in_stock": True,
}
RICE = {
    "id": "brown-rice",
    "name": "brown rice",
    "serving_g": 100,
    "calories": 123,
    "protein_g": 2.7,
    "carbs_g": 25.6,
    "fat_g": 1.0,
    "fiber_g": 1.6,
    "sugar_g": 0.2,
    "qty": 400,
    "unit": "g",
    "stock": "in",
    "in_stock": True,
}
BROCCOLI = {
    "id": "broccoli",
    "name": "broccoli",
    "serving_g": 100,
    "calories": 35,
    "protein_g": 2.4,
    "carbs_g": 7.2,
    "fat_g": 0.4,
    "fiber_g": 3.3,
    # sugar_g intentionally absent
    "stock": "out",
    "in_stock": False,
}
OIL = {
    "id": "olive-oil",
    "name": "olive oil",
    "serving_g": 100,
    "calories": 884,
    "protein_g": 0,
    "carbs_g": 0,
    "fat_g": 100,
    "fiber_g": 0,
    "sugar_g": 0,
    "stock": "in",
    "in_stock": True,
}


def _inv(*rows):
    return {"ingredients": list(rows)}


def _public_dns(host, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


class ExtractFixtures(unittest.TestCase):
    def test_jsonld_page(self):
        rec = extract_jsonld_recipe(JSONLD)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["name"], "Chicken Rice Bowl")
        self.assertEqual(rec["yield_servings"], 2.0)
        self.assertEqual(len(rec["ingredient_lines"]), 3)
        self.assertIn("chicken breast", rec["ingredient_lines"][0])

    def test_plain_text(self):
        rec = parse_plain_recipe_text(PLAIN)
        self.assertEqual(rec["name"], "Garlic Chicken Skillet")
        self.assertEqual(rec["yield_servings"], 2.0)
        self.assertEqual(len(rec["ingredient_lines"]), 3)
        self.assertTrue(rec["instructions"])

    def test_imported_name_strips_hashtags_and_extra_whitespace(self):
        from rt_dashboard.recipe_import import clean_recipe_name

        self.assertEqual(clean_recipe_name("Banana   Egg  Pancakes  #breakfast #easy"), "Banana Egg Pancakes")
        rec = parse_plain_recipe_text(
            "Banana Egg Pancakes   #mealprep\nServes 2\nIngredients\n2 eggs\n1 banana\nMethod\nCook."
        )
        self.assertEqual(rec["name"], "Banana Egg Pancakes")

    def test_edit_keeps_the_users_recipe_name(self):
        store = MemoryImportStore()
        edited = build_preview(
            "chris",
            {
                "import_id": "imp-edit",
                "name": "Chris's pancakes #keep",
                "yield_servings": 2,
                "ingredients": [{"name": "2 eggs", "grams_batch": 100}],
            },
            inventory=_inv(CHICKEN),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertEqual(edited["preview"]["name"], "Chris's pancakes #keep")

    def test_jsonld_preview_uses_fixture_not_network(self):
        store = MemoryImportStore()
        writes = []

        def boom(*_a, **_k):
            writes.append("fetch")
            raise AssertionError("network fetch")

        with mock.patch("rt_dashboard.recipe_import.socket.getaddrinfo", side_effect=_public_dns):
            out = build_preview(
                "chris",
                {"url": "https://example.com/chicken-rice"},
                inventory=_inv(CHICKEN, RICE, BROCCOLI),
                targets_record=TARGETS,
                store=store,
                fetch=lambda url, timeout: (200, {}, JSONLD.encode("utf-8"), None),
                usda_search=lambda name: None,
                nourish_foods=[],
            )
        self.assertTrue(out["ok"])
        preview = out["preview"]
        self.assertEqual(preview["extraction_stage"], "jsonld")
        self.assertEqual(preview["name"], "Chicken Rice Bowl")
        self.assertFalse(preview["wrote_recipe"])
        self.assertFalse(preview["wrote_food_log"])
        self.assertEqual(writes, [])
        self.assertIsNotNone(preview["macros_per_serving"]["calories"])
        self.assertIsNotNone(preview["macros_batch"]["protein_g"])

    def test_plain_text_preview(self):
        store = MemoryImportStore()
        out = build_preview(
            "chris",
            {"text": PLAIN, "slot": "dinner"},
            inventory=_inv(CHICKEN, RICE, OIL),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertEqual(out["preview"]["extraction_stage"], "plain_text")
        self.assertEqual(out["preview"]["targets"]["slot"], "dinner")
        self.assertEqual(out["preview"]["targets"]["calories"], 2100.0)

    def test_blocked_link_asks_for_paste_or_screenshot(self):
        def blocked(url, timeout):
            return 403, {}, b"nope", None

        with mock.patch("rt_dashboard.recipe_import.socket.getaddrinfo", side_effect=_public_dns):
            with self.assertRaises(RecipeImportError) as ctx:
                fetch_public_url("https://example.com/secret", opener=blocked)
        self.assertEqual(ctx.exception.error, "blocked_link")
        self.assertIn("Paste the recipe text or a screenshot", str(ctx.exception))
        self.assertEqual(str(ctx.exception), BLOCKED_MESSAGE)

        store = MemoryImportStore()
        with mock.patch("rt_dashboard.recipe_import.socket.getaddrinfo", side_effect=_public_dns):
            with self.assertRaises(RecipeImportError):
                build_preview(
                    "chris",
                    {"url": "https://example.com/secret"},
                    inventory=_inv(),
                    targets_record=TARGETS,
                    store=store,
                    fetch=blocked,
                    nourish_foods=[],
                )

    def test_private_url_is_blocked(self):
        with self.assertRaises(RecipeImportError) as ctx:
            assert_public_http_url("http://127.0.0.1/recipe")
        self.assertEqual(ctx.exception.error, "blocked_link")
        with self.assertRaises(RecipeImportError):
            assert_public_http_url("http://localhost/recipe")


CAPTION_LINES = (
    "▢ 2 large bananas…",
    "▢ 2 large eggs or 1/3 cup egg whites",
    "▢ 1 teaspoon pure vanilla extract",
    "▢ Oil for frying",
)
BANANA = {
    "id": "banana",
    "name": "Banana",
    "serving_g": 100,
    "calories": 89,
    "protein_g": 1.1,
    "carbs_g": 22.8,
    "fat_g": 0.3,
    "fiber_g": 2.6,
    "sugar_g": 12.2,
}
EGG = {
    "id": "egg",
    "name": "egg",
    "serving_g": 100,
    "calories": 143,
    "protein_g": 12.6,
    "carbs_g": 0.7,
    "fat_g": 9.5,
    "fiber_g": 0,
    "sugar_g": 0.4,
}
VANILLA = {
    "id": "vanilla-extract",
    "name": "pure vanilla extract",
    "serving_g": 100,
    "calories": 288,
    "protein_g": 0.1,
    "carbs_g": 12.7,
    "fat_g": 0.1,
    "fiber_g": 0,
    "sugar_g": 12.7,
}


class CaptionIngredientGrams(unittest.TestCase):
    def test_pancake_lines_keep_piece_weights_when_banana_serving_is_118(self):
        banana = dict(BANANA, serving_g=118, serving_label="100g")
        banana.pop("sugar_g", None)
        eggs = {
            "id": "eggs-whole",
            "name": "Whole eggs",
            "serving_g": 150,
            "serving_label": "150g (~3 large)",
            "calories": 210,
            "protein_g": 18,
            "carbs_g": 2,
            "fat_g": 15,
            "fiber_g": 0,
            "sugar_g": 1.2,
        }
        branded = {
            "fdcId": 2060504,
            "description": "PURE VANILLA EXTRACT",
            "dataType": "Branded",
            "foodNutrients": [
                {"nutrientId": 1008, "value": 0.0},
                {"nutrientId": 1004, "value": 0.0},
            ],
        }
        sr = {
            "fdcId": 173471,
            "description": "Vanilla extract",
            "dataType": "SR Legacy",
            "foodNutrients": [
                {"nutrientNumber": "208", "value": 288},
                {"nutrientNumber": "203", "value": 0.06},
                {"nutrientNumber": "205", "value": 12.6},
                {"nutrientNumber": "204", "value": 0.06},
                {"nutrientId": 1079, "value": 0.0},
                {"nutrientId": 2000, "value": 12.6},
            ],
        }

        def usda(name):
            if "vanilla" in str(name).lower():
                return [branded, sr]
            return None

        parsed_banana = parse_ingredient_line(CAPTION_LINES[0])
        parsed_eggs = parse_ingredient_line(CAPTION_LINES[1])
        parsed_vanilla = parse_ingredient_line(CAPTION_LINES[2])
        self.assertGreaterEqual(parsed_banana["grams"], 2 * 118)
        self.assertLessEqual(parsed_banana["grams"], 2 * 136)
        self.assertEqual(parsed_eggs["grams"], 100.0)
        self.assertGreaterEqual(parsed_vanilla["grams"], 4.0)
        self.assertLessEqual(parsed_vanilla["grams"], 5.0)
        self.assertTrue(parsed_banana["grams_estimated"])
        self.assertTrue(parsed_eggs["grams_estimated"])
        self.assertTrue(parsed_vanilla["grams_estimated"])

        text = "Banana Egg Pancakes\nServes 2\nIngredients\n" + "\n".join(CAPTION_LINES)
        store = MemoryImportStore()
        with mock.patch.dict(os.environ, {"USDA_FDC_API_KEY": "test-key"}, clear=False):
            out = build_preview(
                "chris",
                {"text": text, "slot": "breakfast"},
                inventory=_inv(banana, eggs),
                targets_record=TARGETS,
                store=store,
                usda_search=usda,
                nourish_foods=[],
                chat=lambda *a, **k: {"answer": "{}"},
            )
        by_raw = {ln["raw"]: ln for ln in out["preview"]["ingredients"]}
        banana_g = by_raw[CAPTION_LINES[0]]["grams_batch"]
        egg_g = by_raw[CAPTION_LINES[1]]["grams_batch"]
        vanilla = by_raw[CAPTION_LINES[2]]
        self.assertGreaterEqual(banana_g, 2 * 118)
        self.assertLessEqual(banana_g, 2 * 136)
        self.assertNotAlmostEqual(banana_g, 2 * 2 * 118, places=0)
        self.assertEqual(egg_g, 100.0)
        self.assertGreaterEqual(vanilla["grams_batch"], 4.0)
        self.assertLessEqual(vanilla["grams_batch"], 5.0)
        self.assertEqual(vanilla["match"], "usda")
        for key in ("calories", "protein_g", "carbs_g", "fat_g"):
            self.assertIsNotNone(vanilla["nutrition"][key], key)
            self.assertIsNotNone(vanilla["macros_per_serving"][key], key)
        self.assertEqual(vanilla["nutrition"]["calories"], 288)
        self.assertEqual(vanilla["nutrition"]["protein_g"], 0.06)
        self.assertEqual(vanilla["nutrition"]["carbs_g"], 12.6)
        self.assertEqual(vanilla["nutrition"]["fat_g"], 0.06)
        self.assertNotEqual(vanilla["nutrition"]["protein_g"], 0)
        self.assertTrue(vanilla["grams_estimated"])

    def test_checkbox_caption_lines_get_grams(self):
        banana = parse_ingredient_line(CAPTION_LINES[0])
        eggs = parse_ingredient_line(CAPTION_LINES[1])
        vanilla = parse_ingredient_line(CAPTION_LINES[2])
        oil = parse_ingredient_line(CAPTION_LINES[3])
        self.assertEqual(banana["grams"], 272.0)
        self.assertTrue(banana["grams_estimated"])
        self.assertIn("banana", banana["name"].lower())
        self.assertEqual(eggs["grams"], 100.0)
        self.assertIn("egg", eggs["name"].lower())
        self.assertNotIn("white", eggs["name"].lower())
        self.assertEqual(vanilla["grams"], 5.0)
        self.assertTrue(vanilla["grams_estimated"])
        self.assertIsNone(oil["grams"])
        self.assertTrue(oil["optional"])
        self.assertNotEqual(oil["grams"], 0)

    def test_caption_preview_totals_skip_optional_oil(self):
        text = "Banana pancakes\nServes 2\nIngredients\n" + "\n".join(CAPTION_LINES)
        store = MemoryImportStore()
        out = build_preview(
            "chris",
            {"text": text, "slot": "breakfast"},
            inventory=_inv(BANANA, EGG, VANILLA, OIL),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = out["preview"]
        by_raw = {ln["raw"]: ln for ln in preview["ingredients"]}
        self.assertIsNotNone(by_raw[CAPTION_LINES[0]]["grams_batch"])
        self.assertIsNotNone(by_raw[CAPTION_LINES[1]]["grams_batch"])
        self.assertIsNotNone(by_raw[CAPTION_LINES[2]]["grams_batch"])
        self.assertGreater(by_raw[CAPTION_LINES[0]]["grams_batch"], 0)
        self.assertGreater(by_raw[CAPTION_LINES[1]]["grams_batch"], 0)
        self.assertGreater(by_raw[CAPTION_LINES[2]]["grams_batch"], 0)
        self.assertIsNone(by_raw[CAPTION_LINES[3]]["grams_batch"])
        self.assertTrue(by_raw[CAPTION_LINES[3]]["optional"])
        self.assertEqual(preview["missing_lines"], [])
        self.assertIsNotNone(preview["macros_per_serving"]["calories"])
        self.assertIsNotNone(preview["macros_per_serving"]["protein_g"])
        self.assertIsNotNone(preview["macros_batch"]["calories"])
        self.assertGreater(preview["macros_batch"]["calories"], 0)
        self.assertFalse(preview["wrote_recipe"])

    def test_live_caption_matches_whole_eggs_and_estimates_vanilla(self):
        text = "Banana Egg Pancakes\nServes 2\nIngredients\n" + "\n".join(CAPTION_LINES)
        whole_eggs = {
            "id": "eggs-whole",
            "name": "Whole eggs",
            "serving_g": 150,
            "calories": 210,
            "protein_g": 18,
            "carbs_g": 2,
            "fat_g": 15,
            "fiber_g": 0,
            "sugar_g": 1.2,
        }
        calls = []

        def chat(messages, **kwargs):
            calls.append(messages)
            return {
                "answer": json.dumps(
                    {
                        "pure vanilla extract": {
                            "calories": 288,
                            "protein_g": 0.1,
                            "carbs_g": 12.7,
                            "fat_g": 0.1,
                            "fiber_g": 0,
                            "sugar_g": 12.7,
                        }
                    }
                )
            }

        store = MemoryImportStore()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("USDA_FDC_API_KEY", None)
            os.environ.pop("FDC_API_KEY", None)
            out = build_preview(
                "chris",
                {"text": text, "slot": "breakfast"},
                inventory=_inv(BANANA, whole_eggs),
                targets_record=TARGETS,
                store=store,
                nourish_foods=[],
                chat=chat,
            )
        preview = out["preview"]
        by_raw = {ln["raw"]: ln for ln in preview["ingredients"]}
        eggs = by_raw[CAPTION_LINES[1]]
        vanilla = by_raw[CAPTION_LINES[2]]
        oil = by_raw[CAPTION_LINES[3]]
        self.assertEqual(eggs["ingredient_id"], "eggs-whole")
        self.assertEqual(eggs["match"], "matched")
        self.assertIsNotNone(eggs["macros_per_serving"]["calories"])
        self.assertEqual(vanilla["source"], "llm_estimate")
        self.assertEqual(vanilla["match"], "estimated")
        self.assertIsNotNone(vanilla["macros_per_serving"]["calories"])
        self.assertTrue(oil["optional"])
        self.assertIsNone(oil["grams_batch"])
        self.assertEqual(len(calls), 1)
        for key in ("calories", "protein_g", "carbs_g", "fat_g", "fiber_g", "sugar_g"):
            self.assertIsNotNone(preview["macros_per_serving"][key], key)
            self.assertIsNotNone(preview["macros_batch"][key], key)
        self.assertEqual(preview["missing_lines"], [])

    def test_llm_estimate_failure_keeps_null_and_lists_missing(self):
        text = "Banana Egg Pancakes\nServes 2\nIngredients\n" + "\n".join(CAPTION_LINES)
        whole_eggs = {
            "id": "eggs-whole",
            "name": "Whole eggs",
            "serving_g": 150,
            "calories": 210,
            "protein_g": 18,
            "carbs_g": 2,
            "fat_g": 15,
            "fiber_g": 0,
            "sugar_g": 1.2,
        }

        def chat(messages, **kwargs):
            raise RuntimeError("llm down")

        store = MemoryImportStore()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("USDA_FDC_API_KEY", None)
            os.environ.pop("FDC_API_KEY", None)
            out = build_preview(
                "chris",
                {"text": text},
                inventory=_inv(BANANA, whole_eggs),
                targets_record=TARGETS,
                store=store,
                nourish_foods=[],
                chat=chat,
            )
        preview = out["preview"]
        vanilla = next(ln for ln in preview["ingredients"] if ln["raw"] == CAPTION_LINES[2])
        self.assertIsNone(vanilla["macros_per_serving"]["calories"])
        self.assertNotEqual(vanilla["macros_per_serving"]["calories"], 0)
        self.assertIsNone(preview["macros_per_serving"]["calories"])
        self.assertTrue(preview["missing_lines"])
        reasons = {row["reason"] for row in preview["missing_lines"]}
        self.assertIn("no_nutrition_match", reasons)

    def test_large_eggs_match_whole_eggs(self):
        hit, flag = match_pantry_or_nourish(
            "large eggs",
            _inv({"id": "eggs-whole", "name": "Whole eggs", "serving_g": 150}),
            [],
        )
        self.assertEqual(flag, "matched")
        self.assertEqual(hit["id"], "eggs-whole")

    def test_pantry_without_serving_g_does_not_assume_100g(self):
        eggs = {
            "id": "eggs-whole",
            "name": "Whole eggs",
            "calories": 210,
            "protein_g": 18,
            "carbs_g": 2,
            "fat_g": 15,
            "fiber_g": 0,
            "sugar_g": 1.2,
        }
        line = resolve_ingredient_line(
            parse_ingredient_line("▢ 2 large eggs"),
            _inv(eggs),
            nourish_foods=[],
            usda_search=lambda name: None,
        )
        self.assertEqual(line["grams_batch"], 100.0)
        self.assertIsNone(line["nutrition"].get("serving_g"))
        preview = compute_preview_macros([line], 1)
        self.assertIsNone(preview["macros_per_serving"]["calories"])
        self.assertTrue(preview["estimated"])
        self.assertTrue(preview["missing_lines"])
        self.assertEqual(preview["missing_lines"][0]["reason"], "serving_g_unknown")

    def test_llm_fallback_when_most_lines_lack_grams(self):
        calls = []

        def chat(messages, **kwargs):
            calls.append(kwargs.get("timeout"))
            return {
                "answer": json.dumps(
                    {
                        "name": "Mystery bowl",
                        "yield_servings": 1,
                        "ingredients": ["200 g chicken breast", "1 cup brown rice"],
                        "instructions": ["Cook."],
                    }
                )
            }

        store = MemoryImportStore()
        out = build_preview(
            "chris",
            {
                "text": (
                    "Mystery bowl\nIngredients\n"
                    "▢ some chicken\n▢ a pile of rice\n▢ spices to taste\n"
                )
            },
            inventory=_inv(CHICKEN, RICE),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
            chat=chat,
        )
        self.assertTrue(calls)
        self.assertTrue(any(ln.get("grams_batch") for ln in out["preview"]["ingredients"]))

    def test_all_null_grams_give_null_totals(self):
        preview = compute_preview_macros(
            [
                {
                    "ingredient_id": "chicken-breast",
                    "name": "chicken breast",
                    "grams_batch": None,
                    "optional": False,
                    "nutrition": CHICKEN,
                },
                {
                    "ingredient_id": "brown-rice",
                    "name": "brown rice",
                    "grams_batch": None,
                    "optional": False,
                    "nutrition": RICE,
                },
            ],
            1,
        )
        self.assertIsNone(preview["macros_per_serving"]["calories"])
        self.assertIsNone(preview["macros_batch"]["protein_g"])
        self.assertNotEqual(preview["macros_per_serving"]["calories"], 0)
        self.assertTrue(preview["incomplete"])
        self.assertEqual(len(preview["missing_lines"]), 2)

    def test_mixed_lines_keep_partial_totals_and_list_missing(self):
        preview = compute_preview_macros(
            [
                {
                    "ingredient_id": "chicken-breast",
                    "name": "chicken breast",
                    "grams_batch": 100,
                    "optional": False,
                    "nutrition": CHICKEN,
                },
                {
                    "ingredient_id": "mystery",
                    "name": "mystery spice",
                    "raw": "2 dashes mystery spice",
                    "grams_batch": None,
                    "optional": False,
                    "nutrition": {},
                },
            ],
            1,
        )
        self.assertEqual(preview["macros_per_serving"]["calories"], 165.0)
        self.assertEqual(preview["macros_per_serving"]["protein_g"], 31.0)
        self.assertTrue(preview["incomplete"])
        self.assertEqual(preview["missing_lines"][0]["name"], "mystery spice")
        self.assertIn("calories", preview["missing_macros"])

    def test_optional_oil_excluded_without_missing_flag(self):
        preview = compute_preview_macros(
            [
                {
                    "ingredient_id": "banana",
                    "name": "Banana",
                    "grams_batch": 272,
                    "optional": False,
                    "nutrition": BANANA,
                },
                {
                    "ingredient_id": "olive-oil",
                    "name": "Oil for frying",
                    "raw": "▢ Oil for frying",
                    "grams_batch": None,
                    "optional": True,
                    "nutrition": OIL,
                },
            ],
            1,
        )
        self.assertIsNotNone(preview["macros_per_serving"]["calories"])
        self.assertGreater(preview["macros_per_serving"]["calories"], 0)
        self.assertEqual(preview["missing_lines"], [])
        self.assertFalse(preview["incomplete"])
        oil = preview["ingredients"][1]
        self.assertTrue(oil["optional"])
        self.assertIsNone(oil["grams_batch"])
        self.assertEqual(oil["missing_macros"], [])

    def test_unconverted_quantity_is_missing_not_optional(self):
        parsed = parse_ingredient_line("▢ 2 dashes mystery spice")
        self.assertEqual(parsed["qty"], 2.0)
        self.assertIsNone(parsed["grams"])
        self.assertFalse(parsed["optional"])

    def test_some_chicken_is_missing_not_optional(self):
        parsed = parse_ingredient_line("some chicken")
        self.assertFalse(parsed["optional"])
        self.assertIsNone(parsed["grams"])
        line = resolve_ingredient_line(
            parsed,
            _inv(CHICKEN),
            nourish_foods=[],
            usda_search=lambda name: None,
        )
        preview = compute_preview_macros([line], 1)
        self.assertFalse(preview["ingredients"][0]["optional"])
        self.assertEqual(preview["missing_lines"][0]["name"], line["name"])
        self.assertTrue(preview["incomplete"])

    def test_explicit_optional_cues(self):
        oil = parse_ingredient_line("Oil for frying")
        salt = parse_ingredient_line("salt to taste")
        self.assertTrue(oil["optional"])
        self.assertTrue(salt["optional"])
        self.assertIsNone(oil["grams"])
        self.assertIsNone(salt["grams"])

    def test_all_unknown_lines_listed_and_totals_null(self):
        lines = []
        for raw in ("some chicken", "a pile of rice", "Oil for frying", "salt to taste"):
            parsed = parse_ingredient_line(raw)
            lines.append(
                resolve_ingredient_line(
                    parsed,
                    _inv(CHICKEN, RICE, OIL),
                    nourish_foods=[],
                    usda_search=lambda name: None,
                )
            )
        preview = compute_preview_macros(lines, 1)
        missing_names = {row["name"] for row in preview["missing_lines"]}
        self.assertIn("some chicken", missing_names)
        self.assertIn("a pile of rice", missing_names)
        self.assertNotIn("Oil for frying", missing_names)
        self.assertNotIn("salt to taste", missing_names)
        self.assertIsNone(preview["macros_per_serving"]["calories"])
        self.assertIsNone(preview["macros_batch"]["protein_g"])
        self.assertTrue(preview["incomplete"])


class MatchUsdaAndPantry(unittest.TestCase):
    def test_usda_hit(self):
        line = resolve_ingredient_line(
            {"name": "chicken breast", "raw": "170 g chicken breast", "grams": 170, "grams_estimated": False},
            _inv(),
            nourish_foods=[],
            usda_search=lambda name: USDA_CHICKEN,
        )
        self.assertEqual(line["match"], "usda")
        self.assertEqual(line["nutrition"]["protein_g"], 31.0)
        self.assertIsNone(line["nutrition"]["sugar_g"])

    def test_usda_miss_is_estimated(self):
        line = resolve_ingredient_line(
            {"name": "dragon fruit powder", "raw": "10 g dragon fruit powder", "grams": 10, "grams_estimated": False},
            _inv(),
            nourish_foods=[],
            usda_search=lambda name: None,
        )
        self.assertEqual(line["match"], "estimated")
        self.assertIsNone(line["nutrition"]["calories"])
        self.assertIsNone(line["nutrition"]["protein_g"])

    def test_usda_without_key_degrades(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("USDA_FDC_API_KEY", None)
            os.environ.pop("FDC_API_KEY", None)
            self.assertIsNone(lookup_usda("quinoa"))

    def test_unitless_pantry_qty_is_check_and_not_subtracted(self):
        status = pantry_check_line(CHICKEN, 170)
        self.assertEqual(status["status"], "check")
        self.assertIsNone(status["pantry_deducted_g"])
        self.assertEqual(status["qty"], 5)
        gram = pantry_check_line(RICE, 150)
        self.assertEqual(gram["status"], "ok")
        self.assertEqual(gram["pantry_deducted_g"], 150)

    def test_preview_marks_unitless_pantry_check(self):
        store = MemoryImportStore()
        out = build_preview(
            "chris",
            {"text": PLAIN},
            inventory=_inv(CHICKEN, RICE, OIL),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        chicken = next(
            ln for ln in out["preview"]["ingredients"] if "chicken" in ln["name"]
        )
        self.assertEqual(chicken["pantry"]["status"], "check")
        self.assertIsNone(chicken["pantry"]["pantry_deducted_g"])

    def test_cached_preview_refits_live_targets_and_slot(self):
        store = MemoryImportStore()
        first = build_preview(
            "chris",
            {"text": PLAIN, "slot": "dinner"},
            inventory=_inv(CHICKEN, RICE, OIL),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        changed = {
            "payload": dict(TARGETS["payload"], protein_g=120.0),
            "updated_at": "2026-12-30T12:00:00Z",
            "source": "turso",
        }
        second = build_preview(
            "chris",
            {"text": PLAIN, "slot": "snack"},
            inventory=_inv(CHICKEN, RICE, OIL),
            targets_record=changed,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertTrue(second["cached"])
        self.assertEqual(second["preview"]["import_id"], first["preview"]["import_id"])
        self.assertEqual(second["preview"]["targets"]["slot"], "snack")
        self.assertEqual(second["preview"]["targets"]["protein_g"], 120.0)
        first_g = first["preview"]["ingredients"][0]["grams_batch"]
        second_g = second["preview"]["ingredients"][0]["grams_batch"]
        self.assertNotEqual(first_g, second_g)


class TargetsAndMacros(unittest.TestCase):
    def test_fit_against_targets_record(self):
        targets = applied_targets_from_record(TARGETS)
        lines = [
            {
                "ingredient_id": "chicken-breast",
                "name": "chicken breast",
                "grams_batch": 100,
                "nutrition": {
                    "serving_g": 100,
                    "calories": 165,
                    "protein_g": 31,
                    "carbs_g": 0,
                    "fat_g": 3.6,
                    "fiber_g": 0,
                    "sugar_g": 0,
                },
                "match": "matched",
            }
        ]
        fitted, changes = fit_lines_to_targets(lines, targets, yield_servings=1, slot="dinner")
        self.assertTrue(changes)
        self.assertNotEqual(fitted[0]["grams_batch"], 100)
        preview = compute_preview_macros(fitted, 1)
        # Dinner share of 210 g protein is 73.5; fitted serving should move toward it.
        self.assertGreater(preview["macros_per_serving"]["protein_g"], 31)

        other = dict(TARGETS)
        other["payload"] = dict(TARGETS["payload"], protein_g=120.0)
        fitted_b, _ = fit_lines_to_targets(
            lines, applied_targets_from_record(other), yield_servings=1, slot="dinner"
        )
        self.assertNotEqual(fitted[0]["grams_batch"], fitted_b[0]["grams_batch"])

    def test_targets_unavailable_is_error_no_defaults(self):
        store = MemoryImportStore()
        with self.assertRaises(RecipeImportError) as ctx:
            applied_targets_from_record({"payload": {}, "source": "turso"})
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        with self.assertRaises(RecipeImportError) as ctx:
            build_preview(
                "chris",
                {"text": PLAIN},
                inventory=_inv(CHICKEN, RICE, OIL),
                targets_record={"payload": {"notes": "empty"}, "source": "file"},
                store=store,
                nourish_foods=[],
            )
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        self.assertEqual(store.rows, {})
        with self.assertRaises(RecipeImportError) as ctx:
            applied_targets_from_record(
                {"payload": {}, "source": "default", "updated_at": None}
            )
        self.assertEqual(ctx.exception.error, "targets_unavailable")

    def test_file_fallback_targets_are_unavailable(self):
        file_rec = {
            "payload": {
                "calories": 2100.0,
                "protein_g": 210.0,
                "carbs_g": 180.0,
                "fat_g": 55.0,
                "notes": "Default cutting targets",
            },
            "source": "fitness/nutrition/targets.json",
            "updated_at": "2026-09-10",
        }
        with mock.patch(
            "rt_dashboard.agent_read.read_targets_record", return_value=file_rec
        ):
            with self.assertRaises(RecipeImportError) as ctx:
                load_applied_targets("chris")
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        store = MemoryImportStore()
        with mock.patch(
            "rt_dashboard.agent_read.read_targets_record", return_value=file_rec
        ):
            with self.assertRaises(RecipeImportError) as ctx:
                build_preview(
                    "chris",
                    {"text": PLAIN},
                    inventory=_inv(CHICKEN, RICE, OIL),
                    store=store,
                    nourish_foods=[],
                )
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        self.assertEqual(store.rows, {})

    def test_missing_macro_is_not_zero(self):
        honest = _line_macros(
            {"ingredient_id": "broccoli", "grams_batch": 80},
            BROCCOLI,
            1,
            honest_missing=True,
        )
        self.assertIsNone(honest["sugar_g"])
        self.assertIn("sugar_g", honest["missing_macros"])
        legacy = _line_macros(
            {"ingredient_id": "broccoli", "grams_batch": 80},
            BROCCOLI,
            1,
        )
        self.assertEqual(legacy["calories"], 28.0)

        preview = compute_preview_macros(
            [
                {
                    "ingredient_id": "broccoli",
                    "name": "broccoli",
                    "grams_batch": 80,
                    "nutrition": {
                        "serving_g": 100,
                        "calories": 35,
                        "protein_g": 2.4,
                        "carbs_g": 7.2,
                        "fat_g": 0.4,
                        "fiber_g": 3.3,
                    },
                    "match": "matched",
                }
            ],
            1,
        )
        self.assertIsNone(preview["macros_per_serving"]["sugar_g"])
        self.assertIn("sugar_g", preview["missing_macros"])
        self.assertNotEqual(preview["macros_per_serving"]["sugar_g"], 0)
        self.assertTrue(preview["missing_lines"])
        self.assertEqual(preview["missing_lines"][0]["reason"], "missing_macros")

    def test_normalize_keeps_source_url(self):
        rec = normalize_recipe(
            {
                "name": "Imported bowl",
                "ingredients": [{"ingredient_id": "chicken-breast", "grams_batch": 170}],
                "instructions": ["Cook."],
                "source_url": "https://example.com/chicken-rice",
                "import_id": "abc123",
            }
        )
        self.assertEqual(rec["source_url"], "https://example.com/chicken-rice")
        self.assertEqual(rec["import_id"], "abc123")
        self.assertEqual(rec["instructions"], ["Cook."])


class SaveAndPreviewWrites(unittest.TestCase):
    def test_preview_writes_no_recipe_and_no_food_log(self):
        store = MemoryImportStore()
        recipe_writes = []
        log_writes = []
        stock_writes = []
        with mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe",
            side_effect=lambda *a, **k: recipe_writes.append(a) or {},
        ), mock.patch(
            "rt_dashboard.recipe_store.log_recipe_servings",
            side_effect=lambda *a, **k: log_writes.append(a) or {},
        ), mock.patch(
            "rt_dashboard.inventory_store.persist_inventory_result",
            side_effect=lambda *a, **k: stock_writes.append(a) or {"ok": True},
        ):
            out = build_preview(
                "chris",
                {"text": PLAIN},
                inventory=_inv(CHICKEN, RICE, OIL),
                targets_record=TARGETS,
                store=store,
                usda_search=lambda name: None,
                nourish_foods=[],
            )
        self.assertTrue(out["ok"])
        self.assertEqual(recipe_writes, [])
        self.assertEqual(log_writes, [])
        self.assertEqual(stock_writes, [])
        self.assertFalse(out["preview"]["wrote_recipe"])
        self.assertFalse(out["preview"]["wrote_food_log"])
        self.assertEqual(len(store.rows), 1)

    def test_save_adds_new_ingredients_out_of_stock(self):
        inv = _inv(CHICKEN)
        saved = {}

        def fake_upsert(uid, raw, inventory=None):
            saved["uid"] = uid
            saved["raw"] = raw
            saved["inventory"] = inventory
            return {"id": "r1", **raw}

        persisted = {}

        def fake_persist(inventory, user_id="", **kwargs):
            persisted["inventory"] = inventory
            persisted["user_id"] = user_id
            persisted["message"] = kwargs.get("message")
            return {"ok": True, "inventory": inventory}

        preview = {
            "import_id": "imp1",
            "name": "Mystery bowl",
            "yield_servings": 1,
            "instructions": ["Cook the quinoa."],
            "source_url": "https://example.com/quinoa",
            "ingredients": [
                {
                    "ingredient_id": "chicken-breast",
                    "name": "chicken breast",
                    "grams_batch": 170,
                    "nutrition": CHICKEN,
                    "match": "matched",
                },
                {
                    "ingredient_id": "quinoa",
                    "name": "quinoa",
                    "grams_batch": 90,
                    "nutrition": {
                        "serving_g": 100,
                        "calories": 120,
                        "protein_g": 4.4,
                        "carbs_g": 21.3,
                        "fat_g": 1.9,
                    },
                    "match": "usda",
                },
            ],
        }
        chicken_stock_before = CHICKEN["stock"]
        out = save_import(
            "chris",
            preview,
            inventory=inv,
            store=MemoryImportStore(),
            upsert=fake_upsert,
            persist_inventory=fake_persist,
        )
        self.assertEqual(out["added_ingredient_ids"], ["quinoa"])
        quinoa = next(
            row for row in persisted["inventory"]["ingredients"] if row["id"] == "quinoa"
        )
        self.assertEqual(quinoa["stock"], "out")
        self.assertFalse(quinoa["in_stock"])
        chicken = next(
            row for row in persisted["inventory"]["ingredients"] if row["id"] == "chicken-breast"
        )
        self.assertEqual(chicken["stock"], chicken_stock_before)
        self.assertFalse(out["wrote_food_log"])
        self.assertFalse(out["wrote_stock"])
        self.assertEqual(saved["raw"]["source_url"], "https://example.com/quinoa")

    def test_add_new_ingredients_does_not_touch_existing_stock(self):
        inv = _inv(dict(CHICKEN))
        updated, added = add_new_ingredients_out_of_stock(
            inv,
            [
                {
                    "ingredient_id": "quinoa",
                    "name": "quinoa",
                    "nutrition": {"serving_g": 100, "calories": 120, "protein_g": 4.4},
                }
            ],
        )
        self.assertEqual(added, ["quinoa"])
        chicken = next(r for r in updated["ingredients"] if r["id"] == "chicken-breast")
        self.assertEqual(chicken["stock"], "in")
        self.assertTrue(chicken["in_stock"])


class ImportRoutes(unittest.TestCase):
    def test_cookie_less_preview_is_401(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            status, body = dispatch_client_route(
                {}, "", "POST", payload={"text": PLAIN}, path="/api/recipes/import/preview"
            )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "auth_required")

    def test_preview_post_skips_memo_invalidation_and_rewarm(self):
        import server as fitdash_server

        calls = {"invalidate": 0, "rewarm": 0}

        class Handler:
            path = "/api/recipes/import/preview"

            def _handle_post(self):
                return None

        with mock.patch.object(
            fitdash_server,
            "invalidate_dashboard_memo",
            side_effect=lambda: calls.__setitem__("invalidate", calls["invalidate"] + 1),
        ), mock.patch.object(
            fitdash_server,
            "_schedule_today_rewarm",
            side_effect=lambda: calls.__setitem__("rewarm", calls["rewarm"] + 1),
        ):
            fitdash_server.DashboardHandler.do_POST(Handler())
        self.assertEqual(calls["invalidate"], 0)
        self.assertEqual(calls["rewarm"], 0)

        class SaveHandler:
            path = "/api/recipes/import"

            def _handle_post(self):
                return None

        with mock.patch.object(
            fitdash_server,
            "invalidate_dashboard_memo",
            side_effect=lambda: calls.__setitem__("invalidate", calls["invalidate"] + 1),
        ):
            fitdash_server.DashboardHandler.do_POST(SaveHandler())
        self.assertEqual(calls["invalidate"], 2)

    def test_preview_route_uses_session_and_writes_no_recipe(self):
        env = {"GOOGLE_CLIENT_SECRET": "test-secret"}
        store = MemoryImportStore()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch(
            "rt_dashboard.inventory_store.load_inventory_readonly",
            return_value=(_inv(CHICKEN, RICE, OIL), "turso"),
        ), mock.patch(
            "rt_dashboard.recipe_import.default_store", return_value=store
        ), mock.patch(
            "rt_dashboard.recipe_import.load_applied_targets",
            return_value=applied_targets_from_record(TARGETS),
        ), mock.patch(
            "rt_dashboard.recipe_store.upsert_recipe"
        ) as upsert, mock.patch(
            "rt_dashboard.recipe_store.log_recipe_servings"
        ) as logged:
            headers = {
                "Cookie": f"{SESSION_COOKIE}={make_session({'id': 'sub-1', 'email': 'c@x.com'})}"
            }
            status, body = dispatch_client_route(
                headers,
                "",
                "POST",
                payload={"text": PLAIN},
                path="/api/recipes/import/preview",
            )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        upsert.assert_not_called()
        logged.assert_not_called()

    def test_preview_inventory_load_does_not_seed_or_heal(self):
        puts = []
        stored = {
            "ingredients": [
                {
                    "id": "kirkland-stir-fry-vegetable-blend",
                    "name": "Kirkland Signature Stir-Fry Vegetable Blend",
                    "calories": 35,
                    "serving_g": 93,
                    "protein_g": 20,
                }
            ]
        }
        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=True), mock.patch(
            "rt_dashboard.inventory_store._turso_get_inventory", return_value=stored
        ), mock.patch(
            "rt_dashboard.inventory_store._turso_put_inventory",
            side_effect=lambda *a, **k: puts.append(a),
        ):
            inv, src = load_inventory_readonly("chris")
        self.assertEqual(src, "turso")
        self.assertEqual(inv["ingredients"][0]["protein_g"], 20)
        self.assertEqual(puts, [])

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=True), mock.patch(
            "rt_dashboard.inventory_store._turso_get_inventory", return_value=None
        ), mock.patch(
            "rt_dashboard.inventory_store._turso_put_inventory",
            side_effect=lambda *a, **k: puts.append(a),
        ), mock.patch(
            "rt_dashboard.inventory_store.load_workspace_inventory",
            return_value=(_inv(CHICKEN), "fitness/nutrition/inventory.json"),
        ):
            inv, src = load_inventory_readonly("chris")
        self.assertEqual(inv["ingredients"][0]["id"], "chicken-breast")
        self.assertEqual(puts, [])

    def test_readonly_inventory_does_not_create_table(self):
        statements = []

        class _Conn:
            def execute(self, sql, params=()):
                statements.append(str(sql))
                raise RuntimeError("no such table: nutrition_inventory")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with mock.patch("rt_dashboard.turso_http.turso_enabled", return_value=True), mock.patch(
            "rt_dashboard.turso_http.connect", return_value=_Conn()
        ), mock.patch(
            "rt_dashboard.inventory_store.load_workspace_inventory",
            return_value=(_inv(CHICKEN), "fitness/nutrition/inventory.json"),
        ):
            inv, src = load_inventory_readonly("chris")
        self.assertEqual(inv["ingredients"][0]["id"], "chicken-breast")
        joined = "\n".join(statements).upper()
        self.assertNotIn("CREATE TABLE", joined)
        self.assertTrue(statements)
        self.assertTrue(all("SELECT" in sql.upper() for sql in statements))

    def test_read_json_rejects_negative_or_invalid_content_length(self):
        import io
        import server as fitdash_server

        handler = fitdash_server.DashboardHandler.__new__(fitdash_server.DashboardHandler)
        handler.rfile = io.BytesIO(b'{"text":"x"}')
        handler.headers = {"Content-Length": "-4"}
        with self.assertRaises(ValueError) as ctx:
            handler._read_json()
        self.assertIn("Content-Length", str(ctx.exception))
        handler.headers = {"Content-Length": "nope"}
        with self.assertRaises(ValueError):
            handler._read_json()
        handler.headers = {"Content-Length": "12"}
        handler.rfile = io.BytesIO(b'{"text":"x"}')
        self.assertEqual(handler._read_json()["text"], "x")

    def test_body_limit_constant(self):
        self.assertEqual(MAX_IMPORT_BODY_BYTES, 256 * 1024)
        self.assertIn("CREATE TABLE IF NOT EXISTS nutrition_recipe_imports", ENSURE_RECIPE_IMPORTS_SQL)
        self.assertNotIn("DROP TABLE", ENSURE_RECIPE_IMPORTS_SQL)
        self.assertNotIn("ALTER TABLE", ENSURE_RECIPE_IMPORTS_SQL)

    def test_vercel_rewrites_exist_with_import_ui(self):
        vercel = (ROOT / "vercel.json").read_text(encoding="utf-8")
        self.assertIn("/api/recipes/import/preview", vercel)
        self.assertIn("/api/dashboard?_r=recipes_import_preview", vercel)
        self.assertIn("/api/recipes/import", vercel)
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="recipe-import"', html)
        self.assertIn('id="recipe-form"', html)
        self.assertLess(html.find('id="recipe-import"'), html.find('id="recipe-form"'))


class DayFiberSugar(unittest.TestCase):
    def test_partial_day_totals_do_not_treat_missing_as_zero(self):
        from rt_dashboard.nutrition_micros import day_micro_status

        status = day_micro_status(
            [
                {"DIETARY_FIBER": 4, "SUGAR": 2},
                {"SUGAR": 1},
            ]
        )
        self.assertEqual(status["fiber_g"], 4)
        self.assertTrue(status["fiber_partial"])
        self.assertEqual(status["sugar_g"], 3)
        self.assertFalse(status["sugar_partial"])
        empty = day_micro_status([{}])
        self.assertIsNone(empty["fiber_g"])
        self.assertTrue(empty["fiber_partial"])
        zero = day_micro_status([{"DIETARY_FIBER": 0, "SUGAR": 0}])
        self.assertEqual(zero["fiber_g"], 0)
        self.assertFalse(zero["fiber_partial"])


class UsdaMapping(unittest.TestCase):
    def test_maps_fdc_nutrients(self):
        row = usda_food_to_ingredient(USDA_CHICKEN, "chicken breast")
        self.assertEqual(row["calories"], 165)
        self.assertEqual(row["protein_g"], 31.0)
        self.assertNotIn("sugar_g", row)
        self.assertEqual(row["fiber_g"], 0.0)
        self.assertNotEqual(row.get("fiber_g"), None)

    def test_usda_fiber_and_sugar_present_absent_and_zero(self):
        present = usda_food_to_ingredient(
            {
                "foodNutrients": [
                    {"nutrientId": 1008, "value": 288},
                    {"nutrientId": 1003, "value": 0.06},
                    {"nutrientId": 1005, "value": 12.6},
                    {"nutrientId": 1004, "value": 0.06},
                    {"nutrientId": 1079, "value": 0.0},
                    {"nutrientId": 2000, "value": 12.6},
                ]
            },
            "vanilla extract",
        )
        self.assertEqual(present["fiber_g"], 0.0)
        self.assertEqual(present["sugar_g"], 12.6)
        absent = usda_food_to_ingredient(
            {"foodNutrients": [{"nutrientId": 1008, "value": 10}]},
            "mystery",
        )
        self.assertNotIn("fiber_g", absent)
        self.assertNotIn("sugar_g", absent)
        zero = usda_food_to_ingredient(
            {"foodNutrients": [{"nutrientNumber": "291", "value": 0}, {"nutrientNumber": "269", "value": 0}]},
            "zero",
        )
        self.assertEqual(zero["fiber_g"], 0.0)
        self.assertEqual(zero["sugar_g"], 0.0)
        self.assertIsNotNone(zero["fiber_g"])

    def test_incomplete_fit_keeps_every_ingredient(self):
        from rt_dashboard.recipe_import import fit_lines_to_targets

        lines = [
            {
                "ingredient_id": "banana",
                "name": "Banana",
                "grams_batch": 272,
                "nutrition": {"serving_g": 100, "calories": 89, "protein_g": 1.1, "carbs_g": 22.8, "fat_g": 0.3},
            },
            {
                "ingredient_id": "eggs-whole",
                "name": "Whole eggs",
                "grams_batch": 100,
                "nutrition": {"serving_g": 150, "calories": 210, "protein_g": 18, "carbs_g": 2, "fat_g": 15, "fiber_g": 0, "sugar_g": 1.2},
            },
        ]
        fitted, changes = fit_lines_to_targets(
            lines, applied_targets_from_record(TARGETS), yield_servings=2, slot="breakfast"
        )
        self.assertEqual(len(fitted), 2)
        self.assertEqual([row["ingredient_id"] for row in fitted], ["banana", "eggs-whole"])
        self.assertFalse(any("lower " in str(change.get("reason") or "") for change in changes))
        preview = compute_preview_macros(fitted, 2)
        self.assertTrue(preview["incomplete"])
        banana = next(row for row in preview["ingredients"] if row["ingredient_id"] == "banana")
        self.assertIn("fiber_g", banana["missing_macros"])
        self.assertIsNone(banana["macros_per_serving"]["fiber_g"])


def _fdc(description, data_type, nutrients, fdc_id=1):
    return {
        "fdcId": fdc_id,
        "description": description,
        "dataType": data_type,
        "foodNutrients": [
            {"nutrientId": nid, "value": val} for nid, val in nutrients
        ],
    }


DRIED_BANANA = _fdc(
    "Bananas, dehydrated, or banana powder",
    "SR Legacy",
    ((1008, 346), (1003, 3.89), (1005, 88.3), (1004, 1.81), (1079, 9.9), (2000, 47.3)),
    173955,
)
RAW_BANANA = _fdc(
    "Bananas, raw",
    "Foundation",
    ((1008, 89), (1003, 1.09), (1005, 22.8), (1004, 0.33), (1079, 2.6), (2000, 12.2)),
    173944,
)
SURVEY_BANANA = _fdc(
    "Banana, raw",
    "Survey (FNDDS)",
    ((1008, 89), (1003, 1.1), (1005, 23), (1004, 0.3), (1079, 2.6), (2000, 12.2)),
    2709224,
)
COOKED_EGG = _fdc(
    "Egg, whole, cooked, hard-boiled",
    "SR Legacy",
    ((1008, 155), (1003, 12.6), (1005, 1.12), (1004, 10.6), (1079, 0), (2000, 1.12)),
    173424,
)
RAW_EGG = _fdc(
    "Egg, whole, raw, fresh",
    "SR Legacy",
    ((1008, 143), (1003, 12.6), (1005, 0.72), (1004, 9.51), (1079, 0), (2000, 0.37)),
    173423,
)
BRANDED_VANILLA = {
    "fdcId": 2060504,
    "description": "PURE VANILLA EXTRACT",
    "dataType": "Branded",
    "foodNutrients": [
        {"nutrientId": 1008, "value": 0.0},
        {"nutrientId": 1004, "value": 0.0},
    ],
}
SR_VANILLA = _fdc(
    "Vanilla extract",
    "SR Legacy",
    ((1008, 288), (1003, 0.06), (1005, 12.6), (1004, 0.06), (1079, 0.0), (2000, 12.6)),
    173471,
)


class PantryFiberSugarFill(unittest.TestCase):
    def test_fill_missing_only_keeps_existing_macros(self):
        pantry = {
            "id": "banana",
            "name": "Banana",
            "serving_g": 100,
            "calories": 89,
            "protein_g": 1.1,
            "carbs_g": 22.8,
            "fat_g": 0.3,
            "fiber_g": 2.6,
        }
        filled = fill_missing_fiber_sugar(
            pantry,
            "Banana",
            usda_search=lambda name: {
                "foodNutrients": [
                    {"nutrientId": 1079, "value": 9.9},
                    {"nutrientId": 2000, "value": 12.2},
                ]
            },
        )
        self.assertEqual(filled["fiber_g"], 2.6)
        self.assertEqual(filled["sugar_g"], 12.2)
        self.assertEqual(filled["calories"], 89)
        self.assertNotEqual(filled["fiber_g"], 9.9)

        line = resolve_ingredient_line(
            {"name": "banana", "raw": "1 banana", "grams": 118, "grams_estimated": False},
            _inv(dict(pantry, sugar_g=None)),
            nourish_foods=[],
            usda_search=lambda name: [DRIED_BANANA, RAW_BANANA],
        )
        self.assertEqual(line["match"], "matched")
        self.assertEqual(line["nutrition"]["calories"], 89)
        self.assertEqual(line["nutrition"]["fiber_g"], 2.6)
        self.assertEqual(line["nutrition"]["sugar_g"], 12.2)

    def test_missing_stays_null_when_usda_has_none(self):
        pantry = {
            "id": "banana",
            "name": "Banana",
            "serving_g": 100,
            "calories": 89,
            "protein_g": 1.1,
            "carbs_g": 22.8,
            "fat_g": 0.3,
        }
        filled = fill_missing_fiber_sugar(
            pantry,
            "Banana",
            usda_search=lambda name: {"foodNutrients": [{"nutrientId": 1008, "value": 89}]},
        )
        self.assertIsNone(filled.get("fiber_g"))
        self.assertIsNone(filled.get("sugar_g"))
        self.assertNotEqual(filled.get("fiber_g"), 0)
        self.assertNotEqual(filled.get("sugar_g"), 0)

    def test_zero_is_kept_and_not_treated_as_missing(self):
        pantry = {
            "id": "egg",
            "name": "Whole eggs",
            "serving_g": 100,
            "calories": 143,
            "protein_g": 12.6,
            "carbs_g": 0.7,
            "fat_g": 9.5,
            "fiber_g": 0,
        }
        filled = fill_missing_fiber_sugar(
            pantry,
            "Whole eggs",
            usda_search=lambda name: RAW_EGG,
        )
        self.assertEqual(filled["fiber_g"], 0)
        self.assertEqual(filled["sugar_g"], 0.37)

    def test_scales_usda_per_100g_to_serving_and_skips_without_grams(self):
        banana = fill_missing_fiber_sugar(
            {"id": "banana", "name": "Banana", "serving_g": 118, "calories": 105},
            "Banana",
            usda_search=lambda name: RAW_BANANA,
        )
        self.assertAlmostEqual(banana["fiber_g"], 3.07, places=2)
        self.assertAlmostEqual(banana["sugar_g"], 14.4, places=2)
        self.assertAlmostEqual(banana["fiber_g"], 2.6 * 118 / 100, places=2)
        eggs = fill_missing_fiber_sugar(
            {"id": "eggs-whole", "name": "Whole eggs", "serving_g": 150, "calories": 210},
            "Whole eggs",
            usda_search=lambda name: RAW_EGG,
        )
        self.assertEqual(eggs["fiber_g"], 0)
        self.assertEqual(eggs["sugar_g"], 0.56)
        skipped = fill_missing_fiber_sugar(
            {"id": "banana", "name": "Banana", "calories": 89},
            "Banana",
            usda_search=lambda name: RAW_BANANA,
        )
        self.assertIsNone(skipped.get("fiber_g"))
        self.assertIsNone(skipped.get("sugar_g"))
        line = resolve_ingredient_line(
            {"name": "banana", "raw": "1 banana", "grams": 118, "grams_estimated": False},
            _inv(
                {
                    "id": "banana",
                    "name": "Banana",
                    "serving_g": 118,
                    "serving_label": "100g",
                    "calories": 89,
                    "protein_g": 1.1,
                    "carbs_g": 22.8,
                    "fat_g": 0.3,
                }
            ),
            nourish_foods=[],
            usda_search=lambda name: [RAW_BANANA],
        )
        self.assertEqual(line["match"], "matched")
        self.assertAlmostEqual(line["nutrition"]["fiber_g"], 3.07, places=2)
        self.assertAlmostEqual(line["nutrition"]["sugar_g"], 14.4, places=2)


class UsdaRanking(unittest.TestCase):
    def test_banana_prefers_raw_over_dried(self):
        hit = lookup_usda("banana", search=lambda name: [DRIED_BANANA, SURVEY_BANANA, RAW_BANANA])
        self.assertEqual(hit["description"], "Bananas, raw")
        row = usda_food_to_ingredient(hit, "banana")
        self.assertEqual(row["calories"], 89)
        self.assertEqual(row["fiber_g"], 2.6)
        self.assertEqual(row["sugar_g"], 12.2)

    def test_whole_eggs_prefers_raw_fresh(self):
        hit = lookup_usda("whole eggs", search=lambda name: [COOKED_EGG, RAW_EGG])
        self.assertEqual(hit["description"], "Egg, whole, raw, fresh")
        row = usda_food_to_ingredient(hit, "whole eggs")
        self.assertEqual(row["calories"], 143)

    def test_vanilla_extract_still_prefers_sr_legacy(self):
        hit = lookup_usda(
            "pure vanilla extract",
            search=lambda name: [BRANDED_VANILLA, SR_VANILLA],
        )
        self.assertEqual(hit["description"], "Vanilla extract")
        self.assertEqual(hit["dataType"], "SR Legacy")
        row = usda_food_to_ingredient(hit, "pure vanilla extract")
        self.assertEqual(row["calories"], 288)
        self.assertEqual(row["protein_g"], 0.06)


GROUND_CHICKEN = _fdc(
    "Chicken, ground, raw",
    "SR Legacy",
    ((1008, 143), (1003, 17.4), (1005, 0), (1004, 8.1), (1079, 0), (2000, 0)),
    171116,
)
FLAXSEED = _fdc(
    "Seeds, flaxseed",
    "SR Legacy",
    ((1008, 534), (1003, 18.3), (1005, 28.9), (1004, 42.2), (1079, 27.3), (2000, 1.55)),
    169414,
)
BERRY_BAR = _fdc(
    "Snack bar, berry",
    "Branded",
    ((1008, 400), (1003, 6), (1005, 70), (1004, 12), (1079, 4), (2000, 30)),
    900001,
)
MIXED_BERRIES = _fdc(
    "Berries, mixed, raw",
    "SR Legacy",
    ((1008, 57), (1003, 0.7), (1005, 14.5), (1004, 0.3), (1079, 2.4), (2000, 4.9)),
    900002,
)
SWEET_POTATO_LEAVES = _fdc(
    "Sweet potato leaves, raw",
    "SR Legacy",
    ((1008, 42), (1003, 2.5), (1005, 8.8), (1004, 0.3), (1079, 5.3), (2000, 0.8)),
    168482,
)
SWEET_POTATO = _fdc(
    "Sweet potato, raw, unprepared",
    "SR Legacy",
    ((1008, 86), (1003, 1.6), (1005, 20.1), (1004, 0.1), (1079, 3.0), (2000, 4.2)),
    1684821,
)
OAT_BRAN = _fdc(
    "Oat bran, raw",
    "SR Legacy",
    ((1008, 246), (1003, 17.3), (1005, 66.2), (1004, 7.0), (1079, 15.4), (2000, 1.5)),
    168872,
)
OATS = _fdc(
    "Oats",
    "Foundation",
    ((1008, 379), (1003, 13.2), (1005, 67.7), (1004, 6.5), (1079, 10.1), (2000, 0.99)),
    173904,
)
RAW_TILAPIA = _fdc(
    "Fish, tilapia, raw",
    "SR Legacy",
    ((1008, 96), (1003, 20.1), (1005, 0), (1004, 1.7), (1079, 0), (2000, 0)),
    175176,
)
COOKED_TILAPIA = _fdc(
    "Fish, tilapia, cooked, dry heat",
    "SR Legacy",
    ((1008, 128), (1003, 26.2), (1005, 0), (1004, 2.7), (1079, 0), (2000, 0)),
    175177,
)
BRANDED_RICE_SNACK = _fdc(
    "Rice snack crisps",
    "Branded",
    ((1008, 380), (1003, 7), (1005, 82), (1004, 2), (1079, 2), (2000, 1)),
    900010,
)
BROWN_RICE = _fdc(
    "Rice, brown, long-grain, raw",
    "SR Legacy",
    ((1008, 367), (1003, 7.5), (1005, 76.2), (1004, 3.2), (1079, 3.6), (2000, 0.7)),
    168877,
)
BRANDED_BEAN_DIP = _fdc(
    "Black bean dip",
    "Branded",
    ((1008, 110), (1003, 6), (1005, 14), (1004, 3), (1079, 5), (2000, 1)),
    900011,
)
BLACK_BEANS = _fdc(
    "Beans, black, mature seeds, raw",
    "SR Legacy",
    ((1008, 341), (1003, 21.6), (1005, 62.4), (1004, 1.4), (1079, 15.5), (2000, 2.1)),
    173734,
)
BRANDED_STIR_FRY = _fdc(
    "Vegetable stir fry sauce",
    "Branded",
    ((1008, 50), (1003, 1), (1005, 10), (1004, 0), (1079, 0), (2000, 8)),
    900012,
)
BRANDED_BROWN_RICE = _fdc(
    "Brown rice",
    "Branded",
    ((1008, 360), (1003, 7), (1005, 76), (1004, 3), (1079, 3.5), (2000, 0.7)),
    900013,
)


class UsdaMatchGate(unittest.TestCase):
    def test_ground_flaxseed_does_not_match_ground_chicken(self):
        self.assertIsNone(lookup_usda("ground flaxseed", search=lambda name: [GROUND_CHICKEN]))
        hit = lookup_usda("ground flaxseed", search=lambda name: [GROUND_CHICKEN, FLAXSEED])
        self.assertEqual(hit["description"], "Seeds, flaxseed")

    def test_mixed_berries_does_not_match_berry_snack_bar(self):
        self.assertIsNone(lookup_usda("mixed berries", search=lambda name: [BERRY_BAR]))
        hit = lookup_usda("mixed berries", search=lambda name: [BERRY_BAR, MIXED_BERRIES])
        self.assertEqual(hit["description"], "Berries, mixed, raw")

    def test_sweet_potato_does_not_match_leaves(self):
        self.assertIsNone(lookup_usda("sweet potato", search=lambda name: [SWEET_POTATO_LEAVES]))
        hit = lookup_usda("sweet potato", search=lambda name: [SWEET_POTATO_LEAVES, SWEET_POTATO])
        self.assertEqual(hit["description"], "Sweet potato, raw, unprepared")

    def test_oats_does_not_match_oat_bran(self):
        self.assertIsNone(lookup_usda("oats", search=lambda name: [OAT_BRAN]))
        hit = lookup_usda("oats", search=lambda name: [OAT_BRAN, OATS])
        self.assertEqual(hit["description"], "Oats")

    def test_cooked_tilapia_does_not_match_raw(self):
        self.assertIsNone(lookup_usda("cooked tilapia", search=lambda name: [RAW_TILAPIA]))
        hit = lookup_usda("cooked tilapia", search=lambda name: [RAW_TILAPIA, COOKED_TILAPIA])
        self.assertEqual(hit["description"], "Fish, tilapia, cooked, dry heat")

    def test_unrelated_branded_rows_are_skipped(self):
        self.assertIsNone(lookup_usda("brown rice", search=lambda name: [BRANDED_RICE_SNACK]))
        self.assertIsNone(lookup_usda("black beans", search=lambda name: [BRANDED_BEAN_DIP]))
        self.assertIsNone(
            lookup_usda("Kirkland stir-fry veg", search=lambda name: [BRANDED_STIR_FRY])
        )
        hit = lookup_usda("brown rice", search=lambda name: [BRANDED_RICE_SNACK, BROWN_RICE])
        self.assertEqual(hit["description"], "Rice, brown, long-grain, raw")
        beans = lookup_usda("black beans", search=lambda name: [BRANDED_BEAN_DIP, BLACK_BEANS])
        self.assertEqual(beans["description"], "Beans, black, mature seeds, raw")

    def test_branded_allowed_only_when_description_has_all_query_tokens(self):
        self.assertIsNone(lookup_usda("brown rice", search=lambda name: [BRANDED_RICE_SNACK]))
        hit = lookup_usda("brown rice", search=lambda name: [BRANDED_BROWN_RICE])
        self.assertEqual(hit["description"], "Brown rice")
        self.assertEqual(hit["dataType"], "Branded")
        preferred = lookup_usda(
            "brown rice", search=lambda name: [BRANDED_BROWN_RICE, BROWN_RICE]
        )
        self.assertEqual(preferred["dataType"], "SR Legacy")


class FiberSugarBackfill(unittest.TestCase):
    def _load(self):
        import importlib.util

        path = ROOT / "ops" / "backfill_fiber_sugar.py"
        spec = importlib.util.spec_from_file_location("backfill_fiber_sugar", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_dry_run_diff_does_not_mutate_source_and_is_idempotent(self):
        backfill = self._load()
        inventory = {
            "ingredients": [
                {
                    "id": "banana",
                    "name": "Banana",
                    "serving_g": 100,
                    "calories": 89,
                    "protein_g": 1.1,
                    "carbs_g": 22.8,
                    "fat_g": 0.3,
                },
                {
                    "id": "eggs-whole",
                    "name": "Whole eggs",
                    "calories": 143,
                    "protein_g": 12.6,
                    "carbs_g": 0.7,
                    "fat_g": 9.5,
                    "fiber_g": 0,
                    "sugar_g": 0.4,
                },
            ]
        }

        def search(name):
            if "banana" in str(name).lower():
                return [DRIED_BANANA, RAW_BANANA]
            return None

        updated, diffs = backfill.plan_backfill(inventory, usda_search=search)
        text = backfill.format_diff(diffs)
        self.assertIn('matched Bananas, raw Foundation fdcId 173944', text)
        self.assertIn("per 100g fiber_g 2.6 sugar_g 12.2", text)
        self.assertIn("scaled fiber_g 2.6 sugar_g 12.2", text)
        self.assertIn("fiber_g: None -> 2.6; sugar_g: None -> 12.2", text)
        self.assertNotIn("eggs-whole", text)
        self.assertNotIn("fiber_g", inventory["ingredients"][0])
        self.assertEqual(updated["ingredients"][0]["fiber_g"], 2.6)
        self.assertEqual(updated["ingredients"][0]["sugar_g"], 12.2)
        self.assertEqual(updated["ingredients"][0]["calories"], 89)
        again, again_diffs = backfill.plan_backfill(updated, usda_search=search)
        self.assertEqual(again_diffs, [])
        self.assertEqual(again["ingredients"][0]["fiber_g"], 2.6)

    def test_unknown_usda_fields_are_not_written_as_zero(self):
        backfill = self._load()
        inventory = {
            "ingredients": [{"id": "banana", "name": "Banana", "serving_g": 100, "calories": 89}]
        }
        updated, diffs = backfill.plan_backfill(
            inventory,
            usda_search=lambda name: {"foodNutrients": [{"nutrientId": 1008, "value": 89}]},
        )
        self.assertNotIn("fiber_g", updated["ingredients"][0])
        self.assertNotIn("sugar_g", updated["ingredients"][0])
        self.assertIn("fiber_g: None -> unknown", backfill.format_diff(diffs))
        self.assertNotIn("-> 0", backfill.format_diff(diffs))

    def test_dry_run_scales_and_lists_no_confident_match(self):
        backfill = self._load()
        inventory = {
            "ingredients": [
                {"id": "banana", "name": "Banana", "serving_g": 118, "calories": 105},
                {"id": "flax", "name": "Ground flaxseed", "serving_g": 15, "calories": 80},
            ]
        }

        def search(name):
            if "flax" in str(name).lower():
                return [GROUND_CHICKEN]
            return [RAW_BANANA]

        updated, diffs = backfill.plan_backfill(inventory, usda_search=search)
        text = backfill.format_diff(diffs)
        self.assertIn("serving_g 118", text)
        self.assertIn("per 100g fiber_g 2.6 sugar_g 12.2", text)
        self.assertIn("scaled fiber_g 3.07 sugar_g 14.4", text)
        self.assertIn("flax Ground flaxseed: no confident match", text)
        self.assertAlmostEqual(updated["ingredients"][0]["fiber_g"], 3.07, places=2)
        self.assertNotIn("fiber_g", updated["ingredients"][1])

    def test_main_dry_run_prints_diff_and_skips_write(self):
        import io
        from contextlib import redirect_stdout

        backfill = self._load()
        inventory = {
            "ingredients": [{"id": "banana", "name": "Banana", "serving_g": 100, "calories": 89}]
        }
        writes = []
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {"USDA_FDC_API_KEY": "test-key"}, clear=False), mock.patch(
            "rt_dashboard.inventory_store._turso_get_inventory", return_value=inventory
        ), mock.patch(
            "rt_dashboard.inventory_store.persist_inventory",
            side_effect=lambda *a, **k: writes.append(a) or {"ok": True},
        ), mock.patch(
            "rt_dashboard.recipe_import.lookup_usda", return_value=RAW_BANANA
        ), redirect_stdout(buf):
            code = backfill.main(["--user-id", "chris"])
        self.assertEqual(code, 0)
        self.assertEqual(writes, [])
        out = buf.getvalue()
        self.assertIn("Bananas, raw", out)
        self.assertIn("Foundation", out)
        self.assertIn("fdcId 173944", out)
        self.assertIn("per 100g fiber_g 2.6 sugar_g 12.2", out)
        self.assertIn("scaled fiber_g 2.6 sugar_g 12.2", out)
        self.assertIn("fiber_g: None -> 2.6", out)
        self.assertIn("sugar_g: None -> 12.2", out)
        self.assertIn("dry-run: no write", out)
        self.assertNotIn("fiber_g", inventory["ingredients"][0])


class AsWrittenAndFittedPreview(unittest.TestCase):
    def test_preview_fits_by_default_and_exposes_as_written_and_fitted_totals(self):
        bowl_mix = {
            "id": "protein-oat-mix",
            "name": "protein oat mix",
            "serving_g": 100,
            "calories": 300,
            "protein_g": 35,
            "carbs_g": 28,
            "fat_g": 6,
            "fiber_g": 4,
            "sugar_g": 12,
            "stock": "in",
            "in_stock": True,
        }
        text = "Protein Oats\nServes 2\nIngredients\n200 g protein oat mix\nMethod\nStir with hot water."
        store = MemoryImportStore()
        out = build_preview(
            "chris",
            {"text": text, "slot": "breakfast"},
            inventory=_inv(bowl_mix),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = out["preview"]
        self.assertTrue(preview["changes"])
        self.assertEqual(
            preview["as_written_macros_per_serving"],
            {
                "calories": 300.0,
                "protein_g": 35.0,
                "carbs_g": 28.0,
                "fat_g": 6.0,
                "fiber_g": 4.0,
                "sugar_g": 12.0,
            },
        )
        self.assertEqual(
            preview["as_written_macros_batch"],
            {
                "calories": 600.0,
                "protein_g": 70.0,
                "carbs_g": 56.0,
                "fat_g": 12.0,
                "fiber_g": 8.0,
                "sugar_g": 24.0,
            },
        )
        self.assertEqual(
            preview["macros_per_serving"],
            {
                "calories": 450.0,
                "protein_g": 52.5,
                "carbs_g": 42.0,
                "fat_g": 9.0,
                "fiber_g": 6.0,
                "sugar_g": 18.0,
            },
        )
        self.assertEqual(preview["fit"]["scale_factor"], 1.5)
        self.assertEqual(preview["fit"]["slot"], "breakfast")
        self.assertFalse(preview["fit"]["sugar_over_daily_flag"])

    def test_sugar_flag_triggered_when_fitted_serving_exceeds_50g_and_not_at_50g(self):
        sweet_shake = {
            "id": "sweet-shake-mix",
            "name": "sweet shake mix",
            "serving_g": 100,
            "calories": 312,
            "protein_g": 35,
            "carbs_g": 34,
            "fat_g": 4,
            "fiber_g": 2,
            "sugar_g": 34,
            "stock": "in",
            "in_stock": True,
        }
        text = "Sweet Shake\nServes 1\nIngredients\n100 g sweet shake mix\nMethod\nBlend."
        out = build_preview(
            "chris",
            {"text": text, "slot": "breakfast"},
            inventory=_inv(sweet_shake),
            targets_record=TARGETS,
            store=MemoryImportStore(),
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = out["preview"]
        self.assertEqual(preview["as_written_macros_per_serving"]["sugar_g"], 34.0)
        self.assertEqual(preview["macros_per_serving"]["sugar_g"], 51.0)
        self.assertEqual(preview["fit"]["scale_factor"], 1.5)
        self.assertEqual(preview["fit"]["slot"], "breakfast")
        self.assertTrue(preview["fit"]["sugar_over_daily_flag"])

        # Even if applied targets omit sugar_g, fitted serving > 50 g still flags.
        no_sugar_target = {
            "payload": {
                "calories": 2100.0,
                "protein_g": 210.0,
                "carbs_g": 180.0,
                "fat_g": 55.0,
            },
            "updated_at": "2026-12-30T00:00:00Z",
            "source": "turso",
        }
        out_no_target = build_preview(
            "chris",
            {"text": text, "slot": "breakfast"},
            inventory=_inv(sweet_shake),
            targets_record=no_sugar_target,
            store=MemoryImportStore(),
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertTrue(out_no_target["preview"]["fit"]["sugar_over_daily_flag"])

        # Exact 50 g is not past 50 g -> flag is False.
        exact_50 = dict(sweet_shake, id="exact-50", name="exact fifty mix", protein_g=52.5, carbs_g=50, sugar_g=50)
        out_50 = build_preview(
            "chris",
            {"text": "Exact 50\nServes 1\nIngredients\n100 g exact fifty mix\nMethod\nBlend.", "slot": "breakfast"},
            inventory=_inv(exact_50),
            targets_record=TARGETS,
            store=MemoryImportStore(),
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertEqual(out_50["preview"]["macros_per_serving"]["sugar_g"], 50.0)
        self.assertFalse(out_50["preview"]["fit"]["sugar_over_daily_flag"])

    def test_unknown_nutrients_stay_none_in_as_written_and_fitted(self):
        text = "Chicken Broccoli\nServes 1\nIngredients\n100 g chicken breast\n100 g broccoli\nMethod\nSteam."
        out = build_preview(
            "chris",
            {"text": text, "slot": "lunch"},
            inventory=_inv(CHICKEN, BROCCOLI),
            targets_record=TARGETS,
            store=MemoryImportStore(),
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = out["preview"]
        self.assertIsNone(preview["as_written_macros_per_serving"]["sugar_g"])
        self.assertIsNone(preview["macros_per_serving"]["sugar_g"])
        self.assertNotEqual(preview["as_written_macros_per_serving"]["sugar_g"], 0)
        self.assertFalse(preview["fit"]["sugar_over_daily_flag"])

    def test_preview_from_edits_exposes_as_written_and_fit_display(self):
        bowl_mix = {
            "id": "protein-oat-mix",
            "name": "protein oat mix",
            "serving_g": 100,
            "calories": 300,
            "protein_g": 35,
            "carbs_g": 28,
            "fat_g": 6,
            "fiber_g": 4,
            "sugar_g": 12,
        }
        out = build_preview(
            "chris",
            {
                "import_id": "imp-edit-fit",
                "name": "Edited Oats",
                "yield_servings": 1,
                "slot": "breakfast",
                "ingredients": [
                    {
                        "ingredient_id": "protein-oat-mix",
                        "name": "protein oat mix",
                        "grams_batch": 100,
                        "nutrition": bowl_mix,
                    }
                ],
            },
            inventory=_inv(bowl_mix),
            targets_record=TARGETS,
            store=MemoryImportStore(),
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = out["preview"]
        self.assertEqual(preview["as_written_macros_per_serving"]["calories"], 300.0)
        self.assertEqual(preview["macros_per_serving"]["calories"], 450.0)
        self.assertEqual(preview["fit"]["scale_factor"], 1.5)
        self.assertEqual(preview["fit"]["slot"], "breakfast")
        self.assertFalse(preview["fit"]["sugar_over_daily_flag"])

    def test_rename_refresh_keeps_as_written_totals_and_slot_label(self):
        bowl_mix = {
            "id": "protein-oat-mix",
            "name": "protein oat mix",
            "serving_g": 100,
            "calories": 300,
            "protein_g": 35,
            "carbs_g": 28,
            "fat_g": 6,
            "fiber_g": 4,
            "sugar_g": 12,
            "stock": "in",
            "in_stock": True,
        }
        text = "Protein Oats\nServes 1\nIngredients\n100 g protein oat mix\nMethod\nStir with hot water."
        store = MemoryImportStore()
        first = build_preview(
            "chris",
            {"text": text, "slot": "breakfast"},
            inventory=_inv(bowl_mix),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        preview = first["preview"]
        self.assertEqual(preview["as_written_macros_per_serving"]["calories"], 300.0)
        self.assertEqual(preview["macros_per_serving"]["calories"], 450.0)
        self.assertEqual(preview["fit"]["slot"], "breakfast")

        # Same payload the UI posts after a rename: fitted grams, new name, no slot.
        refresh_body = {
            "import_id": preview["import_id"],
            "name": "Renamed Protein Oats",
            "yield_servings": preview["yield_servings"],
            "instructions": preview["instructions"],
            "source_url": preview.get("source_url") or "",
            "ingredients": [
                {
                    "ingredient_id": line.get("ingredient_id"),
                    "name": line.get("name"),
                    "raw": line.get("raw"),
                    "grams_batch": line.get("grams_batch"),
                    "optional": bool(line.get("optional")),
                    "match": line.get("match"),
                    "source": line.get("source"),
                    "nutrition": line.get("nutrition") or {},
                    "grams_estimated": bool(line.get("grams_estimated")),
                }
                for line in preview["ingredients"]
            ],
        }
        renamed = build_preview(
            "chris",
            refresh_body,
            inventory=_inv(bowl_mix),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        refreshed = renamed["preview"]
        self.assertEqual(refreshed["name"], "Renamed Protein Oats")
        self.assertEqual(refreshed["as_written_macros_per_serving"]["calories"], 300.0)
        self.assertEqual(refreshed["macros_per_serving"]["calories"], 450.0)
        self.assertEqual(refreshed["fit"]["slot"], "breakfast")
        self.assertEqual(refreshed["fit"]["scale_factor"], 1.5)

        # A second re-render must keep the original as-written baseline.
        refresh_body["name"] = "Renamed Again"
        refresh_body["ingredients"] = [
            {
                "ingredient_id": line.get("ingredient_id"),
                "name": line.get("name"),
                "raw": line.get("raw"),
                "grams_batch": line.get("grams_batch"),
                "optional": bool(line.get("optional")),
                "match": line.get("match"),
                "source": line.get("source"),
                "nutrition": line.get("nutrition") or {},
                "grams_estimated": bool(line.get("grams_estimated")),
            }
            for line in refreshed["ingredients"]
        ]
        again = build_preview(
            "chris",
            refresh_body,
            inventory=_inv(bowl_mix),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
        )
        self.assertEqual(again["preview"]["as_written_macros_per_serving"]["calories"], 300.0)
        self.assertEqual(again["preview"]["fit"]["slot"], "breakfast")
        self.assertEqual(again["preview"]["macros_per_serving"]["calories"], 450.0)


if __name__ == "__main__":
    unittest.main()

