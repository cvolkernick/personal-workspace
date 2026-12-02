"""Unit tests for inventory + remaining-day meal planner."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rt_dashboard.models import FoodLogEntry, NutritionDay  # noqa: E402
from rt_dashboard.nutrition_planner import (  # noqa: E402
    DEFAULT_TARGETS,
    DIVERSITY_EPS,
    DIVERSITY_EPS_KCAL,
    DIVERSITY_EPS_PROTEIN_G,
    SERVING_GRAMS_REQUIRED_MSG,
    SHAKE_MAX_POWDER_PROTEIN_G,
    SHAKE_MAX_SERVINGS,
    SOFT_FIBER_TARGET_G,
    STAPLE_CATALOG,
    NOVEL_STAPLE_CATALOG,
    add_ingredient,
    food_logs_fingerprint,
    format_plan_portion,
    format_portion_label,
    generate_meal_plan as _generate_meal_plan_impl,
    colocate_egg_pair,
    egg_role,
    ensure_egg_pair,
    MIN_MEAL_GAP,
    MSG_KITCHEN_CLOSED,
    MAX_MEAL_TARGET_FRAC,
    MAX_MEAL_ITEM_G,
    MAX_PRIMARY_MEALS,
    MEAL_EVEN_SHARE_TOLERANCE,
    meal_primary_key,
    plate_roles_for_item,
    _chunk_units,
    _apply_pace_delay,
    _catch_up_delay,
    _eating_window_bounds,
    _kitchen_is_closed,
    _max_kcal_one_meal,
    _remaining_meal_capacity,
    _resolve_eat_times,
    clamp_eat_instants,
    eating_end_for_sleep,
    parse_sleep_windows,
    inventory_gap_role,
    is_shake_or_powder,
    is_veg_or_fruit,
    needs_serving_grams,
    normalize_ingredient,
    remaining_macros,
    remove_ingredient,
    resolve_micro_target,
    estimated_sugar_g,
    estimated_sodium_mg,
    estimated_fiber_g,
    consumed_sugar_g,
    consumed_sodium_mg,
    _score_ingredient,
    scale_plan_item_to_inventory,
    serving_grams_nudge_text,
    serving_grams_required,
    suggested_qty_for_item,
    update_ingredient,
    pantry_macro_profile,
    suggest_inventory_removals,
    suggest_inventory_staples,
    today_consumed_from_nutrition,
    within_diversity_eps,
    _macros_for_portion,
    _pick_continuous_portion,
    _plan_item_from_ingredient,
    _round_portion_g,
)

ET = ZoneInfo("America/New_York")
# #830: quality/diversity tests omit now=; default to kitchen-open 11:00 ET.
# Overnight assertions pass now= explicitly and keep that instant.
_KITCHEN_OPEN = datetime(2026, 8, 22, 11, 0, tzinfo=ET)


@wraps(_generate_meal_plan_impl)
def generate_meal_plan(*args, **kwargs):
    kwargs.setdefault("now", _KITCHEN_OPEN)
    kwargs.setdefault("tz_name", "America/New_York")
    return _generate_meal_plan_impl(*args, **kwargs)

STOCKED_CUTTING = {
    "ingredients": [
        {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 170,
            "serving_label": "170g cooked",
            "calories": 280,
            "protein_g": 52,
            "carbs_g": 0,
            "fat_g": 6,
            "in_stock": True,
        },
        {
            "id": "rice",
            "name": "Rice",
            "serving_g": 195,
            "serving_label": "195g cooked",
            "calories": 215,
            "protein_g": 5,
            "carbs_g": 45,
            "fat_g": 2,
            "in_stock": True,
        },
        {
            "id": "yogurt",
            "name": "Greek yogurt",
            "serving_g": 200,
            "serving_label": "200g",
            "calories": 130,
            "protein_g": 20,
            "carbs_g": 8,
            "fat_g": 0,
            "in_stock": True,
        },
        {
            "id": "broccoli",
            "name": "Broccoli",
            "serving_g": 180,
            "serving_label": "180g",
            "calories": 60,
            "protein_g": 5,
            "carbs_g": 12,
            "fat_g": 0.5,
            "in_stock": True,
        },
        {
            "id": "candy",
            "name": "Candy",
            "serving_g": 50,
            "calories": 250,
            "protein_g": 1,
            "carbs_g": 40,
            "fat_g": 10,
            "in_stock": False,
        },
    ]
}
FULL_TARGETS = {"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55}
EMPTY_CONSUMED = {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0}


class TestNutritionPlanner(unittest.TestCase):
    def test_remaining_and_today_consumed(self):
        days = [
            NutritionDay(date="2026-07-11", calories=500, protein_g=40, carbs_g=30, fat_g=10),
            NutritionDay(date="2026-07-10", calories=2000, protein_g=200, carbs_g=100, fat_g=50),
        ]
        consumed = today_consumed_from_nutrition(days, as_of="2026-07-11")
        self.assertEqual(consumed["calories"], 500)
        self.assertEqual(consumed["protein_g"], 40)
        self.assertEqual(consumed["source"], "daily_rollup")
        targets = {"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55}
        rem = remaining_macros(targets, consumed)
        self.assertEqual(rem["calories"], 1600)
        self.assertEqual(rem["protein_g"], 170)

    def test_suggest_removals_duplicate_and_supplement(self):
        inv = {
            "ingredients": [
                {
                    "id": "chicken-a",
                    "name": "Chicken breast",
                    "category": "protein",
                    "serving_label": "6 oz",
                    "calories": 280,
                    "protein_g": 52,
                    "carbs_g": 0,
                    "fat_g": 6,
                    "in_stock": True,
                },
                {
                    "id": "chicken-b",
                    "name": "Chicken Breast",
                    "category": "protein",
                    "serving_label": "8 oz",
                    "calories": 300,
                    "protein_g": 50,
                    "carbs_g": 0,
                    "fat_g": 7,
                    "in_stock": True,
                },
                {
                    "id": "mens-vitamins",
                    "name": "Men's Vitamins, Natural Berry Flavor",
                    "category": "carb",
                    "serving_label": "1 serving",
                    "calories": 15,
                    "protein_g": 0,
                    "carbs_g": 4,
                    "fat_g": 0,
                    "in_stock": True,
                },
            ]
        }
        out = suggest_inventory_removals(
            inv,
            targets={"calories": 2100, "protein_g": 210},
            food_logs=[],
            max_suggestions=6,
        )
        self.assertTrue(out["suggestions"])
        names = " ".join(s["name"].lower() for s in out["suggestions"])
        self.assertTrue("vitamin" in names or "chicken" in names)
        for s in out["suggestions"]:
            self.assertEqual(s["action"], "remove")
            self.assertTrue(s.get("reason"))

    def test_suggest_restock_and_catalog(self):
        inv = {
            "ingredients": [
                {
                    "id": "sweet-potato",
                    "name": "Sweet potato",
                    "category": "carb",
                    "serving_label": "1 medium",
                    "calories": 110,
                    "protein_g": 2,
                    "carbs_g": 26,
                    "fat_g": 0,
                    "in_stock": False,
                },
                {
                    "id": "eggs-whole",
                    "name": "Whole eggs",
                    "category": "protein",
                    "serving_label": "3 eggs",
                    "calories": 210,
                    "protein_g": 18,
                    "carbs_g": 2,
                    "fat_g": 15,
                    "in_stock": True,
                },
            ]
        }
        logs = [
            FoodLogEntry(
                date="2026-07-11",
                name="Chicken breast",
                calories=280,
                protein_g=52,
                carbs_g=0,
                fat_g=6,
            ),
            FoodLogEntry(
                date="2026-07-10",
                name="Chicken breast",
                calories=280,
                protein_g=52,
                carbs_g=0,
                fat_g=6,
            ),
        ]
        out = suggest_inventory_staples(
            inv,
            targets={"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55},
            food_logs=logs,
            consumed={"calories": 500, "protein_g": 40},
            max_suggestions=10,
        )
        self.assertTrue(out["suggestions"])
        actions = {s["action"] for s in out["suggestions"]}
        self.assertIn("restock", actions)
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertTrue(any("sweet potato" in n for n in names))
        # Need-based catalog add is allowed; log-frequency must not be the reason.
        for s in out["suggestions"]:
            reason = (s.get("reason") or "").lower()
            self.assertNotIn("logged", reason)
            self.assertNotRegex(reason, r"\d+\s*[×x]|times")
        self.assertEqual(out.get("ranking"), "need")
        self.assertFalse(out.get("log_frequency_positive"))

    def test_today_consumed_falls_back_to_food_logs(self):
        logs = [
            FoodLogEntry(
                date="2026-07-11",
                name="Eggs",
                calories=140,
                protein_g=12,
                carbs_g=1,
                fat_g=10,
            ),
            FoodLogEntry(
                date="2026-07-11",
                name="Oats",
                calories=150,
                protein_g=5,
                carbs_g=27,
                fat_g=3,
            ),
        ]
        consumed = today_consumed_from_nutrition([], as_of="2026-07-11", food_logs=logs)
        self.assertEqual(consumed["calories"], 290.0)
        self.assertEqual(consumed["protein_g"], 17.0)
        self.assertEqual(consumed["source"], "food_logs")
        self.assertEqual(consumed["food_log_count"], 2)

    def test_food_logs_fingerprint_changes_when_logs_change(self):
        logs = [
            FoodLogEntry(
                date="2026-08-24",
                name="Eggs",
                calories=140,
                protein_g=12,
                carbs_g=1,
                fat_g=10,
                time="08:10",
            )
        ]
        empty = food_logs_fingerprint([], consumed={"calories": 0}, day="2026-08-24")
        first = food_logs_fingerprint(
            logs,
            consumed={"calories": 140, "protein_g": 12, "food_log_count": 1},
            day="2026-08-24",
        )
        again = food_logs_fingerprint(
            [logs[0].to_dict()],
            consumed={"calories": 140, "protein_g": 12, "food_log_count": 1},
            day="2026-08-24",
        )
        more = food_logs_fingerprint(
            logs
            + [
                FoodLogEntry(
                    date="2026-08-24",
                    name="Oats",
                    calories=150,
                    protein_g=5,
                    time="09:00",
                )
            ],
            consumed={"calories": 290, "protein_g": 17, "food_log_count": 2},
            day="2026-08-24",
        )
        self.assertEqual(len(first), 16)
        self.assertEqual(first, again)
        self.assertNotEqual(empty, first)
        self.assertNotEqual(first, more)

    def test_meal_plan_excludes_out_of_stock(self):
        inv = {
            "ingredients": [
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "serving_label": "6oz",
                    "calories": 280,
                    "protein_g": 52,
                    "carbs_g": 0,
                    "fat_g": 6,
                    "in_stock": False,
                },
                {
                    "id": "yogurt",
                    "name": "Greek yogurt",
                    "serving_label": "1 cup",
                    "calories": 150,
                    "protein_g": 20,
                    "carbs_g": 8,
                    "fat_g": 2,
                    "in_stock": True,
                },
            ]
        }
        plan = generate_meal_plan(
            inv,
            {"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55},
            {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0},
        )
        names = {i["name"] for i in plan["items"]}
        self.assertNotIn("Chicken", names)
        self.assertTrue(plan.get("in_stock_only"))
        for it in plan["items"]:
            self.assertTrue(it.get("in_stock", True))
        for meal in plan["meals"]:
            for it in meal["items"]:
                self.assertNotEqual(it["name"], "Chicken")

    def test_plan_collapses_repeat_servings(self):
        from rt_dashboard.nutrition_planner import _collapse_plan_items

        collapsed = _collapse_plan_items(
            [
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "servings": 1,
                    "serving_label": "6 oz",
                    "calories": 280,
                    "protein_g": 52,
                    "carbs_g": 0,
                    "fat_g": 6,
                },
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "servings": 1,
                    "serving_label": "6 oz",
                    "calories": 280,
                    "protein_g": 52,
                    "carbs_g": 0,
                    "fat_g": 6,
                },
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "servings": 1,
                    "serving_label": "6 oz",
                    "calories": 280,
                    "protein_g": 52,
                    "carbs_g": 0,
                    "fat_g": 6,
                },
            ]
        )
        self.assertEqual(len(collapsed), 1)
        self.assertEqual(collapsed[0]["servings"], 3)
        self.assertEqual(collapsed[0]["protein_g"], 156.0)
        self.assertEqual(collapsed[0]["calories"], 840.0)

    def test_gram_portions_on_plan_and_normalize(self):
        ing = normalize_ingredient(
            {
                "name": "Tilapia",
                "serving_g": 170,
                "serving_label": "cooked",
                "calories": 220,
                "protein_g": 45,
                "carbs_g": 0,
                "fat_g": 4,
                "in_stock": True,
            }
        )
        self.assertEqual(ing["serving_g"], 170.0)
        self.assertIn("170g", ing["serving_label"])
        # oz label → grams without explicit serving_g
        oz = normalize_ingredient(
            {
                "name": "Turkey",
                "serving_label": "6 oz cooked",
                "calories": 250,
                "protein_g": 50,
                "carbs_g": 0,
                "fat_g": 4,
            }
        )
        self.assertEqual(oz["serving_g"], 170.0)
        self.assertTrue(str(oz["serving_label"]).startswith("170g"))
        self.assertEqual(format_portion_label(serving_g=170, servings=2), "340g")

        inv = {
            "ingredients": [
                {
                    "id": "tilapia",
                    "name": "Tilapia",
                    "serving_g": 170,
                    "serving_label": "170g cooked",
                    "calories": 220,
                    "protein_g": 45,
                    "carbs_g": 0,
                    "fat_g": 4,
                    "in_stock": True,
                }
            ]
        }
        plan = generate_meal_plan(
            inv,
            {"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55},
            {"calories": 1800, "protein_g": 100, "carbs_g": 150, "fat_g": 40},
        )
        self.assertTrue(plan["items"])
        first = plan["items"][0]
        self.assertEqual(first["id"], "tilapia")
        self.assertIn("portion_g", first)
        self.assertTrue(str(first["serving_label"]).endswith("g") or "g" in str(first["serving_label"]))
        # Multi-pick collapses to total grams (not "2 × 170g")
        from rt_dashboard.nutrition_planner import _collapse_plan_items, _plan_item_from_ingredient

        rows = [
            _plan_item_from_ingredient(ing, 1),
            _plan_item_from_ingredient(ing, 1),
        ]
        collapsed = _collapse_plan_items(rows)
        self.assertEqual(len(collapsed), 1)
        self.assertEqual(collapsed[0]["servings"], 2)
        self.assertEqual(collapsed[0]["portion_g"], 340)
        self.assertEqual(collapsed[0]["serving_label"], "340g")

    def test_generate_plan_fills_protein_from_stock(self):
        inv = {
            "ingredients": [
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "serving_label": "8oz",
                    "calories": 370,
                    "protein_g": 70,
                    "carbs_g": 0,
                    "fat_g": 8,
                    "in_stock": True,
                },
                {
                    "id": "rice",
                    "name": "Rice",
                    "serving_label": "1 cup",
                    "calories": 215,
                    "protein_g": 5,
                    "carbs_g": 45,
                    "fat_g": 2,
                    "in_stock": True,
                },
                {
                    "id": "candy",
                    "name": "Candy",
                    "serving_label": "1 bar",
                    "calories": 250,
                    "protein_g": 1,
                    "carbs_g": 40,
                    "fat_g": 10,
                    "in_stock": False,
                },
            ]
        }
        targets = {"calories": 2100, "protein_g": 210, "carbs_g": 180, "fat_g": 55}
        consumed = {"calories": 500, "protein_g": 40, "carbs_g": 30, "fat_g": 10}
        plan = generate_meal_plan(inv, targets, consumed)
        self.assertTrue(plan["items"])
        names = {i["name"] for i in plan["items"]}
        self.assertIn("Chicken", names)
        self.assertNotIn("Candy", names)
        self.assertGreater(plan["planned_totals"]["protein_g"], 0)
        # remaining protein should drop
        self.assertLess(
            plan["remaining_after_plan"]["protein_g"],
            plan["remaining_before_plan"]["protein_g"],
        )

    def test_add_remove_ingredient(self):
        inv = {"ingredients": []}
        inv = add_ingredient(
            inv,
            {
                "name": "Greek yogurt",
                "calories": 100,
                "protein_g": 17,
                "carbs_g": 6,
                "fat_g": 0,
            },
        )
        self.assertEqual(len(inv["ingredients"]), 1)
        iid = inv["ingredients"][0]["id"]
        inv = remove_ingredient(inv, ingredient_id=iid)
        self.assertEqual(len(inv["ingredients"]), 0)

    def test_update_existing_ingredient(self):
        inv = add_ingredient(
            {"ingredients": []},
            {
                "id": "oats",
                "name": "Oats",
                "category": "carb",
                "serving_g": 40,
                "calories": 150,
                "protein_g": 5,
                "carbs_g": 27,
                "fat_g": 3,
                "in_stock": True,
            },
        )
        source = inv
        updated = update_ingredient(
            inv,
            {
                "id": "oats",
                "name": "Rolled oats",
                "category": "carb",
                "serving_g": 80,
                "serving_label": "dry",
                "calories": 300,
                "protein_g": 10,
                "carbs_g": 54,
                "fat_g": 6,
            },
        )
        self.assertEqual(len(updated["ingredients"]), 1)
        row = updated["ingredients"][0]
        self.assertEqual(row["id"], "oats")
        self.assertEqual(row["name"], "Rolled oats")
        self.assertEqual(row["serving_g"], 80.0)
        self.assertEqual(row["calories"], 300.0)
        self.assertEqual(row["protein_g"], 10.0)
        self.assertTrue(row["in_stock"])
        # Source inventory is unchanged until the caller persists (cancel analog).
        self.assertEqual(source["ingredients"][0]["name"], "Oats")
        self.assertEqual(source["ingredients"][0]["calories"], 150.0)

    def test_update_unknown_id_does_not_invent(self):
        inv = add_ingredient(
            {"ingredients": []},
            {
                "id": "oats",
                "name": "Oats",
                "calories": 150,
                "protein_g": 5,
                "carbs_g": 27,
                "fat_g": 3,
            },
        )
        with self.assertRaises(ValueError) as ctx:
            update_ingredient(
                inv,
                {
                    "id": "unicorn-steak",
                    "name": "Unicorn steak",
                    "calories": 900,
                    "protein_g": 80,
                    "carbs_g": 0,
                    "fat_g": 40,
                },
            )
        self.assertIn("not found", str(ctx.exception).lower())
        self.assertEqual(len(inv["ingredients"]), 1)
        self.assertEqual(inv["ingredients"][0]["id"], "oats")

    def test_update_missing_id_is_required(self):
        inv = {"ingredients": [{"id": "oats", "name": "Oats", "calories": 1}]}
        with self.assertRaises(ValueError) as ctx:
            update_ingredient(inv, {"name": "Oats", "calories": 9})
        self.assertIn("id required", str(ctx.exception).lower())
        self.assertEqual(inv["ingredients"][0]["calories"], 1)

    def test_multi_slot_times_and_grams(self):
        now = datetime(2026, 8, 22, 10, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        meals = plan["meals"]
        self.assertGreaterEqual(len(meals), 2)
        self.assertLessEqual(len(meals), 4)
        labels = [m["label"] for m in meals]
        self.assertIn("Next meal", labels)
        self.assertEqual(labels.count("Next meal"), 1)
        stocked_names = {"Chicken", "Rice", "Greek yogurt", "Broccoli"}
        eat_hours = []
        for meal in meals:
            self.assertTrue(meal.get("items"), "do not force empty timed slots")
            self.assertTrue(meal.get("eat_at"))
            self.assertTrue(meal.get("eat_at_label"))
            self.assertEqual(meal.get("timezone"), "America/New_York")
            eat = datetime.fromisoformat(meal["eat_at"])
            self.assertEqual(eat.utcoffset(), ET.utcoffset(eat))
            eat_hours.append((eat.hour, eat.minute))
            for it in meal["items"]:
                self.assertIn(it["name"], stocked_names)
                self.assertNotEqual(it["name"], "Candy")
                self.assertIn("portion_g", it)
                self.assertGreater(it["portion_g"], 0)
                self.assertIn("g", str(it["serving_label"]))
        # Morning plan uses the default lunch / afternoon / dinner hinges.
        self.assertTrue(
            any(hm in ((12, 0), (15, 30), (19, 0), (21, 0)) for hm in eat_hours)
        )
        next_meal = next(m for m in meals if m["label"] == "Next meal")
        next_eat = datetime.fromisoformat(next_meal["eat_at"])
        self.assertGreaterEqual(next_eat, now)
        for meal in meals:
            eat = datetime.fromisoformat(meal["eat_at"])
            if meal["label"] != "Next meal":
                self.assertTrue(eat >= next_eat or eat < now)

    def test_next_meal_is_soonest_upcoming(self):
        now = datetime(2026, 8, 22, 16, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        meals = plan["meals"]
        self.assertGreaterEqual(len(meals), 2)
        next_meal = next(m for m in meals if m["label"] == "Next meal")
        next_eat = datetime.fromisoformat(next_meal["eat_at"])
        self.assertGreaterEqual(next_eat, now)
        upcoming = [
            datetime.fromisoformat(m["eat_at"])
            for m in meals
            if datetime.fromisoformat(m["eat_at"]) >= now
        ]
        self.assertEqual(next_eat, min(upcoming))
        for meal in meals:
            eat = datetime.fromisoformat(meal["eat_at"])
            self.assertGreaterEqual(eat, now - timedelta(minutes=20))
        hours = {
            (datetime.fromisoformat(m["eat_at"]).hour, datetime.fromisoformat(m["eat_at"]).minute)
            for m in meals
        }
        self.assertNotIn((12, 0), hours)
        self.assertNotIn((15, 30), hours)

    def test_eat_slots_override_defaults_without_inventing_food(self):
        now = datetime(2026, 8, 22, 9, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            eat_slots=["13:15", "18:45"],
        )
        meals = plan["meals"]
        self.assertGreaterEqual(len(meals), 1)
        self.assertLessEqual(len(meals), 2)
        times = [datetime.fromisoformat(m["eat_at"]) for m in meals]
        allowed = {
            (13, 15),
            (18, 45),
        }
        for t in times:
            self.assertIn((t.hour, t.minute), allowed)
        names = {it["name"] for m in meals for it in m["items"]}
        self.assertTrue(names <= {"Chicken", "Rice", "Greek yogurt", "Broccoli"})
        self.assertNotIn("Candy", names)

    def test_afternoon_regen_drops_noon_slot(self):
        now = datetime(2026, 8, 22, 15, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        meals = plan["meals"]
        self.assertTrue(meals)
        self.assertNotIn("Earlier meal", [m["label"] for m in meals])
        times = [datetime.fromisoformat(m["eat_at"]) for m in meals]
        for t in times:
            self.assertGreaterEqual(t, now - timedelta(minutes=20))
        hours = {(t.hour, t.minute) for t in times}
        self.assertNotIn((12, 0), hours)
        self.assertIn((15, 30), hours)
        if len(times) >= 2:
            gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
            self.assertTrue(all(g >= 60 * 60 for g in gaps))
        self.assertFalse(all(abs((t - now).total_seconds()) < 120 for t in times))

    def test_grace_keeps_in_progress_slot(self):
        now = datetime(2026, 8, 22, 15, 40, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        hours = {
            (
                datetime.fromisoformat(m["eat_at"]).hour,
                datetime.fromisoformat(m["eat_at"]).minute,
            )
            for m in plan["meals"]
        }
        self.assertIn((15, 30), hours)
        self.assertNotIn((12, 0), hours)
        for m in plan["meals"]:
            eat = datetime.fromisoformat(m["eat_at"])
            self.assertGreaterEqual(eat, now - timedelta(minutes=20))

    def test_late_window_does_not_stack_full_grid(self):
        now = datetime(2026, 8, 22, 21, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            window_start=start,
            window_end=end,
        )
        meals = plan["meals"]
        self.assertLessEqual(len(meals), 1)
        for m in meals:
            eat = datetime.fromisoformat(m["eat_at"])
            self.assertLessEqual(eat, end)
            self.assertGreaterEqual(eat, now - timedelta(minutes=20))

    def test_logged_meals_stay_out_of_upcoming_buckets(self):
        now = datetime(2026, 8, 22, 15, 0, tzinfo=ET)
        logs = [
            {
                "name": "Oatmeal",
                "calories": 300,
                "protein_g": 12,
                "carbs_g": 50,
                "fat_g": 6,
                "time": "08:00",
            }
        ]
        consumed = {"calories": 300, "protein_g": 12, "carbs_g": 50, "fat_g": 6}
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            consumed,
            food_logs_today=logs,
            now=now,
            tz_name="America/New_York",
        )
        self.assertEqual(len(plan["food_logs_today"]), 1)
        self.assertEqual(plan["food_logs_today"][0]["name"], "Oatmeal")
        for m in plan["meals"]:
            eat = datetime.fromisoformat(m["eat_at"])
            self.assertGreaterEqual(eat, now - timedelta(minutes=20))
            names = {it["name"] for it in m["items"]}
            self.assertNotIn("Oatmeal", names)

    def test_resolve_eat_times_drops_past_defaults(self):
        now = datetime(2026, 8, 22, 15, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        times = _resolve_eat_times(3, now=now, start=start, end=end, tz=ET)
        hours = [(t.hour, t.minute) for t in times]
        self.assertNotIn((12, 0), hours)
        self.assertTrue(all(t >= now - timedelta(minutes=20) for t in times))
        self.assertTrue(all(start <= t <= end for t in times))
        self.assertIn((15, 30), hours)
        self.assertIn((19, 0), hours)

    def test_catch_up_is_ahead_over_target_times_window(self):
        now = datetime(2026, 8, 22, 12, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        # frac = 4/14, paced = 2100 * 4/14 = 600; consumed 1020 → ahead 420
        delay = _catch_up_delay(
            consumed={"calories": 1020},
            targets=FULL_TARGETS,
            now=now,
            start=start,
            end=end,
        )
        window = end - start
        expected = (420.0 / 2100.0) * window.total_seconds()
        self.assertAlmostEqual(delay.total_seconds(), expected, delta=1)
        behind = _catch_up_delay(
            consumed=EMPTY_CONSUMED,
            targets=FULL_TARGETS,
            now=now,
            start=start,
            end=end,
        )
        self.assertEqual(behind, timedelta(0))
        on_pace = _catch_up_delay(
            consumed={"calories": 600},
            targets=FULL_TARGETS,
            now=now,
            start=start,
            end=end,
        )
        self.assertEqual(on_pace, timedelta(0))

    def test_ahead_of_pace_delays_first_upcoming_hinge(self):
        now = datetime(2026, 8, 22, 12, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        consumed = {"calories": 1500, "protein_g": 80, "carbs_g": 100, "fat_g": 40}
        times = _resolve_eat_times(
            3,
            now=now,
            start=start,
            end=end,
            tz=ET,
            consumed=consumed,
            targets=FULL_TARGETS,
        )
        self.assertTrue(times)
        catch_up = _catch_up_delay(
            consumed=consumed, targets=FULL_TARGETS, now=now, start=start, end=end
        )
        self.assertGreater(catch_up, timedelta(0))
        floor = now + catch_up
        self.assertGreaterEqual(times[0], floor.replace(second=0, microsecond=0))
        self.assertTrue(all(start <= t <= end for t in times))
        for a, b in zip(times, times[1:]):
            self.assertGreaterEqual(b - a, MIN_MEAL_GAP)

        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            consumed,
            now=now,
            tz_name="America/New_York",
            window_start=start,
            window_end=end,
        )
        meals = plan["meals"]
        self.assertTrue(meals)
        first = datetime.fromisoformat(meals[0]["eat_at"])
        self.assertGreaterEqual(first, floor.replace(second=0, microsecond=0))
        self.assertNotEqual(
            (first.hour, first.minute),
            (12, 0),
            "ahead of pace must not schedule the just-reached hinge at now",
        )

    def test_behind_or_on_pace_keeps_default_hinges(self):
        now = datetime(2026, 8, 22, 12, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        times = _resolve_eat_times(
            3,
            now=now,
            start=start,
            end=end,
            tz=ET,
            consumed=EMPTY_CONSUMED,
            targets=FULL_TARGETS,
        )
        hours = [(t.hour, t.minute) for t in times]
        self.assertIn((12, 0), hours)
        self.assertIn((15, 30), hours)
        self.assertIn((19, 0), hours)

    def test_pace_delay_clamps_to_window_and_gap(self):
        now = datetime(2026, 8, 22, 20, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        delayed = _apply_pace_delay(
            [now, now + timedelta(minutes=30), now + timedelta(hours=2)],
            now=now,
            start=start,
            end=end,
            catch_up=timedelta(hours=4),
        )
        self.assertTrue(delayed)
        self.assertLessEqual(delayed[-1], end)
        self.assertGreaterEqual(delayed[0], now)
        for t in delayed:
            self.assertLessEqual(t, end)
        for a, b in zip(delayed, delayed[1:]):
            self.assertGreaterEqual(b - a, MIN_MEAL_GAP)

    def test_no_invented_grams_when_row_has_no_mass(self):
        inv = {
            "ingredients": [
                {
                    "id": "eggs",
                    "name": "Whole eggs",
                    "serving_label": "3 eggs",
                    "calories": 210,
                    "protein_g": 18,
                    "carbs_g": 2,
                    "fat_g": 15,
                    "in_stock": True,
                }
            ]
        }
        plan = generate_meal_plan(
            inv,
            FULL_TARGETS,
            {"calories": 1800, "protein_g": 180, "carbs_g": 160, "fat_g": 40},
            now=datetime(2026, 8, 22, 11, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        row = plan["items"][0]
        self.assertEqual(row["name"], "Whole eggs")
        self.assertNotIn("portion_g", row)
        self.assertNotIn("serving_g", row)
        self.assertIn("egg", str(row["serving_label"]).lower())
        self.assertNotIn("g", str(row["serving_label"]).lower().replace("egg", ""))
        for meal in plan["meals"]:
            self.assertTrue(meal.get("eat_at"))
            for it in meal["items"]:
                self.assertNotIn("portion_g", it)

    def test_empty_pantry_has_no_timed_slots_or_food(self):
        plan = generate_meal_plan(
            {"ingredients": []},
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=datetime(2026, 8, 22, 12, 0, tzinfo=ET),
        )
        self.assertEqual(plan["meals"], [])
        self.assertEqual(plan["items"], [])
        self.assertEqual(plan["stocked_count"], 0)
        self.assertTrue(plan.get("pantry_dark"))
        self.assertEqual(plan["message"], "Pantry unavailable")
        self.assertFalse(any((m or {}).get("eat_at") for m in plan.get("meals") or []))

    def test_continuous_portion_scale_250g_from_100g_serving(self):
        """100g serving → 250g line is 2.5× macros (not 2× or 3× whole servings)."""
        chicken = {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 100,
            "serving_label": "100g",
            "calories": 110,
            "protein_g": 23,
            "carbs_g": 0,
            "fat_g": 1.2,
            "in_stock": True,
        }
        inv = {"ingredients": [chicken]}
        # Remaining exactly 2.5 servings: 275 kcal / 57.5g protein.
        consumed = {
            "calories": 2100 - 275,
            "protein_g": 210 - 57.5,
            "carbs_g": 180,
            "fat_g": 55,
        }
        plan = generate_meal_plan(
            inv,
            FULL_TARGETS,
            consumed,
            now=datetime(2026, 8, 23, 11, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        row = plan["items"][0]
        self.assertEqual(row["id"], "chicken")
        self.assertEqual(row["portion_g"], 250)
        self.assertEqual(row["servings"], 2.5)
        self.assertEqual(row["serving_label"], "250g")
        self.assertEqual(row["calories"], 275.0)
        self.assertEqual(row["protein_g"], 57.5)
        self.assertEqual(row["carbs_g"], 0.0)
        self.assertEqual(row["fat_g"], 3.0)
        # Whole-serving-only fill would be 2× (220/46) or 3× (330/69).
        self.assertNotEqual(row["servings"], 2)
        self.assertNotEqual(row["servings"], 3)
        self.assertNotEqual(row["portion_g"], 200)
        self.assertNotEqual(row["portion_g"], 300)

    def test_partial_25g_fits_better_than_whole_serving(self):
        chicken = {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 100,
            "serving_label": "100g",
            "calories": 110,
            "protein_g": 23,
            "carbs_g": 0,
            "fat_g": 1.2,
            "in_stock": True,
        }
        # ~0.25 serving leftover protein; calories still open so we don't early-exit.
        plan = generate_meal_plan(
            {"ingredients": [chicken]},
            FULL_TARGETS,
            {
                "calories": 1600,
                "protein_g": 210 - 5.75,
                "carbs_g": 160,
                "fat_g": 50,
            },
            now=datetime(2026, 8, 23, 11, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        row = plan["items"][0]
        self.assertEqual(row["portion_g"], 25)
        self.assertEqual(row["servings"], 0.25)
        self.assertEqual(row["calories"], 27.5)
        self.assertEqual(row["protein_g"], 5.8)
        self.assertLess(row["portion_g"], 100)

    def test_fill_is_not_whole_serving_only_when_serving_g_present(self):
        ing = {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 100,
            "calories": 110,
            "protein_g": 23,
            "carbs_g": 0,
            "fat_g": 1.2,
        }
        rem = {"calories": 275, "protein_g": 57.5, "carbs_g": 0, "fat_g": 0}
        pick = _pick_continuous_portion(
            ing, rem, cal_ceiling=275 + 80, totals={"calories": 0}
        )
        self.assertIsNotNone(pick)
        servings, portion_g = pick
        self.assertEqual(portion_g, 250)
        self.assertAlmostEqual(servings, 2.5)
        self.assertNotEqual(servings, 1.0)
        self.assertNotEqual(servings, 2.0)
        self.assertNotEqual(servings, 3.0)
        scaled = _macros_for_portion(ing, portion_g=250)
        self.assertEqual(scaled["calories"], 275.0)
        self.assertEqual(scaled["protein_g"], 57.5)

    def test_plan_item_fractional_portion_macros(self):
        ing = {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 100,
            "serving_label": "100g",
            "calories": 110,
            "protein_g": 23,
            "carbs_g": 0,
            "fat_g": 1.2,
        }
        row = _plan_item_from_ingredient(ing, portion_g=250)
        self.assertEqual(row["portion_g"], 250)
        self.assertEqual(row["servings"], 2.5)
        self.assertEqual(row["calories"], 275.0)
        self.assertEqual(row["protein_g"], 57.5)
        self.assertEqual(format_plan_portion(row), "250g")

    def test_scale_plan_item_does_not_invent_grams(self):
        ing = {
            "id": "eggs",
            "name": "Whole eggs",
            "serving_label": "3 eggs",
            "calories": 210,
            "protein_g": 18,
            "carbs_g": 2,
            "fat_g": 15,
        }
        row = scale_plan_item_to_inventory(
            {"name": "Whole eggs", "portion_g": 250, "calories": 400},
            ing,
        )
        self.assertNotIn("portion_g", row)
        self.assertNotIn("serving_g", row)
        self.assertIn("egg", str(row["serving_label"]).lower())

    def test_format_plan_portion_prefers_grams(self):
        self.assertEqual(
            format_plan_portion({"portion_g": 250, "serving_label": "1 serving"}),
            "250g",
        )
        self.assertEqual(
            format_plan_portion({"serving_label": "3 eggs"}),
            "3 eggs",
        )

    def test_nourish_round_5g_min_25g(self):
        """Nourish AC: continuous portion_g rounds ~5g, min ~25g."""
        self.assertEqual(_round_portion_g(27, serving_g=100), 25)
        self.assertEqual(_round_portion_g(28, serving_g=100), 30)
        self.assertEqual(_round_portion_g(12, serving_g=100), 0)
        self.assertEqual(_round_portion_g(23, serving_g=100), 25)
        self.assertEqual(_round_portion_g(250.4, serving_g=100), 250)
        self.assertEqual(_round_portion_g(252.6, serving_g=100), 255)
        # Far below min is not a pick. Near-min snaps up to 25g, not 10/15/20.
        self.assertEqual(_round_portion_g(10, serving_g=100), 0)
        self.assertEqual(_round_portion_g(15, serving_g=100), 25)
        self.assertEqual(_round_portion_g(20, serving_g=100), 25)

    def test_nourish_per_gram_scale_and_soft_ceiling(self):
        ing = {
            "id": "chicken",
            "name": "Chicken",
            "serving_g": 100,
            "calories": 110,
            "protein_g": 23,
            "carbs_g": 0,
            "fat_g": 1.2,
        }
        # Protein leftover wants ~348g; calorie room is only ~170 kcal → ~155g.
        rem = {"calories": 90, "protein_g": 80, "carbs_g": 0, "fat_g": 0}
        pick = _pick_continuous_portion(
            ing, rem, cal_ceiling=170, totals={"calories": 0}
        )
        self.assertIsNotNone(pick)
        _servings, portion_g = pick
        self.assertGreaterEqual(portion_g, 25)
        self.assertEqual(portion_g % 5, 0)
        self.assertLess(portion_g, 200)
        macros = _macros_for_portion(ing, portion_g=portion_g)
        self.assertLessEqual(macros["calories"], 170 + 40)
        self.assertAlmostEqual(macros["calories"], 110 * (portion_g / 100), places=1)
        self.assertAlmostEqual(macros["protein_g"], 23 * (portion_g / 100), places=1)

    def test_nourish_plan_portions_are_5g_min_25_in_stock(self):
        now = datetime(2026, 8, 23, 10, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        stocked = {"Chicken", "Rice", "Greek yogurt", "Broccoli"}
        for it in plan["items"]:
            self.assertIn(it["name"], stocked)
            self.assertNotEqual(it["name"], "Candy")
            self.assertIn("portion_g", it)
            self.assertGreaterEqual(it["portion_g"], 25)
            self.assertEqual(it["portion_g"] % 5, 0)
            sg = float(it["serving_g"])
            scale = it["portion_g"] / sg
            base = next(
                x for x in STOCKED_CUTTING["ingredients"] if x["id"] == it["id"]
            )
            self.assertAlmostEqual(it["calories"], float(base["calories"]) * scale, places=1)
            self.assertAlmostEqual(it["protein_g"], float(base["protein_g"]) * scale, places=1)
        for meal in plan["meals"]:
            for it in meal["items"]:
                self.assertIn(it["name"], stocked)
                self.assertGreaterEqual(it["portion_g"], 25)

    def test_ui_keeps_portion_g_primary(self):
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = js.find("function formatPlanPortion")
        self.assertGreater(start, 0)
        fn = js[start : start + 450]
        pg_at = fn.find("portion_g")
        label_at = fn.find("serving_label")
        self.assertGreater(pg_at, 0)
        self.assertGreater(label_at, pg_at)
        self.assertIn("Math.round(pg)", fn)

    def test_low_remaining_does_not_force_four_slots(self):
        inv = {
            "ingredients": [
                {
                    "id": "yogurt",
                    "name": "Greek yogurt",
                    "serving_g": 200,
                    "calories": 130,
                    "protein_g": 20,
                    "carbs_g": 8,
                    "fat_g": 0,
                    "in_stock": True,
                }
            ]
        }
        plan = generate_meal_plan(
            inv,
            FULL_TARGETS,
            {"calories": 1950, "protein_g": 190, "carbs_g": 170, "fat_g": 50},
            now=datetime(2026, 8, 22, 17, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertLessEqual(len(plan["meals"]), 2)
        for meal in plan["meals"]:
            self.assertTrue(meal["items"])
            self.assertTrue(meal.get("eat_at"))

    def test_logged_serving_needs_and_requires_grams(self):
        logged = {
            "name": "Chicken breast",
            "serving_label": "1 logged serving (avg)",
            "calories": 389.2,
            "protein_g": 72.8,
            "carbs_g": 0,
            "fat_g": 7.3,
        }
        self.assertTrue(needs_serving_grams(logged))
        self.assertTrue(serving_grams_required(logged))
        self.assertFalse(
            serving_grams_required({**logged, "serving_g": 170})
        )
        self.assertFalse(
            needs_serving_grams({**logged, "serving_label": "170g"})
        )
        self.assertFalse(
            serving_grams_required(
                {
                    "name": "Whole eggs",
                    "serving_label": "3 eggs",
                    "calories": 210,
                    "protein_g": 18,
                    "carbs_g": 2,
                    "fat_g": 15,
                }
            )
        )

    def test_logged_serving_add_blocked_without_grams(self):
        with self.assertRaises(ValueError) as ctx:
            add_ingredient(
                {"ingredients": []},
                {
                    "name": "Chicken breast",
                    "serving_label": "1 logged serving (avg)",
                    "calories": 389.2,
                    "protein_g": 72.8,
                    "carbs_g": 0,
                    "fat_g": 7.3,
                },
            )
        self.assertIn("serving grams required", str(ctx.exception).lower())
        self.assertIn("logged serving", str(ctx.exception).lower())
        self.assertEqual(str(ctx.exception), SERVING_GRAMS_REQUIRED_MSG)

    def test_logged_serving_update_blocked_without_grams(self):
        inv = {
            "ingredients": [
                {
                    "id": "chicken-breast",
                    "name": "Chicken breast",
                    "serving_label": "1 logged serving (avg)",
                    "calories": 389.2,
                    "protein_g": 72.8,
                    "carbs_g": 0,
                    "fat_g": 7.3,
                    "in_stock": True,
                }
            ]
        }
        with self.assertRaises(ValueError) as ctx:
            update_ingredient(
                inv,
                {
                    "id": "chicken-breast",
                    "name": "Chicken breast",
                    "serving_label": "1 logged serving (avg)",
                    "calories": 389.2,
                    "protein_g": 72.8,
                },
            )
        self.assertIn("serving grams required", str(ctx.exception).lower())

    def test_logged_serving_add_with_user_grams_biases_label(self):
        inv = add_ingredient(
            {"ingredients": []},
            {
                "id": "chicken-breast",
                "name": "Chicken breast",
                "serving_label": "1 logged serving (avg)",
                "serving_g": 100,
                "calories": 110,
                "protein_g": 23,
                "carbs_g": 0,
                "fat_g": 1.2,
                "in_stock": True,
            },
        )
        row = inv["ingredients"][0]
        self.assertEqual(row["serving_g"], 100.0)
        self.assertTrue(str(row["serving_label"]).startswith("100g"))
        # User-supplied mass only — no invented pantry grams.
        self.assertNotIn("170", str(row["serving_label"]))

    def test_logged_serving_with_grams_plan_emits_250g(self):
        inv = add_ingredient(
            {"ingredients": []},
            {
                "id": "chicken-breast",
                "name": "Chicken breast",
                "serving_label": "1 logged serving (avg)",
                "serving_g": 100,
                "calories": 110,
                "protein_g": 23,
                "carbs_g": 0,
                "fat_g": 1.2,
                "in_stock": True,
            },
        )
        plan = generate_meal_plan(
            inv,
            FULL_TARGETS,
            {
                "calories": 2100 - 275,
                "protein_g": 210 - 57.5,
                "carbs_g": 180,
                "fat_g": 55,
            },
            now=datetime(2026, 8, 23, 11, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        row = plan["items"][0]
        self.assertEqual(row["id"], "chicken-breast")
        self.assertEqual(row["portion_g"], 250)
        self.assertEqual(row["serving_label"], "250g")
        self.assertEqual(format_plan_portion(row), "250g")
        self.assertEqual(plan["serving_grams_nudge"], "")

    def test_plan_nudge_when_stocked_logged_serving_lacks_grams(self):
        inv = {
            "ingredients": [
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "serving_label": "1 logged serving (avg)",
                    "calories": 110,
                    "protein_g": 23,
                    "carbs_g": 0,
                    "fat_g": 1.2,
                    "in_stock": True,
                }
            ]
        }
        plan = generate_meal_plan(
            inv,
            FULL_TARGETS,
            {"calories": 1800, "protein_g": 160, "carbs_g": 160, "fat_g": 40},
            now=datetime(2026, 8, 23, 11, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertTrue(plan["items"])
        self.assertNotIn("portion_g", plan["items"][0])
        self.assertNotIn("250g", str(plan["items"][0].get("serving_label") or ""))
        self.assertIn("logged serving", plan["items"][0]["serving_label"].lower())
        self.assertIn("Set serving grams on Chicken", plan["serving_grams_nudge"])
        self.assertIn("weighable portions", plan["serving_grams_nudge"])
        self.assertEqual(
            serving_grams_nudge_text(plan["items"]),
            plan["serving_grams_nudge"],
        )


def _ing(iid, name, **kwargs):
    row = {
        "id": iid,
        "name": name,
        "category": kwargs.pop("category", "other"),
        "serving_label": kwargs.pop("serving_label", "1 serving"),
        "calories": kwargs.pop("calories", 100),
        "protein_g": kwargs.pop("protein_g", 0),
        "carbs_g": kwargs.pop("carbs_g", 0),
        "fat_g": kwargs.pop("fat_g", 0),
        "in_stock": kwargs.pop("in_stock", True),
    }
    row.update(kwargs)
    return row


class TestMealPlanFoodQuality(unittest.TestCase):
    """#501: empty-plan regen, veg-before-shake, soft fiber, shake cap, 210P."""

    def test_protein_floor_stays_210(self):
        self.assertEqual(DEFAULT_TARGETS["protein_g"], 210)
        self.assertEqual(DEFAULT_TARGETS["calories"], 2100)
        plan = generate_meal_plan({"ingredients": []}, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertEqual(plan["targets"]["protein_g"], 210)
        self.assertEqual(plan["targets"]["calories"], 2100)

    def test_stocked_pantry_yields_non_empty_plan(self):
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                ),
                _ing(
                    "rice",
                    "Brown rice",
                    category="carb",
                    calories=215,
                    protein_g=5,
                    carbs_g=45,
                    fat_g=2,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=5,
                ),
                _ing(
                    "candy",
                    "Candy",
                    category="other",
                    calories=250,
                    protein_g=1,
                    carbs_g=40,
                    fat_g=10,
                    in_stock=False,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertTrue(plan["items"], msg=plan.get("message"))
        self.assertTrue(plan["meals"])
        self.assertFalse(plan["notes"]["empty_plan"])
        names = {i["name"] for i in plan["items"]}
        self.assertNotIn("Candy", names)
        self.assertTrue(names <= {"Chicken breast", "Brown rice", "Broccoli"})
        self.assertGreater(plan["planned_totals"]["protein_g"], 0)

    def test_veg_slot_before_shake_fill(self):
        inv = {
            "ingredients": [
                _ing(
                    "whey",
                    "Chocolate whey protein",
                    category="protein",
                    calories=120,
                    protein_g=30,
                    carbs_g=3,
                    fat_g=1,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=5,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertTrue(plan["items"])
        names = [i["name"] for i in plan["items"]]
        self.assertIn("Broccoli", names)
        self.assertTrue(plan["notes"]["veg_slot_filled"])
        veg_idx = names.index("Broccoli")
        shake_idxs = [i for i, n in enumerate(names) if "whey" in n.lower()]
        self.assertTrue(shake_idxs)
        self.assertLessEqual(veg_idx, min(shake_idxs))
        kinds = {h["kind"] for h in plan["honesty"]}
        self.assertNotIn("veg_slot", kinds)

    def test_soft_fiber_biases_fill_without_inventing(self):
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=8,
                ),
                _ing(
                    "oats",
                    "Oats",
                    category="carb",
                    calories=150,
                    protein_g=5,
                    carbs_g=27,
                    fat_g=3,
                    fiber_g=4,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        names = {i["name"] for i in plan["items"]}
        self.assertTrue({"Broccoli", "Oats"} & names)
        self.assertLessEqual(SOFT_FIBER_TARGET_G, 30)
        self.assertGreaterEqual(SOFT_FIBER_TARGET_G, 25)
        blocked = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                ),
                _ing(
                    "spinach",
                    "Spinach",
                    category="veg",
                    calories=20,
                    protein_g=2,
                    carbs_g=3,
                    fiber_g=2,
                    in_stock=False,
                ),
            ]
        }
        miss = generate_meal_plan(blocked, FULL_TARGETS, EMPTY_CONSUMED)
        miss_names = {i["name"] for i in miss["items"]}
        self.assertNotIn("Spinach", miss_names)
        self.assertTrue(miss["notes"]["fiber_miss"])
        self.assertTrue(any(h["kind"] == "fiber" for h in miss["honesty"]))

    def test_shake_cap_when_whole_food_protein_exists(self):
        inv = {
            "ingredients": [
                _ing(
                    "whey",
                    "Whey isolate",
                    category="protein",
                    calories=110,
                    protein_g=40,
                    carbs_g=2,
                    fat_g=1,
                ),
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=20,
                    fat_g=6,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        shake_servings = sum(
            int(i.get("servings") or 1) for i in plan["items"] if is_shake_or_powder(i)
        )
        shake_p = sum(
            float(i.get("protein_g") or 0) for i in plan["items"] if is_shake_or_powder(i)
        )
        self.assertLessEqual(shake_servings, SHAKE_MAX_SERVINGS)
        self.assertLessEqual(shake_p, SHAKE_MAX_POWDER_PROTEIN_G + 0.05)
        self.assertTrue(any(i["name"] == "Chicken breast" for i in plan["items"]))
        self.assertFalse(plan["notes"]["shake_cap_escaped"])
        self.assertTrue(
            plan["notes"]["shake_cap_applied"] or shake_servings <= SHAKE_MAX_SERVINGS
        )

    def test_shake_cap_escape_when_pantry_cannot_hit_210p(self):
        inv = {
            "ingredients": [
                _ing(
                    "whey",
                    "Chocolate whey protein",
                    category="protein",
                    calories=120,
                    protein_g=30,
                    carbs_g=3,
                    fat_g=1,
                )
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertTrue(plan["items"])
        self.assertTrue(plan["notes"]["shake_cap_escaped"])
        shake_servings = sum(int(i.get("servings") or 1) for i in plan["items"])
        self.assertGreater(shake_servings, SHAKE_MAX_SERVINGS)
        self.assertTrue(any(h["kind"] == "shake_cap" for h in plan["honesty"]))
        self.assertTrue(all(is_shake_or_powder(i) for i in plan["items"]))

    def test_pantry_blocked_empty_plan_is_honest_not_silent(self):
        inv = {
            "ingredients": [
                _ing(
                    "dessert",
                    "Giant dessert",
                    category="other",
                    calories=900,
                    protein_g=2,
                    carbs_g=120,
                    fat_g=40,
                )
            ]
        }
        consumed = {"calories": 2010, "protein_g": 20, "carbs_g": 160, "fat_g": 50}
        plan = generate_meal_plan(inv, FULL_TARGETS, consumed)
        self.assertFalse(plan["items"])
        self.assertFalse(plan["meals"])
        self.assertTrue(plan["notes"]["empty_plan"])
        self.assertEqual(plan["notes"]["empty_plan_reason"], "pantry_blocked")
        self.assertTrue(plan["notes"]["regen_attempted"])
        self.assertTrue(any(h["kind"] == "empty_plan" for h in plan["honesty"]))
        self.assertIn("No plan", plan["message"])
        self.assertTrue(
            any("invent" in (h.get("text") or "").lower() for h in plan["honesty"])
            or "invent" in (plan.get("message") or "").lower()
        )
        self.assertEqual({i["name"] for i in plan["items"]}, set())

    def test_empty_stock_is_pantry_unavailable_not_no_stock(self):
        """Empty ingredients list is a dark pantry — never no_stock."""
        plan = generate_meal_plan({"ingredients": []}, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertFalse(plan["items"])
        self.assertTrue(plan.get("pantry_dark"))
        self.assertEqual(plan["notes"]["empty_plan_reason"], "pantry_unavailable")
        self.assertNotEqual(plan["notes"]["empty_plan_reason"], "no_stock")
        self.assertTrue(any(h["kind"] == "empty_plan" for h in plan["honesty"]))

    def test_oos_stock_is_no_stock_not_dark(self):
        """Known pantry with nothing in stock is no_stock, not pantry_unavailable."""
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    in_stock=False,
                )
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertFalse(plan["items"])
        self.assertFalse(plan.get("pantry_dark"))
        self.assertEqual(plan["notes"]["empty_plan_reason"], "no_stock")
        self.assertTrue(any(h["kind"] == "empty_plan" for h in plan["honesty"]))


class TestMealPlanDiversity(unittest.TestCase):
    """#513: distinct ingredients secondary under target closeness + ε."""

    def _stocked_two_veg(self):
        return {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    serving_g=170,
                ),
                _ing(
                    "rice",
                    "Brown rice",
                    category="carb",
                    calories=215,
                    protein_g=5,
                    carbs_g=45,
                    fat_g=2,
                    serving_g=195,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=5,
                    serving_g=180,
                ),
                _ing(
                    "spinach",
                    "Spinach",
                    category="veg",
                    calories=20,
                    protein_g=2,
                    carbs_g=3,
                    fiber_g=2,
                    serving_g=85,
                ),
                _ing(
                    "yogurt",
                    "Greek yogurt",
                    category="protein",
                    calories=130,
                    protein_g=20,
                    carbs_g=8,
                    fat_g=0,
                    serving_g=200,
                ),
                _ing(
                    "candy",
                    "Candy",
                    category="other",
                    calories=250,
                    protein_g=1,
                    carbs_g=40,
                    fat_g=10,
                    in_stock=False,
                ),
            ]
        }

    def test_primary_closeness_secondary_diversity_eps_documented(self):
        """AC1: primary = closeness, secondary = distinct ingredients + ε."""
        self.assertEqual(DIVERSITY_EPS["calories"], 80.0)
        self.assertEqual(DIVERSITY_EPS["protein_g"], 8.0)
        self.assertEqual(DIVERSITY_EPS_KCAL, 80.0)
        self.assertEqual(DIVERSITY_EPS_PROTEIN_G, 8.0)
        doc = generate_meal_plan.__doc__ or ""
        self.assertIn("primary", doc.lower())
        self.assertIn("secondary", doc.lower())
        self.assertIn("DIVERSITY_EPS", doc)
        plan = generate_meal_plan(self._stocked_two_veg(), FULL_TARGETS, EMPTY_CONSUMED)
        self.assertEqual(plan["notes"]["diversity_primary"], "target_closeness")
        self.assertEqual(plan["notes"]["diversity_secondary"], "distinct_ingredients")
        self.assertEqual(plan["notes"]["diversity_eps_kcal"], 80.0)
        self.assertEqual(plan["notes"]["diversity_eps_protein_g"], 8.0)
        best = {"calories": 100.0, "protein_g": 10.0, "carbs_g": 20.0, "fat_g": 5.0}
        self.assertTrue(
            within_diversity_eps(
                best,
                {"calories": 180.0, "protein_g": 18.0, "carbs_g": 35.0, "fat_g": 13.0},
            )
        )
        self.assertFalse(
            within_diversity_eps(
                best,
                {"calories": 181.0, "protein_g": 10.0, "carbs_g": 20.0, "fat_g": 5.0},
            )
        )
        self.assertFalse(
            within_diversity_eps(
                best,
                {"calories": 100.0, "protein_g": 18.1, "carbs_g": 20.0, "fat_g": 5.0},
            )
        )

    def test_stocked_two_veg_uses_both(self):
        """AC2: ≥2 distinct veg when both close the gap; no off-pantry foods."""
        plan = generate_meal_plan(self._stocked_two_veg(), FULL_TARGETS, EMPTY_CONSUMED)
        self.assertTrue(plan["items"], msg=plan.get("message"))
        names = {i["name"] for i in plan["items"]}
        self.assertNotIn("Candy", names)
        veg_names = {
            i["name"]
            for i in plan["items"]
            if i.get("is_veg_or_fruit") or is_veg_or_fruit(i)
        }
        self.assertGreaterEqual(len(veg_names), 2, msg=f"veg={veg_names} items={names}")
        self.assertTrue({"Broccoli", "Spinach"} <= veg_names)
        self.assertGreaterEqual(plan["notes"]["distinct_ingredients"], 2)
        self.assertFalse(plan["notes"]["diversity_limited"])
        self.assertFalse(any(h["kind"] == "diversity" for h in plan["honesty"]))
        meal_veg = set()
        for meal in plan["meals"]:
            for it in meal.get("items") or []:
                if it.get("is_veg_or_fruit") or is_veg_or_fruit(it):
                    meal_veg.add(it["name"])
        self.assertGreaterEqual(len(meal_veg), 2)

    def test_thin_pantry_repeats_without_inventing(self):
        """AC3: thin pantry may repeat; honest limited-diversity note; no invented food."""
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    serving_g=170,
                ),
                _ing(
                    "spinach",
                    "Spinach",
                    category="veg",
                    calories=20,
                    protein_g=2,
                    carbs_g=3,
                    fiber_g=2,
                    serving_g=85,
                    in_stock=False,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        names = {i["name"] for i in plan["items"]}
        self.assertEqual(names, {"Chicken breast"})
        self.assertNotIn("Spinach", names)
        self.assertTrue(plan["items"])
        chicken = plan["items"][0]
        self.assertGreater(float(chicken.get("servings") or 1), 1.05)
        self.assertEqual(plan["notes"]["distinct_ingredients"], 1)
        self.assertTrue(plan["notes"]["diversity_limited"])
        self.assertTrue(any(h["kind"] == "diversity" for h in plan["honesty"]))
        self.assertTrue(
            any(
                "not inventing" in (h.get("text") or "").lower()
                for h in plan["honesty"]
                if h.get("kind") == "diversity"
            )
        )

    def test_protein_not_worsened_beyond_eps(self):
        """AC4: 210P closeness not worse than ε on the happy-path fixture."""
        plan = generate_meal_plan(
            self._stocked_two_veg(),
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=datetime(2026, 8, 22, 15, 0, tzinfo=ET),
            tz_name="America/New_York",
        )
        self.assertEqual(plan["targets"]["protein_g"], 210)
        rem_p = float(plan["remaining_after_plan"]["protein_g"])
        planned_p = float(plan["planned_totals"]["protein_g"])
        self.assertLessEqual(rem_p, DIVERSITY_EPS_PROTEIN_G)
        self.assertGreaterEqual(planned_p, 210 - DIVERSITY_EPS_PROTEIN_G)
        rem_cal = float(plan["remaining_after_plan"]["calories"])
        self.assertLessEqual(rem_cal, DIVERSITY_EPS_KCAL + 50)

    def test_veg_before_shake_and_shake_cap_still_hold(self):
        """AC5: #501 veg-before-shake + shake cap with escape still hold."""
        before_shake = {
            "ingredients": [
                _ing(
                    "whey",
                    "Chocolate whey protein",
                    category="protein",
                    calories=120,
                    protein_g=30,
                    carbs_g=3,
                    fat_g=1,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=5,
                ),
            ]
        }
        plan = generate_meal_plan(before_shake, FULL_TARGETS, EMPTY_CONSUMED)
        names = [i["name"] for i in plan["items"]]
        self.assertIn("Broccoli", names)
        self.assertTrue(plan["notes"]["veg_slot_filled"])
        veg_idx = names.index("Broccoli")
        shake_idxs = [i for i, n in enumerate(names) if "whey" in n.lower()]
        self.assertTrue(shake_idxs)
        self.assertLessEqual(veg_idx, min(shake_idxs))
        cap = {
            "ingredients": [
                _ing(
                    "whey",
                    "Whey isolate",
                    category="protein",
                    calories=110,
                    protein_g=40,
                    carbs_g=2,
                    fat_g=1,
                ),
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=20,
                    fat_g=6,
                ),
            ]
        }
        capped = generate_meal_plan(cap, FULL_TARGETS, EMPTY_CONSUMED)
        shake_servings = sum(
            float(i.get("servings") or 1)
            for i in capped["items"]
            if is_shake_or_powder(i)
        )
        shake_p = sum(
            float(i.get("protein_g") or 0)
            for i in capped["items"]
            if is_shake_or_powder(i)
        )
        self.assertLessEqual(shake_servings, SHAKE_MAX_SERVINGS + 0.05)
        self.assertLessEqual(shake_p, SHAKE_MAX_POWDER_PROTEIN_G + 0.05)
        self.assertTrue(any(i["name"] == "Chicken breast" for i in capped["items"]))
        self.assertFalse(capped["notes"]["shake_cap_escaped"])
        escape = generate_meal_plan(
            {
                "ingredients": [
                    _ing(
                        "whey",
                        "Chocolate whey protein",
                        category="protein",
                        calories=120,
                        protein_g=30,
                        carbs_g=3,
                        fat_g=1,
                    )
                ]
            },
            FULL_TARGETS,
            EMPTY_CONSUMED,
        )
        self.assertTrue(escape["notes"]["shake_cap_escaped"])
        self.assertTrue(any(h["kind"] == "shake_cap" for h in escape["honesty"]))

    def test_stored_targets_unchanged(self):
        """AC7: no stored target number change (2100 / 210P / 180C / 55F)."""
        self.assertEqual(DEFAULT_TARGETS["calories"], 2100)
        self.assertEqual(DEFAULT_TARGETS["protein_g"], 210)
        self.assertEqual(DEFAULT_TARGETS["carbs_g"], 180)
        self.assertEqual(DEFAULT_TARGETS["fat_g"], 55)
        import json

        checked = 0
        for path in (
            ROOT / "fitness" / "nutrition" / "targets.json",
            ROOT.parents[0] / "fitness" / "nutrition" / "targets.json",
        ):
            if not path.is_file():
                continue
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(float(stored["calories"]), 2100, msg=str(path))
            self.assertEqual(float(stored["protein_g"]), 210, msg=str(path))
            self.assertEqual(float(stored["carbs_g"]), 180, msg=str(path))
            self.assertEqual(float(stored["fat_g"]), 55, msg=str(path))
            checked += 1
        self.assertGreaterEqual(checked, 1)
        plan = generate_meal_plan({"ingredients": []}, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertEqual(plan["targets"]["protein_g"], 210)
        self.assertEqual(plan["targets"]["calories"], 2100)


class TestInventoryNeedSuggestions(unittest.TestCase):
    """#502 need-based add/remove · #503 portion_g optional · #504 Nourish deltas."""

    def test_protein_floor_stays_210(self):
        self.assertEqual(DEFAULT_TARGETS["protein_g"], 210)
        self.assertEqual(DEFAULT_TARGETS["calories"], 2100)

    def test_high_log_junk_does_not_outrank_need_produce(self):
        """AC1: log-frequency is not a positive add signal."""
        inv = {
            "ingredients": [
                _ing(
                    "whey",
                    "Whey protein",
                    category="protein",
                    calories=120,
                    protein_g=24,
                    carbs_g=3,
                    fat_g=1,
                    serving_g=30,
                ),
            ]
        }
        logs = [
            FoodLogEntry(
                date="2026-09-01",
                name="Candy bar",
                calories=250,
                protein_g=2,
                carbs_g=40,
                fat_g=10,
            )
        ] * 12
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=logs,
            consumed=EMPTY_CONSUMED,
            max_suggestions=10,
        )
        self.assertEqual(out.get("ranking"), "need")
        self.assertFalse(out.get("log_frequency_positive"))
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertFalse(any("candy" in n for n in names))
        for s in out["suggestions"]:
            blob = f"{s.get('reason') or ''} {s.get('need') or ''}".lower()
            self.assertNotIn("logged", blob)
            self.assertNotRegex(blob, r"\d+\s*[×x]|times")
        veg = [
            s
            for s in out["suggestions"]
            if s.get("action") == "add"
            and (
                (s.get("category") or "") == "veg"
                or "broccoli" in (s.get("name") or "").lower()
                or "spinach" in (s.get("name") or "").lower()
            )
        ]
        self.assertTrue(veg, msg=names)

    def test_add_includes_catalog_food_absent_from_logs(self):
        """AC2: catalog produce never logged still surfaces for a stated need."""
        inv = {
            "ingredients": [
                _ing(
                    "eggs",
                    "Whole eggs",
                    category="protein",
                    calories=210,
                    protein_g=18,
                    carbs_g=2,
                    fat_g=15,
                    serving_g=150,
                ),
            ]
        }
        logs = [
            FoodLogEntry(
                date="2026-09-02",
                name="Whey protein",
                calories=120,
                protein_g=24,
                carbs_g=3,
                fat_g=1,
            )
        ] * 8
        logged_names = {str(f.name).lower() for f in logs}
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=logs,
            consumed=EMPTY_CONSUMED,
            max_suggestions=10,
        )
        adds = [s for s in out["suggestions"] if s.get("action") == "add"]
        self.assertTrue(adds)
        absent = [
            s
            for s in adds
            if not any(
                tok in logged_names for tok in (s.get("name") or "").lower().split()
            )
        ]
        self.assertTrue(absent, msg=[s.get("name") for s in adds])
        veg_or_fiber = [
            s
            for s in absent
            if inventory_gap_role(s) == "veg_fiber"
            or (s.get("category") or "") == "veg"
            or "broccoli" in (s.get("name") or "").lower()
        ]
        self.assertTrue(veg_or_fiber, msg=[s.get("name") for s in absent])
        pick = veg_or_fiber[0]
        self.assertTrue(pick.get("need") or pick.get("reason"))
        self.assertNotIn("logged", (pick.get("reason") or "").lower())

    def test_each_add_has_need_reason(self):
        """AC3: human-readable need reason, not log count."""
        inv = {"ingredients": [_ing("eggs", "Eggs", category="protein", protein_g=18, calories=210)]}
        out = suggest_inventory_staples(
            inv, targets=FULL_TARGETS, food_logs=[], consumed=EMPTY_CONSUMED
        )
        adds = [s for s in out["suggestions"] if s.get("action") == "add"]
        self.assertTrue(adds)
        for s in adds:
            reason = (s.get("need") or s.get("reason") or "").strip()
            self.assertTrue(reason)
            self.assertNotIn("logged", reason.lower())
            self.assertTrue(s.get("proposal"))

    def test_rare_log_alone_does_not_propose_remove(self):
        """AC4: in-stock chicken never logged is not a removal candidate."""
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    serving_g=170,
                ),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=5,
                    serving_g=180,
                ),
            ]
        }
        out = suggest_inventory_removals(
            inv, targets=FULL_TARGETS, food_logs=[], max_suggestions=6
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertFalse(any("chicken" in n for n in names))
        self.assertFalse(any("broccoli" in n for n in names))
        for s in out["suggestions"]:
            self.assertNotIn("logged", (s.get("reason") or "").lower())

    def test_remove_suggestions_are_need_based(self):
        """AC4: supplements / low-utility OOS still propose remove."""
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                ),
                _ing(
                    "mens-vitamins",
                    "Men's Vitamins, Natural Berry Flavor",
                    category="carb",
                    calories=15,
                    protein_g=0,
                    carbs_g=4,
                    fat_g=0,
                ),
            ]
        }
        out = suggest_inventory_removals(inv, targets=FULL_TARGETS, food_logs=[])
        names = " ".join(s["name"].lower() for s in out["suggestions"])
        self.assertIn("vitamin", names)
        self.assertNotIn("chicken", names)
        for s in out["suggestions"]:
            self.assertEqual(s["action"], "remove")
            self.assertTrue(s.get("reason") or s.get("need"))
            self.assertTrue(s.get("proposal"))

    def test_catalog_blocked_is_honest_empty(self):
        """AC6: empty catalog AND empty novel universe → no fake staples."""
        inv = {"ingredients": [_ing("eggs", "Eggs", category="protein", protein_g=18, calories=210)]}
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=EMPTY_CONSUMED,
            catalog=[],
            novel_catalog=[],
        )
        self.assertEqual(out["suggestions"], [])
        self.assertEqual(out["count"], 0)
        kinds = {h["kind"] for h in out.get("honesty") or []}
        self.assertIn("catalog_blocked", kinds)
        self.assertIn("invent", (out.get("summary") or "").lower())

    def test_empty_staple_catalog_still_yields_novel_gap_closers(self):
        """#858: novel source is independent of STAPLE_CATALOG."""
        inv = {"ingredients": [_ing("eggs", "Eggs", category="protein", protein_g=18, calories=210, serving_g=150)]}
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=EMPTY_CONSUMED,
            catalog=[],
        )
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        self.assertTrue(novels, msg=out.get("summary"))
        for s in novels:
            self.assertTrue((s.get("need") or s.get("reason") or "").strip())

    def test_serving_only_add_without_portion_g(self):
        """#503 AC1/AC4: serving-based item saves with null grams."""
        banana = {
            "name": "Banana",
            "category": "carb",
            "serving_label": "1 medium",
            "calories": 105,
            "protein_g": 1.3,
            "carbs_g": 27,
            "fat_g": 0.4,
        }
        self.assertTrue(needs_serving_grams(banana))
        self.assertFalse(serving_grams_required(banana))
        inv = add_ingredient({"ingredients": []}, banana)
        row = inv["ingredients"][0]
        self.assertIsNone(row.get("serving_g"))
        self.assertEqual(row["serving_label"], "1 medium")
        qty = suggested_qty_for_item(row)
        self.assertEqual(qty["unit"], "servings")
        self.assertIsNone(qty["portion_g"])

    def test_grams_item_uses_partial_portions(self):
        """#503 AC2: serving_g present → planner may use portion_g; absent → servings."""
        with_g = _ing(
            "chicken",
            "Chicken breast",
            category="protein",
            calories=280,
            protein_g=52,
            fat_g=6,
            serving_g=170,
        )
        pick = _pick_continuous_portion(
            with_g,
            {"calories": 800, "protein_g": 80, "carbs_g": 0, "fat_g": 0},
            900,
            {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0},
        )
        self.assertIsNotNone(pick)
        self.assertIsNotNone(pick[1])
        no_g = {
            "name": "Banana",
            "category": "carb",
            "serving_label": "1 medium",
            "calories": 105,
            "protein_g": 1.3,
            "carbs_g": 27,
            "fat_g": 0.4,
        }
        pick2 = _pick_continuous_portion(
            no_g,
            {"calories": 800, "protein_g": 80, "carbs_g": 180, "fat_g": 0},
            900,
            {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0},
        )
        self.assertIsNotNone(pick2)
        self.assertIsNone(pick2[1])

    def test_generic_one_serving_does_not_require_grams(self):
        """#503 AC1: generic 1 serving is allowed (logged serving still blocked)."""
        generic = {
            "name": "Cottage cheese",
            "serving_label": "1 serving",
            "calories": 180,
            "protein_g": 28,
            "carbs_g": 8,
            "fat_g": 2.5,
        }
        self.assertFalse(serving_grams_required(generic))
        inv = add_ingredient({"ingredients": []}, generic)
        self.assertIsNone(inv["ingredients"][0].get("serving_g"))

    def test_suggested_qty_servings_or_grams(self):
        """#504 AC3 / #503: qty may be grams or servings."""
        gram_item = next(s for s in STAPLE_CATALOG if s.get("id") == "chicken-breast")
        gqty = suggested_qty_for_item(gram_item)
        self.assertEqual(gqty["unit"], "g")
        self.assertGreater(gqty["portion_g"], 0)
        banana = next(s for s in STAPLE_CATALOG if s.get("id") == "banana")
        sqty = suggested_qty_for_item(banana)
        self.assertEqual(sqty["unit"], "servings")
        self.assertIsNone(sqty["portion_g"])
        inv = {"ingredients": [_ing("eggs", "Eggs", category="protein", protein_g=18, calories=210)]}
        out = suggest_inventory_staples(
            inv, targets=FULL_TARGETS, food_logs=[], consumed=EMPTY_CONSUMED, max_suggestions=12
        )
        units = { (s.get("suggested_qty") or {}).get("unit") for s in out["suggestions"] if s.get("action") == "add" }
        self.assertTrue(units & {"g", "servings"})
        banana_s = [s for s in out["suggestions"] if "banana" in (s.get("name") or "").lower()]
        if banana_s:
            self.assertEqual(banana_s[0]["suggested_qty"]["unit"], "servings")

    def test_last_unique_gap_filler_blocked_without_paired_add(self):
        """#504 AC1: sole veg-fiber with empty macros cannot drop unless a covering add exists."""
        inv = {
            "ingredients": [
                _ing(
                    "chicken",
                    "Chicken breast",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    serving_g=170,
                ),
                _ing(
                    "spinach-empty",
                    "Spinach",
                    category="veg",
                    calories=0,
                    protein_g=0,
                    carbs_g=0,
                    fat_g=0,
                ),
            ]
        }
        blocked = suggest_inventory_removals(
            inv, targets=FULL_TARGETS, food_logs=[], paired_adds=[]
        )
        names = [s["name"].lower() for s in blocked["suggestions"]]
        self.assertFalse(any("spinach" in n for n in names))
        self.assertFalse(any("chicken" in n for n in names))
        covering = {
            "id": "broccoli",
            "name": "Broccoli",
            "category": "veg",
            "action": "add",
            "calories": 60,
            "protein_g": 5,
            "carbs_g": 12,
            "fiber_g": 5,
            "reason": "Fills soft fiber / veg gap.",
        }
        allowed = suggest_inventory_removals(
            inv, targets=FULL_TARGETS, food_logs=[], paired_adds=[covering]
        )
        spin = [s for s in allowed["suggestions"] if "spinach" in s["name"].lower()]
        self.assertTrue(spin)
        self.assertEqual((spin[0].get("paired_add") or {}).get("name"), "Broccoli")

    def test_fiber_veg_prefers_whole_food_over_shake(self):
        """#504 AC2: fiber/veg gap ranks produce above powder."""
        inv = {
            "ingredients": [
                _ing(
                    "eggs",
                    "Whole eggs",
                    category="protein",
                    calories=210,
                    protein_g=18,
                    carbs_g=2,
                    fat_g=15,
                    serving_g=150,
                ),
            ]
        }
        catalog = [
            {
                "id": "whey-protein",
                "name": "Whey protein",
                "category": "protein",
                "serving_g": 30,
                "calories": 120,
                "protein_g": 24,
                "carbs_g": 3,
                "fat_g": 1,
            },
            {
                "id": "broccoli",
                "name": "Broccoli",
                "category": "veg",
                "serving_g": 180,
                "calories": 60,
                "protein_g": 5,
                "carbs_g": 12,
                "fiber_g": 5,
            },
        ]
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[
                FoodLogEntry(
                    date="2026-09-03",
                    name="Whey protein",
                    calories=120,
                    protein_g=24,
                    carbs_g=3,
                    fat_g=1,
                )
            ]
            * 10,
            consumed=EMPTY_CONSUMED,
            catalog=catalog,
            max_suggestions=8,
        )
        by_name = {s["name"].lower(): s for s in out["suggestions"]}
        self.assertIn("broccoli", by_name)
        broc = by_name["broccoli"]
        whey = by_name.get("whey protein")
        self.assertGreater(float(broc["score"]), float((whey or {"score": -99})["score"]))
        self.assertIn("fiber", (broc.get("reason") or "").lower() + (broc.get("need") or "").lower())

    def test_ui_marks_grams_optional(self):
        """#503 AC3."""
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        attrs = html.split('id="ing-serving-g"', 1)[1].split(">", 1)[0]
        self.assertNotIn("required", attrs)
        self.assertIn("optional", html.split("Portion (g)", 1)[1][:80].lower())
        self.assertIn("preferred, not required", js)
        self.assertIn("data-action=\"suggest-dismiss\"", js)

    def test_accept_path_is_explicit(self):
        """#502 AC5: dismiss does not write; apply uses POST."""
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        dismiss = js.split('action === "suggest-dismiss"', 1)[1].split("if (action ===", 1)[0]
        self.assertNotIn("fetch(", dismiss)
        self.assertNotIn("/api/inventory/", dismiss)
        self.assertIn('fetch("/api/inventory/add"', js)
        self.assertIn("dropAppliedSuggestion", js)


def _egg_whole(**kwargs):
    row = _ing(
        "eggs-whole",
        "Whole eggs",
        category="protein",
        serving_g=150,
        serving_label="150g",
        calories=210,
        protein_g=18,
        carbs_g=2,
        fat_g=15,
        in_stock=True,
    )
    row.update(kwargs)
    return row


def _egg_whites(**kwargs):
    row = _ing(
        "egg-whites",
        "Egg whites",
        category="protein",
        serving_g=243,
        serving_label="243g",
        calories=125,
        protein_g=26,
        carbs_g=2,
        fat_g=0,
        in_stock=True,
    )
    row.update(kwargs)
    return row


class TestEggPairing(unittest.TestCase):
    """#532: whole eggs + egg whites are one grouped meal component."""

    def test_egg_role_ids_and_names(self):
        self.assertEqual(egg_role({"id": "eggs-whole"}), "eggs-whole")
        self.assertEqual(egg_role({"id": "egg-whites"}), "egg-whites")
        self.assertEqual(egg_role({"name": "Whole eggs"}), "eggs-whole")
        self.assertEqual(egg_role({"name": "Egg whites"}), "egg-whites")
        self.assertIsNone(egg_role({"id": "eggplant", "name": "Eggplant"}))
        self.assertIsNone(egg_role({"id": "chicken"}))

    def test_whites_intent_pairs_wholes_when_both_stocked(self):
        whites = _plan_item_from_ingredient(_egg_whites(), servings=1)
        items = [whites]
        rem = {"calories": 400, "protein_g": 40, "carbs_g": 20, "fat_g": 10}
        totals = {"calories": 125, "protein_g": 26, "carbs_g": 2, "fat_g": 0, "fiber_g": 0}
        honesty, note = ensure_egg_pair(
            items, [_egg_whole(), _egg_whites()], rem, totals
        )
        ids = {it["id"] for it in items}
        self.assertIn("egg-whites", ids)
        self.assertIn("eggs-whole", ids)
        self.assertEqual(note, "complete")
        self.assertFalse(honesty)
        self.assertTrue(all(it.get("group_id") == "eggs" for it in items if egg_role(it)))

    def test_wholes_intent_pairs_whites_when_both_stocked(self):
        wholes = _plan_item_from_ingredient(_egg_whole(), servings=1)
        items = [wholes]
        rem = {"calories": 400, "protein_g": 40, "carbs_g": 20, "fat_g": 10}
        totals = {"calories": 210, "protein_g": 18, "carbs_g": 2, "fat_g": 15, "fiber_g": 0}
        honesty, note = ensure_egg_pair(
            items, [_egg_whole(), _egg_whites()], rem, totals
        )
        ids = {it["id"] for it in items}
        self.assertEqual(ids, {"eggs-whole", "egg-whites"})
        self.assertEqual(note, "complete")
        self.assertFalse(honesty)

    def test_neither_does_not_force_eggs(self):
        chicken = _ing(
            "chicken",
            "Chicken",
            category="protein",
            serving_g=170,
            calories=280,
            protein_g=52,
            fat_g=6,
        )
        inv = {"ingredients": [chicken, _egg_whole(in_stock=False), _egg_whites(in_stock=False)]}
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        ids = {it.get("id") for it in plan["items"]}
        self.assertNotIn("eggs-whole", ids)
        self.assertNotIn("egg-whites", ids)
        self.assertIsNone(plan["notes"].get("egg_pair"))

    def test_whites_stocked_wholes_oos_notes_no_invent(self):
        inv = {
            "ingredients": [
                _egg_whites(),
                _egg_whole(in_stock=False),
                _ing(
                    "rice",
                    "Rice",
                    category="carb",
                    serving_g=195,
                    calories=215,
                    protein_g=5,
                    carbs_g=45,
                    fat_g=2,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        ids = {it.get("id") for it in plan["items"]}
        self.assertIn("egg-whites", ids)
        self.assertNotIn("eggs-whole", ids)
        self.assertEqual(plan["notes"]["egg_pair"], "whites_only")
        kinds = [h.get("kind") for h in plan["honesty"]]
        self.assertIn("egg_pair", kinds)
        text = " ".join(h.get("text") or "" for h in plan["honesty"] if h.get("kind") == "egg_pair")
        self.assertIn("not inventing", text.lower())

    def test_wholes_stocked_whites_oos_notes_no_invent(self):
        inv = {
            "ingredients": [
                _egg_whole(),
                _egg_whites(in_stock=False),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        ids = {it.get("id") for it in plan["items"]}
        self.assertIn("eggs-whole", ids)
        self.assertNotIn("egg-whites", ids)
        self.assertEqual(plan["notes"]["egg_pair"], "wholes_only")
        self.assertTrue(any(h.get("kind") == "egg_pair" for h in plan["honesty"]))

    def test_generate_pairs_on_same_meal_grouped(self):
        inv = {
            "ingredients": [
                _egg_whole(),
                _egg_whites(),
                _ing(
                    "rice",
                    "Rice",
                    category="carb",
                    serving_g=195,
                    calories=215,
                    protein_g=5,
                    carbs_g=45,
                    fat_g=2,
                ),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        ids = {it.get("id") for it in plan["items"]}
        self.assertIn("eggs-whole", ids)
        self.assertIn("egg-whites", ids)
        self.assertEqual(plan["notes"]["egg_pair"], "complete")
        egg_meals = [
            m
            for m in plan["meals"]
            if any(egg_role(it) for it in m.get("items") or [])
        ]
        self.assertEqual(len(egg_meals), 1)
        meal = egg_meals[0]
        egg_items = [it for it in meal["items"] if egg_role(it)]
        self.assertGreaterEqual(len(egg_items), 2)
        self.assertEqual(egg_items[0].get("group_id"), "eggs")
        self.assertEqual(egg_items[1].get("group_id"), "eggs")
        self.assertTrue(meal.get("egg_pair", {}).get("complete"))
        roles = [egg_role(it) for it in meal["items"]]
        egg_n = sum(1 for r in roles if r)
        self.assertGreaterEqual(egg_n, 2)
        self.assertTrue(all(roles[:egg_n]), msg=roles)
        self.assertIn("eggs-whole", roles[:egg_n])
        self.assertIn("egg-whites", roles[:egg_n])

    def test_colocate_moves_split_eggs_onto_one_meal(self):
        meals = [
            {
                "label": "Lunch",
                "items": [_plan_item_from_ingredient(_egg_whole(), servings=1)],
                "totals": {},
            },
            {
                "label": "Dinner",
                "items": [_plan_item_from_ingredient(_egg_whites(), servings=1)],
                "totals": {},
            },
        ]
        out = colocate_egg_pair(meals)
        egg_meals = [m for m in out if any(egg_role(it) for it in m["items"])]
        self.assertEqual(len(egg_meals), 1)
        ids = [it["id"] for it in egg_meals[0]["items"] if egg_role(it)]
        self.assertEqual(ids, ["eggs-whole", "egg-whites"])
        self.assertTrue(egg_meals[0]["egg_pair"]["complete"])


class TestMealPlanMicroTargets(unittest.TestCase):
    """#592: fiber/sugar/sodium honor coach targets."""

    def test_fiber_target_applied_then_recommended_then_25(self):
        self.assertEqual(
            resolve_micro_target({"fiber_g": 30}, {"fiber_g": 40}, "fiber_g", fallback=25),
            30,
        )
        self.assertEqual(
            resolve_micro_target({}, {"fiber_g": 40}, "fiber_g", fallback=25),
            40,
        )
        self.assertEqual(
            resolve_micro_target({}, {}, "fiber_g", fallback=25),
            25,
        )
        self.assertIsNone(resolve_micro_target({}, {}, "sugar_g"))
        self.assertIsNone(resolve_micro_target({}, {}, "sodium_mg"))

    def test_fiber_applied_30_not_25(self):
        inv = {
            "ingredients": [
                _ing("chicken", "Chicken", category="protein", calories=280, protein_g=52, fat_g=6),
                _ing(
                    "broccoli",
                    "Broccoli",
                    category="veg",
                    calories=55,
                    protein_g=4,
                    carbs_g=11,
                    fiber_g=8,
                ),
            ]
        }
        plan25 = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        plan30 = generate_meal_plan(
            inv, {**FULL_TARGETS, "fiber_g": 30}, EMPTY_CONSUMED
        )
        self.assertEqual(plan25["notes"]["fiber_soft_target_g"], 25)
        self.assertEqual(plan30["notes"]["fiber_soft_target_g"], 30)
        rec = generate_meal_plan(
            inv, FULL_TARGETS, EMPTY_CONSUMED, recommended_targets={"fiber_g": 30}
        )
        self.assertEqual(rec["notes"]["fiber_soft_target_g"], 30)

    def test_unknown_sugar_sodium_not_invented(self):
        candy = _ing("candy", "Candy", calories=250, protein_g=1, carbs_g=40, fat_g=10)
        self.assertIsNone(estimated_sugar_g(candy))
        self.assertIsNone(estimated_sodium_mg(candy))
        self.assertGreaterEqual(estimated_fiber_g(_ing("broccoli", "Broccoli", category="veg")), 2)

    def test_sugar_penalty_near_ceiling_and_absent_without_target(self):
        soda = _ing(
            "soda",
            "Soda",
            calories=140,
            protein_g=0,
            carbs_g=39,
            sugar_g=39,
            sodium_mg=20,
        )
        chicken = _ing(
            "chicken",
            "Chicken",
            category="protein",
            calories=140,
            protein_g=26,
            fat_g=3,
            sugar_g=0,
            sodium_mg=70,
        )
        rem = {"calories": 400, "protein_g": 40, "carbs_g": 40, "fat_g": 10}
        with_pen = _score_ingredient(soda, rem, sugar_room_g=10.0)
        no_pen = _score_ingredient(soda, rem)
        self.assertLess(with_pen, no_pen)
        chick_pen = _score_ingredient(chicken, rem, sugar_room_g=10.0)
        self.assertGreater(chick_pen, with_pen)

    def test_logged_sugar_nets_out_and_plan_still_completes(self):
        inv = {
            "ingredients": [
                _ing(
                    "soda",
                    "Soda",
                    calories=400,
                    protein_g=20,
                    carbs_g=90,
                    sugar_g=80,
                    sodium_mg=40,
                ),
                _ing(
                    "chicken",
                    "Chicken",
                    category="protein",
                    calories=280,
                    protein_g=52,
                    fat_g=6,
                    sugar_g=0,
                    sodium_mg=70,
                ),
            ]
        }
        logs = [{"name": "cookie", "nutrients": {"SUGAR": 40, "SODIUM": 900}}]
        plan = generate_meal_plan(
            inv,
            {**FULL_TARGETS, "sugar_g": 50, "sodium_mg": 2300},
            EMPTY_CONSUMED,
            food_logs_today=logs,
        )
        self.assertGreater(plan["stocked_count"], 0)
        self.assertFalse(plan["notes"]["empty_plan"])
        self.assertGreater(plan["notes"]["sugar_consumed_g"], 0)
        self.assertTrue(plan["notes"]["sugar_miss"] or plan["items"])
        self.assertIn("sugar_miss", plan["notes"])
        self.assertIn("sodium_miss", plan["notes"])

    def test_no_penalty_or_display_without_resolved_target(self):
        inv = {
            "ingredients": [
                _ing("chicken", "Chicken", category="protein", calories=280, protein_g=52, fat_g=6),
            ]
        }
        plan = generate_meal_plan(inv, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertIsNone(plan["notes"]["sugar_target_g"])
        self.assertIsNone(plan["notes"]["sodium_target_mg"])
        self.assertFalse(plan["notes"]["sugar_miss"])
        self.assertFalse(plan["notes"]["sodium_miss"])
        self.assertFalse(any(h.get("kind") in ("sugar", "sodium") for h in plan["honesty"]))

    def test_meal_card_shows_micros_only_when_target_resolves(self):
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function mealPlanMicroVsTarget", js)
        self.assertIn("notes.fiber_soft_target_g", js)
        self.assertIn("notes.sugar_target_g", js)
        self.assertIn("notes.sodium_target_mg", js)
        self.assertIn("mealPlanMicroVsTarget(plan)", js)

    def test_consumed_sugar_sodium_from_gh_keys(self):
        logs = [
            {"nutrients": {"SUGAR": 12.5, "SODIUM": 800}},
            {"nutrients": {"TOTAL_SUGARS": 2, "SODIUM": 0.2}},
        ]
        self.assertAlmostEqual(consumed_sugar_g(logs), 14.5, places=1)
        # 800 ≥20 → mg-scale → 800mg; 0.2g → 200mg
        self.assertGreater(consumed_sodium_mg(logs), 900)


# In-stock pantry that already satisfies #502 pantry-hole heuristics
# (2 whole proteins, produce, fiber_stocked ≥ 25, 2+ carbs, quality fat)
# but has no concentrated fiber booster (chia/beans/lentils).
_HIT_CONSUMED = {"calories": 2000, "protein_g": 200, "carbs_g": 170, "fat_g": 50}


def _covered_pantry_no_fiber_booster():
    return {
        "ingredients": [
            _ing(
                "chicken-breast",
                "Chicken breast",
                category="protein",
                calories=280,
                protein_g=52,
                fat_g=6,
                serving_g=170,
            ),
            _ing(
                "nonfat-greek-yogurt",
                "Greek yogurt (nonfat)",
                category="protein",
                calories=200,
                protein_g=30,
                carbs_g=12,
                serving_g=360,
            ),
            _ing(
                "broccoli",
                "Broccoli",
                category="veg",
                calories=60,
                protein_g=5,
                carbs_g=12,
                fiber_g=5,
                serving_g=180,
            ),
            _ing(
                "spinach",
                "Spinach",
                category="veg",
                calories=20,
                protein_g=2,
                carbs_g=3,
                fiber_g=2,
                serving_g=90,
            ),
            _ing(
                "oats",
                "Oats",
                category="carb",
                calories=150,
                protein_g=5,
                carbs_g=27,
                fat_g=3,
                fiber_g=4,
                serving_g=40,
            ),
            _ing(
                "brown-rice",
                "Brown rice",
                category="carb",
                calories=215,
                protein_g=5,
                carbs_g=45,
                fat_g=2,
                fiber_g=3.5,
                serving_g=195,
            ),
            _ing(
                "sweet-potato",
                "Sweet potato",
                category="carb",
                calories=110,
                protein_g=2,
                carbs_g=26,
                fiber_g=4,
                serving_g=130,
            ),
            _ing(
                "olive-oil",
                "Olive oil",
                category="fat",
                calories=120,
                fat_g=14,
                serving_g=14,
            ),
            _ing(
                "avocado",
                "Avocado",
                category="fat",
                calories=120,
                protein_g=1.5,
                carbs_g=6,
                fat_g=11,
                fiber_g=5,
                serving_g=68,
            ),
            _ing(
                "berries-mixed",
                "Mixed berries",
                category="carb",
                calories=70,
                protein_g=1,
                carbs_g=17,
                fiber_g=4,
                serving_g=140,
            ),
        ]
    }


class TestStaplesPurpose707(unittest.TestCase):
    """#707: purpose-driven adds on an in-stock pantry; restocks kept; no novelty."""

    def test_in_stock_pantry_still_suggests_fiber_booster(self):
        """AC: in-stock kitchen is not an empty section — missing useful role."""
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        self.assertTrue(out["suggestions"], msg=out.get("summary"))
        adds = [s for s in out["suggestions"] if s.get("action") == "add"]
        self.assertTrue(adds, msg=[s.get("name") for s in out["suggestions"]])
        boosters = [
            s
            for s in adds
            if any(tok in (s.get("name") or "").lower() for tok in ("chia", "flax", "lentil"))
        ]
        self.assertTrue(boosters, msg=[s.get("name") for s in adds])
        pick = boosters[0]
        blob = f"{pick.get('need') or ''} {pick.get('reason') or ''}".lower()
        self.assertTrue(blob.strip())
        self.assertNotIn("logged", blob)
        self.assertTrue(
            "fiber" in blob or "purpose" in blob or "density" in blob,
            msg=blob,
        )
        for s in adds:
            self.assertTrue((s.get("need") or s.get("reason") or "").strip())

    def test_restock_still_surfaces_when_item_is_out(self):
        inv = _covered_pantry_no_fiber_booster()
        for row in inv["ingredients"]:
            if row["id"] == "chicken-breast":
                row["in_stock"] = False
                row["stock"] = "out"
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        actions = {s["action"] for s in out["suggestions"]}
        self.assertIn("restock", actions)
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertTrue(any("chicken" in n for n in names))

    def test_diet_fiber_shortfall_reason_has_numbers(self):
        logs = [
            FoodLogEntry(
                date=f"2026-09-{d:02d}",
                name="Chicken bowl",
                calories=1800,
                protein_g=200,
                carbs_g=160,
                fat_g=50,
                nutrients={"DIETARY_FIBER": 10},
            )
            for d in range(1, 8)
        ]
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets={**FULL_TARGETS, "fiber_g": 30},
            food_logs=logs,
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        chia = [
            s
            for s in out["suggestions"]
            if "chia" in (s.get("name") or "").lower()
        ]
        self.assertTrue(chia, msg=[s.get("name") for s in out["suggestions"]])
        reason = (chia[0].get("reason") or chia[0].get("need") or "").lower()
        self.assertIn("fiber", reason)
        self.assertIn("10", reason)
        self.assertIn("30", reason)
        self.assertNotIn("logged", reason)
        self.assertNotRegex(reason, r"\d+\s*[×x]|times")

    def test_duplicate_protein_is_novelty_when_role_filled(self):
        """Turkey while chicken+yogurt are stocked and protein is hitting → skip."""
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertFalse(any("turkey" in n for n in names), msg=names)
        self.assertFalse(any("tuna" in n for n in names), msg=names)

    def test_morning_remaining_protein_is_not_a_shopping_hole(self):
        """#709: EMPTY_CONSUMED (rem_p ~210) must not add turkey/tuna/cottage/whites."""
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=EMPTY_CONSUMED,
            max_suggestions=10,
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        for tok in ("turkey", "tuna", "cottage", "egg white"):
            self.assertFalse(any(tok in n for n in names), msg=names)
        boosters = [
            s
            for s in out["suggestions"]
            if s.get("action") == "add"
            and any(
                tok in (s.get("name") or "").lower()
                for tok in ("chia", "flax", "lentil", "black bean")
            )
        ]
        self.assertTrue(boosters, msg=names)

    def test_log_frequency_still_not_a_positive_add(self):
        logs = [
            FoodLogEntry(
                date="2026-09-01",
                name="Candy bar",
                calories=250,
                protein_g=2,
                carbs_g=40,
                fat_g=10,
            )
        ] * 12
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets=FULL_TARGETS,
            food_logs=logs,
            consumed=EMPTY_CONSUMED,
            max_suggestions=10,
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertFalse(any("candy" in n for n in names))
        for tok in ("turkey", "tuna", "cottage", "egg white"):
            self.assertFalse(any(tok in n for n in names), msg=names)
        for s in out["suggestions"]:
            blob = f"{s.get('reason') or ''} {s.get('need') or ''}".lower()
            self.assertNotIn("logged", blob)

    def test_all_roles_stocked_and_diet_hitting_may_be_empty(self):
        """Honest empty when every purpose is already covered — not novelty filler."""
        inv = _covered_pantry_no_fiber_booster()
        inv["ingredients"].append(
            _ing(
                "chia-seeds",
                "Chia seeds",
                category="carb",
                calories=138,
                protein_g=5,
                carbs_g=12,
                fat_g=9,
                fiber_g=10,
                serving_g=28,
            )
        )
        catalog = [dict(r) for r in inv["ingredients"]]
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
            catalog=catalog,
        )
        self.assertEqual(out["suggestions"], [])
        self.assertEqual(out["count"], 0)
        kinds = {h["kind"] for h in out.get("honesty") or []}
        self.assertIn("empty_suggestions", kinds)


def _all_catalog_in_stock_pantry():
    """Every STAPLE_CATALOG row in stock — catalog adds exhausted."""
    rows = []
    for staple in STAPLE_CATALOG:
        row = dict(staple)
        row["in_stock"] = True
        row["stock"] = "in"
        if not row.get("serving_g"):
            row["serving_g"] = 100
        rows.append(row)
    return {"ingredients": rows}


def _fiber_short_logs(*, protein_g=200, fiber_g=10, days=7):
    return [
        FoodLogEntry(
            date=f"2026-09-{d:02d}",
            name="Chicken bowl",
            calories=1800,
            protein_g=protein_g,
            carbs_g=160,
            fat_g=50,
            nutrients={"DIETARY_FIBER": fiber_g},
        )
        for d in range(1, days + 1)
    ]


class TestStaplesNovel858(unittest.TestCase):
    """#858: never-logged, never-stocked staples when a real gap exists."""

    def test_catalog_and_novel_universes_are_disjoint(self):
        catalog_ids = {str(s.get("id") or "").lower() for s in STAPLE_CATALOG}
        novel_ids = {str(s.get("id") or "").lower() for s in NOVEL_STAPLE_CATALOG}
        self.assertTrue(NOVEL_STAPLE_CATALOG)
        self.assertFalse(catalog_ids & novel_ids)
        for a in STAPLE_CATALOG:
            for b in NOVEL_STAPLE_CATALOG:
                self.assertFalse(
                    a["name"].lower() == b["name"].lower(),
                    msg=(a["name"], b["name"]),
                )

    def test_full_pantry_fiber_gap_surfaces_novel_with_why(self):
        """AC1/AC2: in-stock catalog kitchen still gets never-logged gap-closers."""
        out = suggest_inventory_staples(
            _all_catalog_in_stock_pantry(),
            targets={**FULL_TARGETS, "fiber_g": 30},
            food_logs=_fiber_short_logs(),
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        self.assertTrue(out["suggestions"], msg=out.get("summary"))
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        self.assertTrue(novels, msg=[(s.get("name"), s.get("source")) for s in out["suggestions"]])
        catalog_names = {str(s.get("name") or "").lower() for s in STAPLE_CATALOG}
        pantry_names = {
            str(i.get("name") or "").lower()
            for i in _all_catalog_in_stock_pantry()["ingredients"]
        }
        for s in novels:
            name = (s.get("name") or "").lower()
            self.assertNotIn(name, catalog_names)
            self.assertNotIn(name, pantry_names)
            blob = f"{s.get('need') or ''} {s.get('reason') or ''}".lower()
            self.assertTrue(blob.strip())
            self.assertIn("fiber", blob)
            self.assertIn("10", blob)
            self.assertIn("30", blob)
            self.assertEqual(s.get("action"), "add")
            self.assertTrue(s.get("proposal"))
            self.assertTrue((s.get("suggested_qty") or {}).get("label"))

    def test_logged_novel_candidate_is_excluded(self):
        logs = _fiber_short_logs() + [
            FoodLogEntry(
                date="2026-09-08",
                name="Chickpeas",
                calories=270,
                protein_g=15,
                carbs_g=45,
                fat_g=4,
                nutrients={"DIETARY_FIBER": 12},
            )
        ]
        out = suggest_inventory_staples(
            _all_catalog_in_stock_pantry(),
            targets={**FULL_TARGETS, "fiber_g": 30},
            food_logs=logs,
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertFalse(any("chickpea" in n for n in names), msg=names)
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        self.assertTrue(novels, msg=names)

    def test_pantry_item_any_stock_is_not_novel(self):
        inv = _all_catalog_in_stock_pantry()
        inv["ingredients"].append(
            _ing(
                "chickpeas",
                "Chickpeas",
                category="carb",
                calories=270,
                protein_g=15,
                carbs_g=45,
                fat_g=4,
                fiber_g=12,
                serving_g=164,
                in_stock=False,
                stock="out",
            )
        )
        out = suggest_inventory_staples(
            inv,
            targets={**FULL_TARGETS, "fiber_g": 30},
            food_logs=_fiber_short_logs(),
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        names = [s["name"].lower() for s in novels]
        self.assertFalse(any("chickpea" in n for n in names), msg=names)
        # Novel source must not restock an already-listed pantry row.
        self.assertFalse(
            any(
                s.get("action") == "restock" and s.get("source") == "novel"
                for s in out["suggestions"]
            )
        )

    def test_no_gap_does_not_invent_novel_variety(self):
        """AC4: full pantry + diet hitting → empty, including novel source."""
        inv = _all_catalog_in_stock_pantry()
        out = suggest_inventory_staples(
            inv,
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        self.assertEqual(out["suggestions"], [])
        self.assertEqual(out["count"], 0)

    def test_protein_intake_gap_suggests_novel_even_when_role_filled(self):
        """Rotation is stocked but 7d protein still misses → try a new protein."""
        logs = [
            FoodLogEntry(
                date=f"2026-09-{d:02d}",
                name="Whey shake",
                calories=1600,
                protein_g=120,
                carbs_g=180,
                fat_g=45,
                nutrients={"DIETARY_FIBER": 28},
            )
            for d in range(1, 8)
        ]
        out = suggest_inventory_staples(
            _all_catalog_in_stock_pantry(),
            targets=FULL_TARGETS,
            food_logs=logs,
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        novels = [
            s
            for s in out["suggestions"]
            if s.get("source") == "novel" and s.get("action") == "add"
        ]
        self.assertTrue(novels, msg=[s.get("name") for s in out["suggestions"]])
        proteins = [
            s
            for s in novels
            if (s.get("category") or "") == "protein"
            or "diet_protein" in (s.get("purpose") or [])
        ]
        self.assertTrue(proteins, msg=[(s.get("name"), s.get("purpose")) for s in novels])
        blob = f"{proteins[0].get('need') or ''} {proteins[0].get('reason') or ''}".lower()
        self.assertIn("protein", blob)
        self.assertNotIn("logged", blob)

    def test_catalog_chia_regression_still_fires_when_role_open(self):
        """#707: chia still surfaces on a pantry missing a fiber booster."""
        out = suggest_inventory_staples(
            _covered_pantry_no_fiber_booster(),
            targets=FULL_TARGETS,
            food_logs=[],
            consumed=_HIT_CONSUMED,
            max_suggestions=10,
        )
        names = [s["name"].lower() for s in out["suggestions"]]
        self.assertTrue(
            any(tok in n for n in names for tok in ("chia", "flax", "lentil")),
            msg=names,
        )

    def test_ui_marks_novel_source(self):
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('s.source === "novel"', js)
        self.assertIn(">new</span>", js)


def _profile_ing(iid, name, **kwargs):
    row = {
        "id": iid,
        "name": name,
        "in_stock": True,
        "stock": "in",
        "serving_label": "100g",
        "serving_g": 100,
    }
    row.update(kwargs)
    return row


class TestStaplesPantryNovel1135(unittest.TestCase):
    """#1135: novel staples counter a measured pantry surplus or shortfall."""

    def _out(self, ingredients, **kwargs):
        kwargs.setdefault("targets", FULL_TARGETS)
        kwargs.setdefault("food_logs", [])
        kwargs.setdefault("consumed", _HIT_CONSUMED)
        kwargs.setdefault("max_suggestions", 8)
        return suggest_inventory_staples({"ingredients": ingredients}, **kwargs)

    def test_fat_heavy_pantry_names_a_lean_counter(self):
        rows = [
            _profile_ing("oil", "Olive oil", category="fat", calories=880, protein_g=0, carbs_g=0, fat_g=100, fiber_g=0),
            _profile_ing("pb", "Peanut butter", category="fat", calories=588, protein_g=25, carbs_g=20, fat_g=50, fiber_g=6),
            _profile_ing("cheese", "Cheddar", category="fat", calories=400, protein_g=25, carbs_g=1, fat_g=33, fiber_g=0),
            _profile_ing("thigh", "Chicken thigh", category="protein", calories=250, protein_g=22, carbs_g=0, fat_g=18, fiber_g=0),
            _profile_ing("bacon", "Bacon", category="protein", calories=450, protein_g=30, carbs_g=1, fat_g=35, fiber_g=0),
            _profile_ing("spin", "Spinach", category="veg", calories=40, protein_g=4, carbs_g=6, fat_g=0.5, fiber_g=4),
            _profile_ing("chia", "Chia seeds", category="carb", calories=138, protein_g=5, carbs_g=12, fat_g=9, fiber_g=10),
            _profile_ing("oats", "Oats", category="carb", calories=150, protein_g=5, carbs_g=27, fat_g=3, fiber_g=4),
        ]
        profile = pantry_macro_profile(rows, FULL_TARGETS, fiber_target_g=25)
        self.assertTrue(profile["measured"])
        self.assertTrue(profile["fat_high"])
        out = self._out(rows)
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        lean = [
            s
            for s in novels
            if "lean carb" in (s.get("need") or "").lower()
            and "fat calories" in (s.get("need") or "").lower()
        ]
        self.assertTrue(lean, msg=[(s.get("name"), s.get("need")) for s in novels])
        need = lean[0]["need"]
        self.assertRegex(need, r"~\d+% fat calories vs ~\d+% target")
        self.assertLess(len(need), 140)
        names = [s["name"].lower() for s in novels]
        self.assertFalse(any("walnut" in n or "sardine" in n for n in names), msg=names)
        for s in novels:
            blob = f"{s.get('need') or ''} {s.get('reason') or ''}".lower()
            self.assertNotIn("try something new", blob)
            self.assertNotIn("something new", blob)

    def test_fiber_poor_pantry_names_the_density_gap(self):
        rows = [
            _profile_ing("chicken", "Chicken breast", category="protein", calories=560, protein_g=104, carbs_g=0, fat_g=12, fiber_g=0),
            _profile_ing("yogurt", "Greek yogurt", category="protein", calories=200, protein_g=30, carbs_g=12, fat_g=0, fiber_g=0),
            _profile_ing("rice", "White rice", category="carb", calories=430, protein_g=8, carbs_g=90, fat_g=2, fiber_g=1),
            _profile_ing("potato", "Potato", category="carb", calories=160, protein_g=4, carbs_g=36, fat_g=0, fiber_g=2),
            _profile_ing("oil", "Olive oil", category="fat", calories=240, protein_g=0, carbs_g=0, fat_g=28, fiber_g=0),
            _profile_ing("spin", "Spinach", category="veg", calories=40, protein_g=4, carbs_g=6, fat_g=0.4, fiber_g=1),
        ]
        profile = pantry_macro_profile(rows, FULL_TARGETS, fiber_target_g=25)
        self.assertTrue(profile["fiber_poor"])
        self.assertFalse(profile["fat_high"])
        out = self._out(rows)
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        hits = [
            s
            for s in novels
            if "fiber" in (s.get("need") or "").lower() and "g/1000 kcal" in (s.get("need") or "")
        ]
        self.assertTrue(hits, msg=[(s.get("name"), s.get("need")) for s in novels])
        self.assertRegex(hits[0]["need"], r"~\d+g/1000 kcal vs ~\d+g/1000 kcal target")
        self.assertNotIn("try something new", hits[0]["need"].lower())

    def test_no_measured_imbalance_adds_no_novel_card(self):
        rows = [
            _profile_ing("chicken", "Chicken breast", category="protein", calories=560, protein_g=104, carbs_g=0, fat_g=12, fiber_g=0),
            _profile_ing("yogurt", "Greek yogurt", category="protein", calories=200, protein_g=30, carbs_g=12, fat_g=0, fiber_g=0),
            _profile_ing("rice", "White rice", category="carb", calories=215, protein_g=5, carbs_g=45, fat_g=2, fiber_g=1),
            _profile_ing("oats", "Oats", category="carb", calories=300, protein_g=10, carbs_g=54, fat_g=6, fiber_g=8),
            _profile_ing("oil", "Olive oil", category="fat", calories=240, protein_g=0, carbs_g=0, fat_g=28, fiber_g=0),
            _profile_ing("spin", "Spinach", category="veg", calories=40, protein_g=4, carbs_g=6, fat_g=0.4, fiber_g=3),
            _profile_ing("chia", "Chia seeds", category="carb", calories=138, protein_g=5, carbs_g=12, fat_g=9, fiber_g=10),
            _profile_ing("berry", "Mixed berries", category="carb", calories=70, protein_g=1, carbs_g=17, fat_g=0.5, fiber_g=4),
        ]
        profile = pantry_macro_profile(rows, FULL_TARGETS, fiber_target_g=25)
        self.assertTrue(profile["measured"])
        self.assertFalse(profile["fat_high"] or profile["fat_low"])
        self.assertFalse(profile["protein_low"] or profile["protein_high"])
        self.assertFalse(profile["carb_low"] or profile["carb_high"])
        self.assertFalse(profile["fiber_poor"])
        self.assertFalse(profile["slow_carb_missing"])
        out = self._out(rows)
        self.assertEqual(out["suggestions"], [])

    def test_novel_floor_survives_a_full_restock_list(self):
        stocked = [
            _profile_ing("oil", "Olive oil", category="fat", calories=880, protein_g=0, carbs_g=0, fat_g=100, fiber_g=0),
            _profile_ing("pb", "Peanut butter", category="fat", calories=588, protein_g=25, carbs_g=20, fat_g=50, fiber_g=6),
            _profile_ing("cheese", "Cheddar", category="fat", calories=400, protein_g=25, carbs_g=1, fat_g=33, fiber_g=0),
            _profile_ing("thigh", "Chicken thigh", category="protein", calories=250, protein_g=22, carbs_g=0, fat_g=18, fiber_g=0),
            _profile_ing("bacon", "Bacon", category="protein", calories=450, protein_g=30, carbs_g=1, fat_g=35, fiber_g=0),
            _profile_ing("spin", "Spinach", category="veg", calories=40, protein_g=4, carbs_g=6, fat_g=0.5, fiber_g=4),
            _profile_ing("chia", "Chia seeds", category="carb", calories=138, protein_g=5, carbs_g=12, fat_g=9, fiber_g=10),
            _profile_ing("oats", "Oats", category="carb", calories=150, protein_g=5, carbs_g=27, fat_g=3, fiber_g=4),
        ]
        outs = []
        for name in (
            "Frozen mango",
            "Canned corn",
            "Bagel",
            "Tortilla",
            "Pretzels",
            "Granola bar",
            "Apple juice",
            "White bread",
        ):
            outs.append(
                _profile_ing(
                    name.lower().replace(" ", "-"),
                    name,
                    category="carb",
                    calories=120,
                    protein_g=3,
                    carbs_g=24,
                    fat_g=1,
                    fiber_g=1,
                    in_stock=False,
                    stock="out",
                )
            )
        out = self._out(stocked + outs, max_suggestions=8)
        self.assertEqual(len(out["suggestions"]), 8)
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        restocks = [s for s in out["suggestions"] if s.get("action") == "restock"]
        self.assertGreaterEqual(len(novels), 2, msg=[s.get("name") for s in out["suggestions"]])
        self.assertGreaterEqual(len(restocks), 1)
        self.assertLess(len(restocks), 8)

    def test_missing_macros_stay_out_of_the_aggregate(self):
        complete = [
            _profile_ing("oil", "Olive oil", category="fat", calories=880, protein_g=0, carbs_g=0, fat_g=100, fiber_g=0),
            _profile_ing("cheese", "Cheddar", category="fat", calories=400, protein_g=25, carbs_g=1, fat_g=33, fiber_g=0),
            _profile_ing("bacon", "Bacon", category="protein", calories=450, protein_g=30, carbs_g=1, fat_g=35, fiber_g=0),
            _profile_ing("pb", "Peanut butter", category="fat", calories=588, protein_g=25, carbs_g=20, fat_g=50, fiber_g=2),
        ]
        incomplete = [
            {"id": "chicken", "name": "Chicken breast", "calories": 800, "protein_g": 160, "in_stock": True, "category": "protein"},
            {"id": "yogurt", "name": "Yogurt", "calories": 400, "protein_g": 60, "carbs_g": 20, "in_stock": True, "category": "protein"},
        ]
        profile = pantry_macro_profile(complete + incomplete, FULL_TARGETS, fiber_target_g=25)
        self.assertTrue(profile["measured"])
        self.assertEqual(profile["n"], 4)
        self.assertEqual(profile["n_stocked"], 6)
        self.assertTrue(profile["fat_high"])
        sparse = complete[:2] + [
            {"id": f"x{i}", "name": f"Mystery {i}", "calories": 100, "in_stock": True}
            for i in range(8)
        ]
        thin = pantry_macro_profile(sparse, FULL_TARGETS, fiber_target_g=25)
        self.assertFalse(thin["measured"])
        self.assertFalse(thin["fat_high"])

    def test_missing_slow_carb_is_a_measured_gap(self):
        rows = [
            _profile_ing("chicken", "Chicken breast", category="protein", calories=560, protein_g=104, carbs_g=0, fat_g=12, fiber_g=0),
            _profile_ing("yogurt", "Greek yogurt", category="protein", calories=200, protein_g=30, carbs_g=12, fat_g=0, fiber_g=0),
            _profile_ing("rice", "White rice", category="carb", calories=215, protein_g=5, carbs_g=45, fat_g=2, fiber_g=0),
            _profile_ing("potato", "Potato", category="carb", calories=220, protein_g=4, carbs_g=50, fat_g=0, fiber_g=0),
            _profile_ing("oil", "Olive oil", category="fat", calories=240, protein_g=0, carbs_g=0, fat_g=28, fiber_g=0),
            _profile_ing("spin", "Spinach", category="veg", calories=60, protein_g=5, carbs_g=8, fat_g=0.5, fiber_g=4),
            _profile_ing("psyllium", "Psyllium husk", category="other", calories=80, protein_g=2, carbs_g=16, fat_g=0, fiber_g=16),
        ]
        profile = pantry_macro_profile(rows, FULL_TARGETS, fiber_target_g=25)
        self.assertTrue(profile["slow_carb_missing"])
        self.assertFalse(profile["fiber_poor"])
        self.assertFalse(profile["fat_high"])
        out = self._out(rows)
        novels = [s for s in out["suggestions"] if s.get("source") == "novel"]
        hits = [s for s in novels if "slow-carb" in (s.get("need") or "").lower()]
        self.assertTrue(hits, msg=[(s.get("name"), s.get("need")) for s in novels])
        self.assertIn("0 slow-carb", hits[0]["need"])
        self.assertRegex(hits[0]["need"], r"\d+ profiled items")


class TestMealDayBoundary809(unittest.TestCase):
    """Post-midnight / post-empty_at meal planner seam (#809)."""

    def _bat(self, wake: datetime, empty: datetime) -> dict:
        return {
            "last_wake_at": wake.isoformat(),
            "empty_at": empty.isoformat(),
            "awake_budget_hours": max(1.0, (empty - wake).total_seconds() / 3600.0),
        }

    def _meal_kcal(self, plan: dict) -> list:
        return [float((m.get("totals") or {}).get("calories") or 0) for m in plan.get("meals") or []]

    def test_0006_open_window_does_not_emit_mega_meal(self):
        """Deployed path A: 00:06, empty_at 00:30, civil remaining = full day.

        Pre-fix: cap=1 packed ~2300 kcal into one meal. Kitchen closes.
        """
        now = datetime(2026, 9, 18, 0, 6, tzinfo=ET)
        wake = datetime(2026, 9, 17, 9, 0, tzinfo=ET)
        empty = datetime(2026, 9, 18, 0, 30, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=self._bat(wake, empty),
        )
        self.assertEqual(plan["meals"], [])
        self.assertEqual(plan["items"], [])
        self.assertLess(
            float(plan["planned_totals"]["calories"]),
            0.5 * FULL_TARGETS["calories"],
        )
        self.assertEqual(plan["notes"]["empty_plan_reason"], "kitchen_closed")
        self.assertEqual(plan["message"], MSG_KITCHEN_CLOSED)
        self.assertTrue(plan["nutrition_day"]["kitchen_closed"])
        self.assertEqual(plan["nutrition_day"]["clock"], "kitchen_closed")
        kinds = {h["kind"] for h in plan.get("honesty") or []}
        self.assertIn("empty_plan", kinds)

    def test_0006_after_empty_does_not_open_civil_day_plan(self):
        """Deployed path B: 00:06, empty_at 22:00 yesterday.

        Pre-fix: civil_day_after_empty opened 4 slots of a full new day.
        """
        now = datetime(2026, 9, 18, 0, 6, tzinfo=ET)
        wake = datetime(2026, 9, 17, 9, 0, tzinfo=ET)
        empty = datetime(2026, 9, 17, 22, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=self._bat(wake, empty),
        )
        self.assertEqual(plan["meals"], [])
        self.assertEqual(plan["items"], [])
        self.assertEqual(plan["notes"]["empty_plan_reason"], "kitchen_closed")
        self.assertEqual(plan["message"], MSG_KITCHEN_CLOSED)

    def test_0006_empty_logs_regression_no_mega_meal(self):
        """AC: simulated 00:06 regen with empty logs produces no mega-meal."""
        now = datetime(2026, 9, 18, 0, 6, tzinfo=ET)
        for empty_hm in ((0, 30), (22, 0), (23, 50)):
            empty = datetime(2026, 9, 17 if empty_hm[0] >= 22 else 18, empty_hm[0], empty_hm[1], tzinfo=ET)
            if empty_hm == (23, 50):
                empty = datetime(2026, 9, 17, 23, 50, tzinfo=ET)
            plan = generate_meal_plan(
                STOCKED_CUTTING,
                FULL_TARGETS,
                EMPTY_CONSUMED,
                now=now,
                tz_name="America/New_York",
                sleep_battery=self._bat(
                    datetime(2026, 9, 17, 9, 0, tzinfo=ET), empty
                ),
            )
            self.assertEqual(
                plan["meals"],
                [],
                f"empty_at={empty.isoformat()} still emitted meals",
            )
            for kcal in self._meal_kcal(plan):
                self.assertLess(kcal, FULL_TARGETS["calories"] * 0.5)

    def test_per_meal_cap_when_capacity_one(self):
        """cap=1 with a still-open evening window cannot pack a full day."""
        now = datetime(2026, 8, 22, 20, 0, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        cap = _remaining_meal_capacity(now, start, end)
        self.assertGreaterEqual(cap, 1)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            window_start=start,
            window_end=end,
        )
        meal_cap = _max_kcal_one_meal(FULL_TARGETS, EMPTY_CONSUMED)
        self.assertAlmostEqual(meal_cap, FULL_TARGETS["calories"] * MAX_MEAL_TARGET_FRAC)
        for kcal in self._meal_kcal(plan):
            self.assertLessEqual(kcal, meal_cap + 80)
        if plan["meals"]:
            self.assertLess(
                max(self._meal_kcal(plan)),
                FULL_TARGETS["calories"] * 0.5,
            )

    def test_stale_empty_at_does_not_close_kitchen_at_10am(self):
        """Yesterday's empty_at must not suppress the whole next morning."""
        now = datetime(2026, 9, 18, 10, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=self._bat(
                datetime(2026, 9, 17, 9, 0, tzinfo=ET),
                datetime(2026, 9, 18, 0, 30, tzinfo=ET),
            ),
        )
        self.assertGreaterEqual(len(plan["meals"]), 2)
        self.assertFalse(plan["nutrition_day"]["kitchen_closed"])

    def test_remaining_uses_calendar_day_after_midnight(self):
        """t368u: after midnight, remaining is the new calendar day's intake.

        Last evening's 1,800 kcal dinner is on yesterday's date, so it does not
        eat into today's leftovers. Slot timing may stay on the wake window.
        """
        now = datetime(2026, 9, 18, 0, 6, tzinfo=ET)
        wake = datetime(2026, 9, 17, 9, 0, tzinfo=ET)
        empty = datetime(2026, 9, 18, 3, 0, tzinfo=ET)
        logs = [
            FoodLogEntry(
                date="2026-09-17",
                name="Dinner",
                calories=1800,
                protein_g=160,
                carbs_g=150,
                fat_g=40,
                time="19:00",
            )
        ]
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=self._bat(wake, empty),
            food_logs=logs,
        )
        self.assertFalse(plan["nutrition_day"]["kitchen_closed"])
        # No logs on Sep 18 yet → caller's empty consumed, i.e. calendar day 0.
        self.assertEqual(plan["nutrition_day"]["consumed_clock"], "caller")
        self.assertAlmostEqual(
            float(plan["remaining_before_plan"]["calories"]),
            float(FULL_TARGETS["calories"]),
            places=0,
        )
        for kcal in self._meal_kcal(plan):
            self.assertLess(kcal, FULL_TARGETS["calories"] * 0.5)

    def test_remaining_capacity_zero_after_window_end(self):
        now = datetime(2026, 8, 22, 22, 30, tzinfo=ET)
        start = now.replace(hour=8, minute=0)
        end = now.replace(hour=22, minute=0)
        self.assertEqual(_remaining_meal_capacity(now, start, end), 0)
        self.assertTrue(
            _kitchen_is_closed(
                datetime(2026, 9, 18, 0, 6, tzinfo=ET),
                datetime(2026, 9, 17, 9, 0, tzinfo=ET),
                datetime(2026, 9, 17, 22, 0, tzinfo=ET),
                {"calories": 2100, "protein_g": 210},
                FULL_TARGETS,
                sleep_battery=self._bat(
                    datetime(2026, 9, 17, 9, 0, tzinfo=ET),
                    datetime(2026, 9, 17, 22, 0, tzinfo=ET),
                ),
            )
        )

    def test_nutrition_day_clocks_documented(self):
        import rt_dashboard.nutrition_planner as np
        import rt_dashboard.calorie_bars as cb
        import rt_dashboard.meal_plan_store as store

        doc = np.__doc__ or ""
        self.assertIn("wake-to-sleep", doc.lower())
        self.assertIn("calendar day", doc.lower())
        self.assertIn("resolve_nutrition_day", doc)
        self.assertIn("kitchen closed", doc.lower())
        bars_doc = cb.build_calorie_bars_payload.__doc__ or ""
        self.assertIn("calendar day", bars_doc.lower())
        self.assertIn("7:00 am–11:00 pm", bars_doc.lower())
        self.assertIn("nutrition day", (store.__doc__ or "").lower())
        plan_doc = generate_meal_plan.__doc__ or ""
        self.assertIn("kitchen is closed", plan_doc.lower())


class TestPlannerClockPin830(unittest.TestCase):
    """#830: quality-plan tests must not follow wall-clock kitchen hours."""

    def test_unpinned_generate_is_kitchen_open(self):
        plan = generate_meal_plan(STOCKED_CUTTING, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertFalse(plan.get("nutrition_day", {}).get("kitchen_closed"))
        self.assertTrue(plan["items"])
        self.assertTrue(plan["meals"])
        eat = (plan["meals"][0].get("eat_at") or "")[:10]
        self.assertEqual(eat, "2026-08-22")

    def test_explicit_overnight_now_still_closes_with_battery(self):
        now = datetime(2026, 9, 18, 0, 6, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery={
                "last_wake_at": datetime(2026, 9, 17, 9, 0, tzinfo=ET).isoformat(),
                "empty_at": datetime(2026, 9, 17, 22, 0, tzinfo=ET).isoformat(),
                "awake_budget_hours": 13.0,
            },
        )
        self.assertEqual(plan["meals"], [])
        self.assertEqual(plan["notes"]["empty_plan_reason"], "kitchen_closed")
        self.assertEqual(plan["message"], MSG_KITCHEN_CLOSED)


def _atom(name, kcal, protein, carbs, fat, iid=None):
    return {
        "id": iid or name,
        "name": name,
        "calories": kcal,
        "protein_g": protein,
        "carbs_g": carbs,
        "fat_g": fat,
        "servings": 1,
    }


class TestMealSpread1012(unittest.TestCase):
    """#1012: planned buckets share protein, then calories, then carbs and fat."""

    def _sums(self, chunks, key):
        return [sum(float(unit.get(key) or 0) for unit in part) for part in chunks]

    def _assert_even(self, chunks, keys):
        self.assertGreaterEqual(len(chunks), 2)
        for key in keys:
            totals = self._sums(chunks, key)
            share = sum(totals) / len(totals)
            if share <= 0:
                continue
            low = share * (1 - MEAL_EVEN_SHARE_TOLERANCE)
            high = share * (1 + MEAL_EVEN_SHARE_TOLERANCE)
            for value in totals:
                self.assertGreaterEqual(value, low - 0.05, msg=f"{key} {totals} share {share}")
                self.assertLessEqual(value, high + 0.05, msg=f"{key} {totals} share {share}")

    def test_lopsided_order_spreads_protein_and_calories(self):
        # Round-robin on this order piles 600+600 on slot 0 and leaves slot 1 at 50+50.
        units = [
            _atom("steak", 600, 55, 0, 18, "steak-a"),
            _atom("rice", 50, 1, 11, 0, "rice-a"),
            _atom("steak", 600, 55, 0, 18, "steak-b"),
            _atom("rice", 50, 1, 11, 0, "rice-b"),
            _atom("steak", 600, 55, 0, 18, "steak-c"),
            _atom("rice", 50, 1, 11, 0, "rice-c"),
        ]
        chunks = _chunk_units(units, 3, meal_cap=840)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(sum(len(part) for part in chunks), len(units))
        self.assertTrue(all(len(part) >= 2 for part in chunks))
        self._assert_even(chunks, ("protein_g", "calories", "carbs_g", "fat_g"))
        for part in chunks:
            kcal = sum(float(unit["calories"]) for unit in part)
            self.assertLessEqual(kcal, 840 + 40)

    def test_cap_drops_atoms_that_fit_nowhere(self):
        units = [
            _atom("huge", 900, 80, 0, 30, "huge"),
            _atom("a", 200, 20, 10, 4, "a"),
            _atom("b", 200, 20, 10, 4, "b"),
            _atom("c", 200, 10, 30, 2, "c"),
            _atom("d", 200, 10, 30, 2, "d"),
        ]
        chunks = _chunk_units(units, 3, meal_cap=840)
        placed = [unit["id"] for part in chunks for unit in part]
        self.assertNotIn("huge", placed)
        self.assertEqual(sorted(placed), ["a", "b", "c", "d"])
        for part in chunks:
            self.assertLessEqual(sum(float(unit["calories"]) for unit in part), 840 + 40)
        # Four atoms, three slots: a one-item meal is the leftover atom, not a dropped pile.
        self.assertTrue(all(part for part in chunks))

    def test_coarse_chicken_is_cut_so_every_meal_gets_some(self):
        units = []
        for grams in (225, 225, 220):
            units.append(
                {
                    "id": "chicken",
                    "name": "Chicken",
                    "portion_g": float(grams),
                    "serving_g": 170.0,
                    "serving_label": "170g cooked",
                    "calories": round(280 * grams / 170, 1),
                    "protein_g": round(52 * grams / 170, 1),
                    "carbs_g": 0.0,
                    "fat_g": round(6 * grams / 170, 1),
                    "servings": round(grams / 170, 2),
                }
            )
        for grams in (235, 235, 230, 230):
            units.append(
                {
                    "id": "rice",
                    "name": "Rice",
                    "portion_g": float(grams),
                    "serving_g": 195.0,
                    "serving_label": "195g cooked",
                    "calories": round(215 * grams / 195, 1),
                    "protein_g": round(5 * grams / 195, 1),
                    "carbs_g": round(45 * grams / 195, 1),
                    "fat_g": round(2 * grams / 195, 1),
                    "servings": round(grams / 195, 2),
                }
            )
        chunks = _chunk_units(units, 4, meal_cap=840)
        self.assertEqual(len(chunks), 4)
        self._assert_even(chunks, ("protein_g", "calories", "carbs_g", "fat_g"))
        for part in chunks:
            chicken = [unit for unit in part if unit["id"] == "chicken"]
            self.assertTrue(chicken)
            for piece in chicken:
                self.assertGreaterEqual(piece["portion_g"], 85)
            self.assertLessEqual(sum(float(unit["calories"]) for unit in part), 880)

    def test_second_atom_fills_a_short_slot_before_piling_on(self):
        units = [
            _atom("p1", 400, 40, 0, 8, "p1"),
            _atom("p2", 400, 40, 0, 8, "p2"),
            _atom("p3", 400, 40, 0, 8, "p3"),
            _atom("c1", 200, 4, 40, 2, "c1"),
            _atom("c2", 200, 4, 40, 2, "c2"),
            _atom("c3", 200, 4, 40, 2, "c3"),
        ]
        chunks = _chunk_units(units, 3, meal_cap=840)
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(len(part) == 2 for part in chunks))
        self._assert_even(chunks, ("protein_g", "calories", "carbs_g", "fat_g"))

    def test_planned_day_meals_stay_near_an_even_share(self):
        now = datetime(2026, 8, 22, 10, 0, tzinfo=ET)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
        )
        meals = plan["meals"]
        self.assertGreaterEqual(len(meals), 2)
        hours = {
            (
                datetime.fromisoformat(meal["eat_at"]).hour,
                datetime.fromisoformat(meal["eat_at"]).minute,
            )
            for meal in meals
        }
        self.assertTrue(hours <= {(12, 0), (15, 30), (19, 0), (21, 0)})
        meal_cap = FULL_TARGETS["calories"] * MAX_MEAL_TARGET_FRAC
        totals = []
        for meal in meals:
            kcal = float(meal["totals"]["calories"])
            self.assertLessEqual(kcal, meal_cap + 80)
            self.assertGreaterEqual(len(meal["items"]), 1)
            totals.append(meal["totals"])
        for key in ("protein_g", "calories", "carbs_g", "fat_g"):
            values = [float(row[key]) for row in totals]
            share = sum(values) / len(values)
            if share <= 0:
                continue
            low = share * (1 - MEAL_EVEN_SHARE_TOLERANCE)
            high = share * (1 + MEAL_EVEN_SHARE_TOLERANCE)
            for value in values:
                self.assertGreaterEqual(
                    value,
                    low - 1.0,
                    msg=f"{key} {values} outside even share {share}",
                )
                self.assertLessEqual(
                    value,
                    high + 1.0,
                    msg=f"{key} {values} outside even share {share}",
                )

    def test_logged_meal_is_not_rebalanced_into_a_bucket(self):
        now = datetime(2026, 8, 22, 15, 0, tzinfo=ET)
        logs = [
            {
                "name": "Oatmeal",
                "calories": 600,
                "protein_g": 20,
                "carbs_g": 80,
                "fat_g": 12,
                "time": "08:00",
            }
        ]
        consumed = {"calories": 600, "protein_g": 20, "carbs_g": 80, "fat_g": 12}
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            consumed,
            food_logs_today=logs,
            now=now,
            tz_name="America/New_York",
        )
        self.assertEqual(plan["food_logs_today"][0]["name"], "Oatmeal")
        self.assertGreaterEqual(len(plan["meals"]), 1)
        for meal in plan["meals"]:
            eat = datetime.fromisoformat(meal["eat_at"])
            self.assertGreaterEqual(eat, now - timedelta(minutes=20))
            self.assertNotIn("Oatmeal", {item["name"] for item in meal["items"]})
            self.assertNotIn((12, 0), {(eat.hour, eat.minute)})


class TestMealVariety1068(unittest.TestCase):
    """#1068: variety constrains the even split. Thin pantry says so."""

    def _beans_and_spinach(self):
        return {
            "ingredients": [
                {
                    "id": "beans",
                    "name": "Black beans",
                    "serving_g": 130,
                    "serving_label": "130g",
                    "calories": 140,
                    "protein_g": 9,
                    "carbs_g": 25,
                    "fat_g": 0.5,
                    "fiber_g": 8,
                    "in_stock": True,
                },
                {
                    "id": "spinach",
                    "name": "Spinach",
                    "category": "veg",
                    "serving_g": 90,
                    "serving_label": "90g",
                    "calories": 20,
                    "protein_g": 2,
                    "carbs_g": 3,
                    "fat_g": 0.3,
                    "fiber_g": 2,
                    "in_stock": True,
                },
            ]
        }

    def test_beans_are_not_the_whole_day(self):
        plan = generate_meal_plan(
            self._beans_and_spinach(),
            FULL_TARGETS,
            EMPTY_CONSUMED,
        )
        meals = plan["meals"]
        self.assertGreaterEqual(len(meals), 1)
        self.assertLessEqual(len(meals), MAX_PRIMARY_MEALS)
        primaries = []
        for meal in meals:
            self.assertGreaterEqual(len(meal["items"]), 2)
            roles = set()
            for item in meal["items"]:
                roles |= plate_roles_for_item(item)
                portion = item.get("portion_g")
                if portion is not None:
                    self.assertLessEqual(float(portion), MAX_MEAL_ITEM_G + 0.5)
            self.assertGreaterEqual(len(roles), 2, msg=meal["items"])
            key = meal_primary_key(meal)
            if key:
                primaries.append(key)
        self.assertLessEqual(primaries.count("beans"), MAX_PRIMARY_MEALS)
        text = " ".join(h.get("text") or "" for h in plan["honesty"])
        self.assertIn("Not enough variety in inventory to build real meals", text)
        self.assertIn("add a second protein so meals stop repeating", text.lower())
        self.assertIn("not inventing", text.lower())
        self.assertTrue(plan["notes"]["variety_yielded"])
        # #1012 still holds on the meals that remain.
        for key in ("protein_g", "calories"):
            values = [float(meal["totals"][key]) for meal in meals]
            share = sum(values) / len(values)
            low = share * (1 - MEAL_EVEN_SHARE_TOLERANCE)
            high = share * (1 + MEAL_EVEN_SHARE_TOLERANCE)
            for value in values:
                self.assertGreaterEqual(value, low - 1.0, msg=f"{key} {values}")
                self.assertLessEqual(value, high + 1.0, msg=f"{key} {values}")

    def test_composed_plate_is_not_rewritten(self):
        plan = generate_meal_plan(STOCKED_CUTTING, FULL_TARGETS, EMPTY_CONSUMED)
        self.assertFalse(plan["notes"]["variety_yielded"])
        self.assertGreaterEqual(len(plan["meals"]), 2)
        text = " ".join(h.get("text") or "" for h in plan["honesty"])
        self.assertNotIn("Not enough variety", text)
        for meal in plan["meals"]:
            self.assertGreaterEqual(len(meal["items"]), 2)
            self.assertIsNone(meal_primary_key(meal))
            for item in meal["items"]:
                self.assertLessEqual(float(item["portion_g"]), MAX_MEAL_ITEM_G + 0.5)

    def test_only_chicken_stays_honest(self):
        plan = generate_meal_plan(
            {
                "ingredients": [
                    {
                        "id": "chicken",
                        "name": "Chicken breast",
                        "category": "protein",
                        "serving_g": 170,
                        "calories": 280,
                        "protein_g": 52,
                        "fat_g": 6,
                        "in_stock": True,
                    }
                ]
            },
            FULL_TARGETS,
            EMPTY_CONSUMED,
        )
        self.assertTrue(plan["items"])
        self.assertTrue(plan["notes"]["variety_yielded"])
        text = " ".join(
            h.get("text") or ""
            for h in plan["honesty"]
            if h.get("kind") == "diversity"
        )
        self.assertIn("not enough variety", text.lower())
        self.assertIn("add a vegetable", text.lower())
        self.assertIn("not inventing", text.lower())
        self.assertLessEqual(len(plan["meals"]), MAX_PRIMARY_MEALS)
        for meal in plan["meals"]:
            for item in meal["items"]:
                if item.get("portion_g") is not None:
                    self.assertLessEqual(float(item["portion_g"]), MAX_MEAL_ITEM_G + 0.5)


class TestBeanPlateCap(unittest.TestCase):
    """Black beans must not win every plate.

    An uncapped 1,200 g pick plus the 15 g fiber hint used to select beans
    ahead of tuna, egg whites, and whey. ``apply_plate_variety`` then spread
    that one staple across the day.
    """

    def _pantry(self):
        by_id = {row["id"]: dict(row, in_stock=True) for row in STAPLE_CATALOG}
        rows = [
            by_id["egg-whites"],
            by_id["chicken-breast"],
            by_id["whey-protein"],
            by_id["canned-tuna"],
            by_id["brown-rice"],
            by_id["oats"],
            by_id["black-beans"],
            by_id["chia-seeds"],
            by_id["ground-flaxseed"],
            _egg_whole(),
            _ing(
                "almonds",
                "Almonds",
                category="fat",
                serving_g=28,
                serving_label="28g",
                calories=164,
                protein_g=6,
                carbs_g=6,
                fat_g=14,
            ),
        ]
        self.assertTrue(all(not is_veg_or_fruit(row) for row in rows))
        return {"ingredients": rows}

    def test_fiber_hint_cannot_outrank_lean_protein(self):
        pantry = {row["id"]: row for row in self._pantry()["ingredients"]}
        beans = pantry["black-beans"]
        self.assertEqual(estimated_fiber_g(beans), 15.0)
        rem = {"calories": 2000, "protein_g": 210, "carbs_g": 180, "fat_g": 55}
        bean_score = _score_ingredient(beans, rem, fiber_need_g=SOFT_FIBER_TARGET_G)
        for lean_id in ("chicken-breast", "canned-tuna", "egg-whites", "whey-protein"):
            lean_score = _score_ingredient(
                pantry[lean_id], rem, fiber_need_g=SOFT_FIBER_TARGET_G
            )
            self.assertGreater(lean_score, bean_score, msg=lean_id)

    def test_open_protein_pick_is_one_plate_not_1200g(self):
        beans = next(row for row in STAPLE_CATALOG if row["id"] == "black-beans")
        rem = {"calories": 2000, "protein_g": 210, "carbs_g": 180, "fat_g": 55}
        pick = _pick_continuous_portion(
            beans,
            rem,
            2200,
            {"calories": 0, "protein_g": 0, "carbs_g": 0, "fat_g": 0},
        )
        self.assertIsNotNone(pick)
        _servings, portion_g = pick
        plate_g = max(float(beans["serving_g"]) * 2.0, 250.0)
        self.assertLessEqual(portion_g, plate_g + 5.0)
        self.assertLess(portion_g, 500.0)

    def test_stocked_lean_protein_is_not_a_bean_day(self):
        plan = generate_meal_plan(
            self._pantry(),
            {"calories": 2000, "protein_g": 210, "carbs_g": 180, "fat_g": 55},
            EMPTY_CONSUMED,
        )
        self.assertTrue(plan["meals"], msg=plan.get("message"))
        planned_kcal = float(plan["planned_totals"]["calories"] or 0)
        self.assertGreater(planned_kcal, 0)
        by_id = {}
        for item in plan["items"]:
            iid = str(item.get("id") or item.get("name"))
            by_id[iid] = by_id.get(iid, 0.0) + float(item.get("calories") or 0)
        for meal in plan["meals"]:
            for item in meal["items"]:
                if item.get("portion_g") is not None:
                    self.assertLessEqual(float(item["portion_g"]), 250.0 + 0.5)
        for iid, kcal in by_id.items():
            self.assertLessEqual(
                kcal,
                planned_kcal * 0.40 + 0.5,
                msg=f"{iid} is {kcal:.0f} of {planned_kcal:.0f} kcal",
            )
        stocked = self._pantry()["ingredients"]
        protein_stocked = [
            row for row in stocked if "protein" in plate_roles_for_item(row)
        ]
        self.assertGreaterEqual(len(protein_stocked), 4)
        protein_planned = {
            str(item.get("id") or "")
            for item in plan["items"]
            if "protein" in plate_roles_for_item(item)
        }
        self.assertGreaterEqual(len(protein_planned), 3, msg=plan["items"])

        def _black_beans(item):
            blob = f"{item.get('id') or ''} {item.get('name') or ''}".lower()
            return "black bean" in blob

        lean_stocked = False
        for row in stocked:
            blob = f"{row.get('id') or ''} {row.get('name') or ''}".lower()
            if any(tok in blob for tok in ("chicken", "tuna", "egg white")):
                lean_stocked = True
                break
        self.assertTrue(lean_stocked)
        bean_meals = 0
        for meal in plan["meals"]:
            items = [it for it in meal["items"] if isinstance(it, dict)]
            if items and all(_black_beans(it) for it in items):
                self.fail(f"beans-only meal: {items}")
            if any(_black_beans(it) for it in items):
                bean_meals += 1
        self.assertLess(bean_meals, len(plan["meals"]))


# 10/5 flight night: locked Sleep 19:45 → 03:45, stale empty_at still 02:02.
_OCT5_SLEEP = {
    "start": "2026-10-05T19:45:00-04:00",
    "end": "2026-10-06T03:45:00-04:00",
    "locked": True,
    "tag": "[fitdash-sleep:2026-10-06]",
}
_OCT5_SLEEP_START = datetime(2026, 10, 5, 19, 45, tzinfo=ET)
_OCT5_SLEEP_END = datetime(2026, 10, 6, 3, 45, tzinfo=ET)
_STALE_OCT5_BATTERY = {
    "last_wake_at": "2026-10-04T13:02:00-04:00",
    "empty_at": "2026-10-05T02:02:00-04:00",
}


def _inside_oct5_sleep(dt: datetime) -> bool:
    return _OCT5_SLEEP_START <= dt < _OCT5_SLEEP_END


class SleepChipNoEat(unittest.TestCase):
    def test_oct5_fixture_pulls_midnight_and_drops_optional_snack(self):
        now = datetime(2026, 10, 5, 16, 0, tzinfo=ET)
        windows = parse_sleep_windows([_OCT5_SLEEP], ET)
        snack = datetime(2026, 10, 5, 21, 0, tzinfo=ET)
        midnight = datetime(2026, 10, 6, 0, 0, tzinfo=ET)
        placed = clamp_eat_instants(
            [snack, midnight],
            windows,
            optional=[True, False],
            now=now,
        )
        self.assertIsNone(placed[0])
        self.assertIsNotNone(placed[1])
        self.assertFalse(_inside_oct5_sleep(placed[1]))
        self.assertLess(placed[1], _OCT5_SLEEP_START)
        self.assertGreaterEqual(placed[1], now)

    def test_oct5_fixture_pulls_both_when_the_afternoon_is_still_open(self):
        now = datetime(2026, 10, 5, 10, 0, tzinfo=ET)
        windows = parse_sleep_windows([_OCT5_SLEEP], ET)
        placed = clamp_eat_instants(
            [
                datetime(2026, 10, 5, 21, 0, tzinfo=ET),
                datetime(2026, 10, 6, 0, 0, tzinfo=ET),
            ],
            windows,
            optional=[True, False],
            now=now,
        )
        self.assertIsNotNone(placed[0])
        self.assertIsNotNone(placed[1])
        for eat in placed:
            self.assertFalse(_inside_oct5_sleep(eat))
            self.assertLess(eat, _OCT5_SLEEP_START)
        gap = abs((placed[0] - placed[1]).total_seconds())
        self.assertGreaterEqual(gap, MIN_MEAL_GAP.total_seconds())

    def test_locked_chip_cuts_stale_empty_at_window(self):
        now = datetime(2026, 10, 5, 16, 0, tzinfo=ET)
        bare_start, bare_end = _eating_window_bounds(
            now,
            ET,
            "America/New_York",
            sleep_battery=_STALE_OCT5_BATTERY,
        )
        self.assertEqual(bare_end, datetime(2026, 10, 6, 0, 0, tzinfo=ET))
        windows = parse_sleep_windows([_OCT5_SLEEP], ET)
        _start, end = _eating_window_bounds(
            now,
            ET,
            "America/New_York",
            sleep_battery=_STALE_OCT5_BATTERY,
            sleep_windows=windows,
        )
        self.assertEqual(end, _OCT5_SLEEP_START)
        self.assertLess(end, bare_end)
        self.assertEqual(bare_start.date(), datetime(2026, 10, 5).date())

    def test_locked_chip_beats_a_later_unlocked_chip(self):
        now = datetime(2026, 10, 5, 16, 0, tzinfo=ET)
        windows = parse_sleep_windows(
            [
                {
                    "start": "2026-10-05T22:00:00-04:00",
                    "end": "2026-10-06T06:00:00-04:00",
                    "locked": False,
                },
                _OCT5_SLEEP,
            ],
            ET,
        )
        end = eating_end_for_sleep(
            now, windows, datetime(2026, 10, 6, 0, 0, tzinfo=ET)
        )
        self.assertEqual(end, _OCT5_SLEEP_START)

    def test_planner_does_not_schedule_2100_inside_locked_sleep(self):
        now = datetime(2026, 10, 5, 10, 0, tzinfo=ET)
        open_plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=_STALE_OCT5_BATTERY,
            sleep_blocks=[],
        )
        open_hours = {
            (
                datetime.fromisoformat(meal["eat_at"]).hour,
                datetime.fromisoformat(meal["eat_at"]).minute,
            )
            for meal in open_plan["meals"]
        }
        self.assertIn((21, 0), open_hours)
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=_STALE_OCT5_BATTERY,
            sleep_blocks=[_OCT5_SLEEP],
        )
        self.assertTrue(plan["meals"])
        self.assertFalse(plan["notes"]["kitchen_closed"])
        self.assertEqual(plan["notes"]["sleep_no_eat"][0]["start"][:16], "2026-10-05T19:45")
        labels = [meal["label"] for meal in plan["meals"]]
        self.assertNotIn("Optional snack", labels)
        for meal in plan["meals"]:
            eat = datetime.fromisoformat(meal["eat_at"])
            self.assertFalse(_inside_oct5_sleep(eat))
            self.assertLess(eat, _OCT5_SLEEP_START)
            self.assertNotEqual((eat.hour, eat.minute), (21, 0))
            self.assertNotEqual((eat.hour, eat.minute), (0, 0))

    def test_inside_locked_sleep_closes_the_kitchen(self):
        now = datetime(2026, 10, 5, 21, 0, tzinfo=ET)
        windows = parse_sleep_windows([_OCT5_SLEEP], ET)
        self.assertTrue(
            _kitchen_is_closed(
                now,
                datetime(2026, 10, 5, 0, 0, tzinfo=ET),
                datetime(2026, 10, 6, 0, 0, tzinfo=ET),
                sleep_windows=windows,
            )
        )
        plan = generate_meal_plan(
            STOCKED_CUTTING,
            FULL_TARGETS,
            EMPTY_CONSUMED,
            now=now,
            tz_name="America/New_York",
            sleep_battery=_STALE_OCT5_BATTERY,
            sleep_blocks=[_OCT5_SLEEP],
        )
        self.assertEqual(plan["meals"], [])
        self.assertTrue(plan["notes"]["kitchen_closed"])
        self.assertEqual(plan["notes"]["empty_plan_reason"], "kitchen_closed")


if __name__ == "__main__":
    unittest.main()
