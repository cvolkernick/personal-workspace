"""Pure in-memory unit tests for rt_dashboard.restock_venues.

Uses synthetic dicts only — no cart writes, no Google Tasks, no network or
live-service access.
"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard import restock_venues  # noqa: E402
from rt_dashboard.restock_venues import (  # noqa: E402
    COSTCO_IDS,
    COSTCO_NAME_NEEDLES,
    OTHER_IDS,
    OTHER_NAME_NEEDLES,
    VENUE_COSTCO,
    VENUE_OTHER,
    VENUE_WALMART,
    VENUES,
    group_by_venue,
    normalize_venue,
    restock_line,
    slug,
    tag_item,
    tag_items,
    venue_for_item,
)


class TestSlugAndNormalizeVenue(unittest.TestCase):
    def test_slug_case_and_punctuation(self):
        cases = [
            ("Broccoli", "broccoli"),
            ("CHICKEN BREAST", "chicken-breast"),
            ("Nonfat, Greek Yogurt (Plain)!", "nonfat-greek-yogurt-plain"),
            ("  ---eggs___whole/large---  ", "eggs-whole-large"),
            ("2% Milk & Honey", "2-milk-honey"),
            ("brown---rice", "brown-rice"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(slug(raw), expected)

    def test_slug_empty_whitespace_punctuation_only_and_none(self):
        for raw in ("", "   ", "\t\n", "---!!@@##/", None):
            with self.subTest(raw=raw):
                self.assertEqual(slug(raw), "")

    def test_normalize_venue_canonical_values(self):
        cases = [
            ("walmart", VENUE_WALMART),
            ("WALMART", VENUE_WALMART),
            ("  Walmart  ", VENUE_WALMART),
            ("costco", VENUE_COSTCO),
            ("Costco", VENUE_COSTCO),
            ("\tCOSTCO\n", VENUE_COSTCO),
            ("other", VENUE_OTHER),
            ("OTHER", VENUE_OTHER),
            ("  Other ", VENUE_OTHER),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_venue(raw), expected)

    def test_normalize_venue_aliases(self):
        cases = [
            ("wm", VENUE_WALMART),
            ("WM", VENUE_WALMART),
            ("  wally  ", VENUE_WALMART),
            ("Wally", VENUE_WALMART),
            ("walmart.com", VENUE_WALMART),
            ("Walmart.COM", VENUE_WALMART),
            ("costco.com", VENUE_COSTCO),
            ("COSTCO.COM", VENUE_COSTCO),
            ("costco wholesale", VENUE_COSTCO),
            ("Costco   Wholesale", VENUE_COSTCO),
            ("  COSTCO\tWHOLESALE\n", VENUE_COSTCO),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_venue(raw), expected)

    def test_normalize_venue_empty_and_unknown_return_none(self):
        for raw in (
            None,
            "",
            "   ",
            0,
            False,
            "target",
            "amazon",
            "trader joes",
            "whole foods",
            "walmart wholesale",
            "costco.org",
        ):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_venue(raw))


class TestVenueForItem(unittest.TestCase):
    def test_explicit_venue_store_retailer_precedence(self):
        # venue wins over store, retailer, and item heuristics.
        self.assertEqual(
            venue_for_item(
                {
                    "id": "chicken-breast",
                    "name": "Chicken breast",
                    "venue": "walmart",
                    "store": "costco",
                    "retailer": "other",
                }
            ),
            VENUE_WALMART,
        )
        self.assertEqual(
            venue_for_item(
                {
                    "id": "broccoli",
                    "venue": "Costco Wholesale",
                    "store": "walmart",
                }
            ),
            VENUE_COSTCO,
        )
        self.assertEqual(
            venue_for_item(
                {
                    "id": "chicken-burrito-bowl",
                    "venue": "wm",
                }
            ),
            VENUE_WALMART,
        )
        # store wins over retailer and heuristics when venue is absent or empty.
        self.assertEqual(
            venue_for_item(
                {
                    "id": "broccoli",
                    "store": "costco.com",
                    "retailer": "walmart",
                }
            ),
            VENUE_COSTCO,
        )
        self.assertEqual(
            venue_for_item(
                {
                    "id": "broccoli",
                    "venue": "",
                    "store": "other",
                    "retailer": "costco",
                }
            ),
            VENUE_OTHER,
        )
        self.assertEqual(
            venue_for_item(
                {
                    "id": "chicken-breast",
                    "venue": None,
                    "store": "wally",
                }
            ),
            VENUE_WALMART,
        )
        # retailer applies when venue and store are absent or empty.
        self.assertEqual(
            venue_for_item(
                {
                    "id": "broccoli",
                    "venue": "",
                    "store": None,
                    "retailer": "costco wholesale",
                }
            ),
            VENUE_COSTCO,
        )
        self.assertEqual(
            venue_for_item({"id": "chicken-breast", "retailer": "walmart.com"}),
            VENUE_WALMART,
        )

    def test_invalid_explicit_venue_falls_back(self):
        self.assertEqual(
            venue_for_item({"id": "broccoli", "name": "Broccoli", "venue": "target"}),
            VENUE_WALMART,
        )
        self.assertEqual(
            venue_for_item({"id": "chicken-breast", "store": "amazon"}),
            VENUE_COSTCO,
        )
        self.assertEqual(
            venue_for_item({"id": "chicken-burrito-bowl", "retailer": "chipotle"}),
            VENUE_OTHER,
        )
        self.assertEqual(
            venue_for_item({"venue": "target"}),
            VENUE_OTHER,
        )
        # Truthy invalid venue short-circuits `venue or store or retailer`
        # before falling back to item heuristics.
        self.assertEqual(
            venue_for_item(
                {
                    "id": "broccoli",
                    "venue": "target",
                    "store": "costco",
                    "retailer": "other",
                }
            ),
            VENUE_WALMART,
        )

    def test_prepared_and_other_items(self):
        for oid in sorted(OTHER_IDS):
            with self.subTest(other_id=oid):
                self.assertEqual(venue_for_item({"id": oid}), VENUE_OTHER)
        # Non-slugged id forms still match OTHER_IDS.
        self.assertEqual(
            venue_for_item({"id": "Double_Cheeseburger"}),
            VENUE_OTHER,
        )
        self.assertEqual(
            venue_for_item({"id": "Chicken Burrito Bowl"}),
            VENUE_OTHER,
        )

        for needle in OTHER_NAME_NEEDLES:
            with self.subTest(other_needle=needle):
                self.assertEqual(
                    venue_for_item({"name": f"Quick {needle.upper()} special"}),
                    VENUE_OTHER,
                )
                self.assertEqual(
                    venue_for_item({"title": f"  {needle}  "}),
                    VENUE_OTHER,
                )

        # Generic placeholder names map to other; more specific names stay walmart.
        for generic in ("staples", "GROCERIES", "  Shopping  "):
            with self.subTest(generic=generic):
                self.assertEqual(venue_for_item({"name": generic}), VENUE_OTHER)
                self.assertEqual(
                    venue_for_item({"id": "spinach", "name": generic}),
                    VENUE_OTHER,
                )
        self.assertEqual(
            venue_for_item({"name": "Fresh groceries bag"}),
            VENUE_WALMART,
        )

        # Prepared/other checks take precedence over Costco heuristics.
        self.assertEqual(
            venue_for_item(
                {
                    "id": "chicken-burrito-bowl",
                    "name": "Chicken breast burrito bowl",
                }
            ),
            VENUE_OTHER,
        )
        self.assertEqual(
            venue_for_item({"name": "Greek yogurt burrito bowl"}),
            VENUE_OTHER,
        )

    def test_costco_ids_and_names(self):
        for cid in sorted(COSTCO_IDS):
            with self.subTest(costco_id=cid):
                self.assertEqual(venue_for_item({"id": cid}), VENUE_COSTCO)
        # Non-slugged id forms still match COSTCO_IDS.
        self.assertEqual(venue_for_item({"id": "Chicken_Breast"}), VENUE_COSTCO)
        self.assertEqual(venue_for_item({"id": "Eggs Whole"}), VENUE_COSTCO)

        for needle in COSTCO_NAME_NEEDLES:
            with self.subTest(costco_needle=needle):
                self.assertEqual(
                    venue_for_item({"name": f"Organic {needle.upper()} pack"}),
                    VENUE_COSTCO,
                )
                self.assertEqual(
                    venue_for_item({"title": f"Bulk  {needle}  bag"}),
                    VENUE_COSTCO,
                )

        # name takes precedence over title when both are provided.
        self.assertEqual(
            venue_for_item({"name": "Broccoli", "title": "Chicken breast"}),
            VENUE_WALMART,
        )
        self.assertEqual(
            venue_for_item({"name": "", "title": "Chicken breast"}),
            VENUE_COSTCO,
        )

    def test_default_walmart(self):
        for item in (
            {"id": "broccoli", "name": "Broccoli"},
            {"name": "Baby Spinach"},
            {"id": "bananas"},
            {"title": "Extra Virgin Olive Oil"},
            {"name": "Rolled oatmeal"},
        ):
            with self.subTest(item=item):
                self.assertEqual(venue_for_item(item), VENUE_WALMART)

    def test_empty_and_non_dict_inputs(self):
        for item in (
            None,
            {},
            {"id": "", "name": ""},
            {"id": "   ", "name": "   ", "title": ""},
            {"id": "---"},
            "broccoli",
            123,
            [],
        ):
            with self.subTest(item=item):
                self.assertEqual(venue_for_item(item), VENUE_OTHER)


class TestTagItemAndTagItems(unittest.TestCase):
    def test_tag_item_copies_without_mutating_input(self):
        original = {
            "id": "broccoli",
            "name": "Broccoli",
            "need": "out of stock",
            "extra": {"nested": 1},
        }
        snapshot = copy.deepcopy(original)

        tagged = tag_item(original)

        self.assertIsNot(tagged, original)
        self.assertEqual(original, snapshot)
        self.assertNotIn("venue", original)
        self.assertEqual(tagged["venue"], VENUE_WALMART)
        self.assertEqual(tagged["id"], "broccoli")
        self.assertEqual(tagged["need"], "out of stock")
        self.assertEqual(tagged["extra"], {"nested": 1})

    def test_tag_item_normalizes_existing_venue_without_mutating_input(self):
        aliased = {"id": "broccoli", "venue": "Costco Wholesale"}
        tagged_alias = tag_item(aliased)
        self.assertEqual(aliased, {"id": "broccoli", "venue": "Costco Wholesale"})
        self.assertEqual(tagged_alias["venue"], VENUE_COSTCO)

        invalid = {"id": "chicken-breast", "venue": "target"}
        tagged_invalid = tag_item(invalid)
        self.assertEqual(invalid, {"id": "chicken-breast", "venue": "target"})
        self.assertEqual(tagged_invalid["venue"], VENUE_COSTCO)

    def test_tag_item_empty_and_non_dict_inputs(self):
        empty: dict = {}
        tagged_empty = tag_item(empty)
        self.assertEqual(empty, {})
        self.assertEqual(tagged_empty, {"venue": VENUE_OTHER})

        for raw in (None, "broccoli", 42, []):
            with self.subTest(raw=raw):
                self.assertEqual(tag_item(raw), {"venue": VENUE_OTHER})

    def test_tag_items_copies_without_mutating_and_drops_non_dicts(self):
        a = {"id": "broccoli", "name": "Broccoli"}
        b = {"id": "oats", "name": "Oats"}
        c = {"name": "Pantry staples"}
        items = [a, None, "not-a-dict", 7, ["nested"], b, True, c]
        snapshots = [copy.deepcopy(a), copy.deepcopy(b), copy.deepcopy(c)]

        tagged = tag_items(items)

        self.assertEqual([a, b, c], snapshots)
        self.assertEqual(len(tagged), 3)
        self.assertEqual([row["venue"] for row in tagged], [VENUE_WALMART, VENUE_COSTCO, VENUE_OTHER])
        for src, dst in zip((a, b, c), tagged):
            self.assertIsNot(src, dst)
            self.assertNotIn("venue", src)

    def test_tag_items_accepts_iterables_and_empty_inputs(self):
        gen = (x for x in ({"id": "spinach"}, "skip", {"id": "brown-rice"}))
        tagged = tag_items(gen)
        self.assertEqual(
            tagged,
            [
                {"id": "spinach", "venue": VENUE_WALMART},
                {"id": "brown-rice", "venue": VENUE_COSTCO},
            ],
        )

        for empty in (None, [], (), (x for x in ()), [None, "x", 1, []]):
            with self.subTest(empty=empty):
                self.assertEqual(tag_items(empty), [])


class TestRestockLine(unittest.TestCase):
    def test_defaults_for_empty_and_non_dict_inputs(self):
        expected = {
            "id": None,
            "name": "",
            "action": "restock",
            "venue": VENUE_OTHER,
            "reason": "",
            "suggested_qty": None,
            "query": "",
        }
        for raw in ({}, None, "broccoli", 99):
            with self.subTest(raw=raw):
                self.assertEqual(restock_line(raw), expected)

    def test_field_mapping_and_precedence(self):
        item = {
            "id": "  chicken-breast  ",
            "name": "  Chicken breast  ",
            "action": "  buy  ",
            "reason": "low protein stock",
            "need": "fallback need",
            "suggested_qty": {"count": 2, "unit": "lb"},
            "extra_field": "ignored",
        }
        snapshot = copy.deepcopy(item)

        line = restock_line(item)

        self.assertEqual(item, snapshot)
        self.assertEqual(
            line,
            {
                "id": "chicken-breast",
                "name": "Chicken breast",
                "action": "buy",
                "venue": VENUE_COSTCO,
                "reason": "low protein stock",
                "suggested_qty": {"count": 2, "unit": "lb"},
                "query": "Chicken breast",
            },
        )

        # Falls back to `need` when `reason` is missing or empty.
        need_line = restock_line({"id": "broccoli", "name": "Broccoli", "need": "out"})
        self.assertEqual(need_line["reason"], "out")
        self.assertEqual(need_line["venue"], VENUE_WALMART)
        self.assertEqual(need_line["action"], "restock")

        empty_reason = restock_line(
            {"id": "broccoli", "name": "Broccoli", "reason": "", "need": "low"}
        )
        self.assertEqual(empty_reason["reason"], "low")

    def test_blank_id_and_action_fall_back_to_defaults(self):
        line = restock_line(
            {
                "id": "   ",
                "name": "Spinach",
                "action": "   ",
                "venue": "wm",
            }
        )
        self.assertIsNone(line["id"])
        self.assertEqual(line["action"], "restock")
        self.assertEqual(line["venue"], VENUE_WALMART)
        self.assertEqual(line["query"], "Spinach")

    def test_suggested_qty_non_dict_and_empty_dict_become_none(self):
        for bad_qty in (None, {}, 3, 1.5, "2 bags", ["1 lb"], True, False):
            with self.subTest(suggested_qty=bad_qty):
                line = restock_line(
                    {
                        "id": "broccoli",
                        "name": "Broccoli",
                        "suggested_qty": bad_qty,
                    }
                )
                self.assertIsNone(line["suggested_qty"])


class TestGroupByVenue(unittest.TestCase):
    def test_empty_and_non_dict_inputs_return_all_three_groups(self):
        expected = {VENUE_WALMART: [], VENUE_COSTCO: [], VENUE_OTHER: []}
        for raw in (None, [], (), (x for x in ()), [None, "x", 5, []]):
            with self.subTest(raw=raw):
                grouped = group_by_venue(raw)
                self.assertEqual(tuple(grouped.keys()), VENUES)
                self.assertEqual(grouped, expected)

    def test_all_three_groups_and_order_preservation(self):
        items = [
            {"id": "broccoli", "name": "Broccoli"},
            {"id": "chicken-breast", "name": "Chicken breast"},
            {"name": "High-protein staples"},
            "skip-me",
            {"id": "spinach", "name": "Spinach"},
            {"id": "greek-yogurt", "name": "Greek yogurt"},
            {"id": "double-cheeseburger", "name": "Double cheeseburger"},
            None,
            {"id": "bananas", "name": "Bananas"},
            {"id": "oats", "name": "Oats"},
        ]
        originals = [copy.deepcopy(x) for x in items if isinstance(x, dict)]

        grouped = group_by_venue(x for x in items)

        self.assertEqual(tuple(grouped.keys()), VENUES)
        self.assertEqual(
            [row["name"] for row in grouped[VENUE_WALMART]],
            ["Broccoli", "Spinach", "Bananas"],
        )
        self.assertEqual(
            [row["name"] for row in grouped[VENUE_COSTCO]],
            ["Chicken breast", "Greek yogurt", "Oats"],
        )
        self.assertEqual(
            [row["name"] for row in grouped[VENUE_OTHER]],
            ["High-protein staples", "Double cheeseburger"],
        )
        # Input dicts were not mutated.
        self.assertEqual([x for x in items if isinstance(x, dict)], originals)

    def test_untagged_uses_restock_line_and_tagged_uses_tag_item(self):
        untagged = {"id": "broccoli", "name": "Broccoli", "extra": "dropped"}
        tagged = {
            "id": "spinach",
            "name": "Spinach",
            "venue": "WM",
            "extra": "kept",
        }
        grouped = group_by_venue([untagged, tagged])

        self.assertEqual(len(grouped[VENUE_WALMART]), 2)
        first, second = grouped[VENUE_WALMART]
        # Untagged row went through restock_line.
        self.assertEqual(
            first,
            {
                "id": "broccoli",
                "name": "Broccoli",
                "action": "restock",
                "venue": VENUE_WALMART,
                "reason": "",
                "suggested_qty": None,
                "query": "Broccoli",
            },
        )
        # Pre-tagged row went through tag_item (keeps extra keys, normalizes venue).
        self.assertEqual(
            second,
            {
                "id": "spinach",
                "name": "Spinach",
                "venue": VENUE_WALMART,
                "extra": "kept",
            },
        )

    def test_unknown_venue_fallback(self):
        # Unknown explicit venue on empty item lands in other; on named item
        # re-resolves through venue_for_item.
        grouped = group_by_venue(
            [
                {"venue": "target"},
                {"id": "broccoli", "name": "Broccoli", "venue": "target"},
                {"id": "oats", "name": "Oats", "venue": "amazon"},
            ]
        )
        self.assertEqual([r["venue"] for r in grouped[VENUE_OTHER]], [VENUE_OTHER])
        self.assertEqual([r["id"] for r in grouped[VENUE_WALMART]], ["broccoli"])
        self.assertEqual([r["id"] for r in grouped[VENUE_COSTCO]], ["oats"])

        # Defensive fallback inside group_by_venue when a tagged row carries
        # an unrecognized venue value: routes to other and rewrites venue.
        with mock.patch.object(
            restock_venues,
            "tag_item",
            return_value={"name": "Mystery", "venue": "target"},
        ):
            defensive = group_by_venue([{"name": "Mystery", "venue": "x"}])
        self.assertEqual(defensive[VENUE_WALMART], [])
        self.assertEqual(defensive[VENUE_COSTCO], [])
        self.assertEqual(
            defensive[VENUE_OTHER],
            [{"name": "Mystery", "venue": VENUE_OTHER}],
        )

        # When a tagged row has an empty/None venue, group_by_venue still
        # routes it into the other bucket.
        for empty_venue in ("", None):
            with self.subTest(empty_venue=empty_venue):
                with mock.patch.object(
                    restock_venues,
                    "tag_item",
                    return_value={"name": "Mystery", "venue": empty_venue},
                ):
                    defensive = group_by_venue([{"name": "Mystery", "venue": "x"}])
                self.assertEqual(defensive[VENUE_WALMART], [])
                self.assertEqual(defensive[VENUE_COSTCO], [])
                self.assertEqual(len(defensive[VENUE_OTHER]), 1)
                self.assertEqual(defensive[VENUE_OTHER][0]["name"], "Mystery")


if __name__ == "__main__":
    unittest.main()
