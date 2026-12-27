"""Pure unit tests for synthetic panel helpers in rt_dashboard.lab_panels.

Covers only the 6 pure helpers (panel_draw_date, apply_draw_date,
identity_keys, same_panel, union_markers, union_panels) with synthetic dicts.
Storage-reading helpers are intentionally excluded.
"""

from __future__ import annotations

import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard.lab_panels import (  # noqa: E402
    apply_draw_date,
    identity_keys,
    panel_draw_date,
    same_panel,
    union_markers,
    union_panels,
)


class PanelDrawDateTests(unittest.TestCase):
    def test_precedence_collected_over_draw_date_over_date(self) -> None:
        panel = {
            "collected": "2026-04-01",
            "draw_date": "2026-04-02",
            "date": "2026-04-03",
        }
        self.assertEqual(panel_draw_date(panel), "2026-04-01")

        panel_no_collected = {
            "draw_date": "2026-04-02",
            "date": "2026-04-03",
        }
        self.assertEqual(panel_draw_date(panel_no_collected), "2026-04-02")

        panel_date_only = {"date": "2026-04-03"}
        self.assertEqual(panel_draw_date(panel_date_only), "2026-04-03")

    def test_falls_back_when_higher_priority_missing_or_malformed(self) -> None:
        self.assertEqual(
            panel_draw_date(
                {
                    "collected": "",
                    "draw_date": "04/02/2026",
                    "date": "2026-04-03",
                }
            ),
            "2026-04-03",
        )
        self.assertEqual(
            panel_draw_date(
                {
                    "collected": "2026-4-1",
                    "draw_date": "2026-04-02",
                    "date": "2026-04-03",
                }
            ),
            "2026-04-02",
        )

    def test_truncates_iso_timestamps_to_date(self) -> None:
        self.assertEqual(
            panel_draw_date({"collected": "2026-04-10T07:30:00Z"}),
            "2026-04-10",
        )
        self.assertEqual(
            panel_draw_date({"date": "2026-04-11 08:15"}),
            "2026-04-11",
        )

    def test_ignores_reported_only_and_malformed_dates(self) -> None:
        self.assertEqual(panel_draw_date({"reported": "2026-04-05"}), "")
        self.assertEqual(panel_draw_date({"collected": "2026/04/01", "date": "bad"}), "")
        self.assertEqual(panel_draw_date({"collected": None, "draw_date": None, "date": ""}), "")

    def test_non_dict_and_empty_inputs_return_empty_string(self) -> None:
        for bad in ({}, None, [], "2026-04-01", 20260401):
            self.assertEqual(panel_draw_date(bad), "")  # type: ignore[arg-type]


class ApplyDrawDateTests(unittest.TestCase):
    def test_corrects_date_from_collected_and_preserves_reported(self) -> None:
        raw = {
            "date": "2026-03-04",
            "collected": "2026-03-02",
            "lab": "Synth Lab",
            "markers": {"apob": {"id": "apob", "value": 80}},
        }
        out, corrected = apply_draw_date(raw)
        self.assertTrue(corrected)
        self.assertEqual(out["date"], "2026-03-02")
        self.assertEqual(out["draw_date"], "2026-03-02")
        self.assertEqual(out["collected"], "2026-03-02")
        self.assertEqual(out["reported"], "2026-03-04")
        self.assertEqual(out["markers"]["apob"]["value"], 80)

    def test_keeps_existing_reported_when_correcting(self) -> None:
        raw = {
            "date": "2026-03-05",
            "collected": "2026-03-02",
            "reported": "2026-03-06",
        }
        out, corrected = apply_draw_date(raw)
        self.assertTrue(corrected)
        self.assertEqual(out["date"], "2026-03-02")
        self.assertEqual(out["draw_date"], "2026-03-02")
        self.assertEqual(out["reported"], "2026-03-06")

    def test_already_matching_collected_and_date_is_not_corrected(self) -> None:
        raw = {"date": "2026-03-02", "collected": "2026-03-02"}
        out, corrected = apply_draw_date(raw)
        self.assertFalse(corrected)
        self.assertEqual(out["date"], "2026-03-02")
        self.assertEqual(out["draw_date"], "2026-03-02")
        self.assertEqual(out["collected"], "2026-03-02")
        self.assertNotIn("reported", out)

    def test_date_only_backfills_draw_date_and_collected(self) -> None:
        out, corrected = apply_draw_date({"date": "2026-05-10"})
        self.assertFalse(corrected)
        self.assertEqual(out["date"], "2026-05-10")
        self.assertEqual(out["draw_date"], "2026-05-10")
        self.assertEqual(out["collected"], "2026-05-10")
        self.assertNotIn("reported", out)

    def test_draw_date_only_backfills_date_and_collected_without_correction(self) -> None:
        out, corrected = apply_draw_date({"draw_date": "2026-05-12"})
        self.assertFalse(corrected)
        self.assertEqual(out["date"], "2026-05-12")
        self.assertEqual(out["draw_date"], "2026-05-12")
        self.assertEqual(out["collected"], "2026-05-12")
        self.assertNotIn("reported", out)

    def test_draw_date_disagrees_with_date_corrects_and_backfills_collected(self) -> None:
        out, corrected = apply_draw_date(
            {"date": "2026-05-15", "draw_date": "2026-05-12"}
        )
        self.assertTrue(corrected)
        self.assertEqual(out["date"], "2026-05-12")
        self.assertEqual(out["draw_date"], "2026-05-12")
        self.assertEqual(out["collected"], "2026-05-12")
        self.assertEqual(out["reported"], "2026-05-15")

    def test_timestamp_values_normalized_and_reported_sliced(self) -> None:
        raw = {
            "date": "2026-03-04T12:00:00Z",
            "collected": "2026-03-02T07:05:00Z",
        }
        out, corrected = apply_draw_date(raw)
        self.assertTrue(corrected)
        self.assertEqual(out["date"], "2026-03-02")
        self.assertEqual(out["draw_date"], "2026-03-02")
        self.assertEqual(out["reported"], "2026-03-04")
        self.assertEqual(out["collected"], "2026-03-02T07:05:00Z")

    def test_no_valid_date_leaves_panel_uncorrected(self) -> None:
        raw = {"lab": "Synth Lab", "date": "not-a-date"}
        out, corrected = apply_draw_date(raw)
        self.assertFalse(corrected)
        self.assertEqual(out, raw)
        self.assertNotIn("draw_date", out)
        self.assertNotIn("reported", out)

    def test_non_dict_returns_empty_dict_and_false(self) -> None:
        for bad in (None, "invalid", [1, 2]):
            out, corrected = apply_draw_date(bad)  # type: ignore[arg-type]
            self.assertEqual(out, {})
            self.assertFalse(corrected)

    def test_does_not_mutate_input_or_marker_values(self) -> None:
        raw = {
            "date": "2026-03-04",
            "collected": "2026-03-02",
            "markers": {"ldl": {"id": "ldl", "value": 95.0, "unit": "mg/dL"}},
        }
        snapshot = deepcopy(raw)
        out, corrected = apply_draw_date(raw)
        self.assertTrue(corrected)
        out["markers"]["ldl"]["value"] = 999.0
        self.assertEqual(raw, snapshot)


class IdentityKeysTests(unittest.TestCase):
    def test_includes_order_panel_and_draw_lab_keys(self) -> None:
        panel = {
            "order_id": "ORD-100",
            "panel_id": "PAN-200",
            "collected": "2026-06-01",
            "lab": "Alpha Labs",
        }
        self.assertEqual(
            identity_keys(panel),
            {
                ("order", "ORD-100"),
                ("panel", "PAN-200"),
                ("draw", "2026-06-01", "alpha labs"),
            },
        )

    def test_strips_whitespace_and_lowercases_lab_only(self) -> None:
        panel = {
            "order_id": "  Ord-AbC  ",
            "panel_id": "  Pan-XyZ  ",
            "date": "2026-06-02",
            "lab": "  Beta HEALTH  ",
        }
        self.assertEqual(
            identity_keys(panel),
            {
                ("order", "Ord-AbC"),
                ("panel", "Pan-XyZ"),
                ("draw", "2026-06-02", "beta health"),
            },
        )

    def test_blank_order_and_panel_ids_are_omitted(self) -> None:
        panel = {
            "order_id": "   ",
            "panel_id": "",
            "date": "2026-06-03",
            "lab": "Gamma",
        }
        self.assertEqual(identity_keys(panel), {("draw", "2026-06-03", "gamma")})

    def test_draw_key_uses_collected_precedence_and_empty_lab_fallback(self) -> None:
        panel = {
            "collected": "2026-06-01",
            "date": "2026-06-05",
        }
        self.assertEqual(identity_keys(panel), {("draw", "2026-06-01", "")})

    def test_missing_or_invalid_draw_date_omits_draw_key(self) -> None:
        panel = {"lab": "Alpha Labs", "date": "bad-date", "panel_id": "P-1"}
        self.assertEqual(identity_keys(panel), {("panel", "P-1")})
        self.assertEqual(identity_keys({"lab": "Alpha Labs"}), set())

    def test_numeric_ids_stringified(self) -> None:
        panel = {"order_id": 424242, "panel_id": 7}
        self.assertEqual(
            identity_keys(panel),
            {("order", "424242"), ("panel", "7")},
        )

    def test_non_dict_and_empty_return_empty_set(self) -> None:
        for bad in ({}, None, [], "panel"):
            self.assertEqual(identity_keys(bad), set())  # type: ignore[arg-type]


class SamePanelTests(unittest.TestCase):
    def test_matches_by_order_id_alone(self) -> None:
        a = {"order_id": "ORD-1", "date": "2026-01-01", "lab": "Lab A"}
        b = {"order_id": "ORD-1", "date": "2026-01-03", "lab": "Lab B"}
        self.assertTrue(same_panel(a, b))

    def test_matches_by_panel_id_alone(self) -> None:
        a = {"panel_id": "P-1", "date": "2026-01-01", "lab": "Lab A"}
        b = {"panel_id": "P-1", "date": "2026-01-02", "lab": "Lab B"}
        self.assertTrue(same_panel(a, b))

    def test_matches_by_draw_date_and_case_insensitive_lab(self) -> None:
        a = {"date": "2026-07-01", "lab": "Synth Diagnostics"}
        b = {"draw_date": "2026-07-01", "lab": "  synth diagnostics "}
        self.assertTrue(same_panel(a, b))

    def test_matches_when_collected_matches_other_date(self) -> None:
        a = {"collected": "2026-07-01", "date": "2026-07-03", "lab": "Synth"}
        b = {"date": "2026-07-01", "lab": "synth"}
        self.assertTrue(same_panel(a, b))

    def test_distinct_order_ids_stay_distinct_even_with_same_panel_id_and_draw(self) -> None:
        a = {
            "order_id": "ORD-1",
            "panel_id": "SAME-PID",
            "date": "2026-07-01",
            "lab": "Synth",
        }
        b = {
            "order_id": "ORD-2",
            "panel_id": "SAME-PID",
            "date": "2026-07-01",
            "lab": "Synth",
        }
        self.assertFalse(same_panel(a, b))

    def test_distinct_panel_ids_stay_distinct_without_matching_order_id(self) -> None:
        a = {"panel_id": "P-1", "date": "2026-07-01", "lab": "Synth"}
        b = {"panel_id": "P-2", "date": "2026-07-01", "lab": "Synth"}
        self.assertFalse(same_panel(a, b))

        # Only one side has order_id -> still not a matching order_id pair.
        a_one_order = {
            "order_id": "ORD-1",
            "panel_id": "P-1",
            "date": "2026-07-01",
            "lab": "Synth",
        }
        self.assertFalse(same_panel(a_one_order, b))

    def test_matching_order_id_overrides_distinct_panel_ids(self) -> None:
        a = {"order_id": "ORD-9", "panel_id": "P-1", "date": "2026-07-01", "lab": "Synth"}
        b = {"order_id": "ORD-9", "panel_id": "P-2", "date": "2026-07-01", "lab": "Synth"}
        self.assertTrue(same_panel(a, b))

    def test_one_sided_order_or_panel_id_falls_back_to_shared_draw_and_lab(self) -> None:
        a = {"order_id": "ORD-1", "panel_id": "P-1", "date": "2026-07-01", "lab": "Synth"}
        b = {"date": "2026-07-01", "lab": "Synth"}
        self.assertTrue(same_panel(a, b))

        c = {"date": "2026-07-02", "lab": "Synth"}
        self.assertFalse(same_panel(a, c))

    def test_different_lab_or_date_returns_false(self) -> None:
        self.assertFalse(
            same_panel(
                {"date": "2026-07-01", "lab": "Lab A"},
                {"date": "2026-07-01", "lab": "Lab B"},
            )
        )
        self.assertFalse(
            same_panel(
                {"date": "2026-07-01", "lab": "Lab A"},
                {"date": "2026-07-02", "lab": "Lab A"},
            )
        )

    def test_empty_and_none_inputs_return_false(self) -> None:
        self.assertFalse(same_panel({}, {}))
        self.assertFalse(same_panel(None, {"date": "2026-07-01"}))  # type: ignore[arg-type]
        self.assertFalse(same_panel({"date": "2026-07-01"}, None))  # type: ignore[arg-type]
        self.assertFalse(same_panel(None, None))  # type: ignore[arg-type]


class UnionMarkersTests(unittest.TestCase):
    def test_adds_missing_markers_and_preserves_base_values(self) -> None:
        base = {
            "date": "2026-08-01",
            "markers": {
                "apob": {"id": "apob", "name": "ApoB", "value": 75.0, "unit": "mg/dL"},
            },
            "marker_order": ["apob"],
        }
        extra = {
            "date": "2026-08-01",
            "markers": {
                "apob": {"id": "apob", "name": "ApoB", "value": 99.0, "unit": "mg/dL"},
                "ferritin": {"id": "ferritin", "name": "Ferritin", "value": 110.0, "unit": "ng/mL"},
            },
            "marker_order": ["apob", "ferritin"],
        }
        merged = union_markers(base, extra)
        self.assertEqual(merged["markers"]["apob"]["value"], 75.0)
        self.assertEqual(merged["markers"]["ferritin"]["value"], 110.0)
        self.assertEqual(merged["marker_order"], ["apob", "ferritin"])

    def test_canonical_alias_dedup_keeps_base_marker_value(self) -> None:
        base = {
            "markers": {
                "ldl_mg_dl": {
                    "id": "ldl_mg_dl",
                    "name": "LDL Cholesterol",
                    "value": 60.0,
                },
            },
        }
        extra = {
            "markers": {
                "ldl_c": {
                    "id": "LDL-C",
                    "name": "LDL-C",
                    "value": 120.0,
                },
                "hdl_c": {
                    "id": "HDL-C",
                    "name": "HDL Cholesterol",
                    "value": 55.0,
                },
            },
        }
        merged = union_markers(base, extra)
        self.assertIn("ldl_mg_dl", merged["markers"])
        self.assertNotIn("ldl_c", merged["markers"])
        self.assertEqual(merged["markers"]["ldl_mg_dl"]["value"], 60.0)
        self.assertEqual(merged["markers"]["hdl_c"]["value"], 55.0)
        self.assertEqual(merged["marker_order"], ["ldl_mg_dl", "hdl_c"])

    def test_dedups_duplicate_canonical_ids_within_extra(self) -> None:
        base = {"markers": {}}
        extra = {
            "markers": {
                "first_apob": {"id": "ApoB", "value": 70.0},
                "second_apob": {"id": "Apolipoprotein B", "value": 85.0},
            },
            "marker_order": ["first_apob", "second_apob"],
        }
        merged = union_markers(base, extra)
        self.assertEqual(list(merged["markers"].keys()), ["first_apob"])
        self.assertEqual(merged["markers"]["first_apob"]["value"], 70.0)
        self.assertEqual(merged["marker_order"], ["first_apob"])

    def test_key_collision_with_different_canonical_id_renames_extra_key(self) -> None:
        base = {
            "markers": {
                "row0": {"id": "apob", "value": 80.0},
            },
            "marker_order": ["row0"],
        }
        extra = {
            "markers": {
                "row0": {"id": "ferritin", "value": 95.0},
            },
            "marker_order": ["row0"],
        }
        merged = union_markers(base, extra)
        self.assertEqual(merged["markers"]["row0"]["id"], "apob")
        self.assertEqual(merged["markers"]["row0"]["value"], 80.0)
        self.assertIn("row0_1", merged["markers"])
        self.assertEqual(merged["markers"]["row0_1"]["id"], "ferritin")
        self.assertEqual(merged["markers"]["row0_1"]["value"], 95.0)
        self.assertEqual(merged["marker_order"], ["row0", "row0_1"])

    def test_respects_marker_order_and_unlisted_keys(self) -> None:
        base = {
            "markers": {
                "b": {"id": "ferritin", "value": 50},
                "a": {"id": "apob", "value": 70},
            },
            "marker_order": ["a"],
        }
        extra = {
            "markers": {
                "d": {"id": "glucose", "value": 88},
                "c": {"id": "hdl", "value": 60},
            },
            "marker_order": ["c"],
        }
        merged = union_markers(base, extra)
        # Base's existing marker_order is preserved, followed by extra's ordered then unlisted keys.
        self.assertEqual(merged["marker_order"], ["a", "c", "d"])
        self.assertEqual(set(merged["markers"].keys()), {"a", "b", "c", "d"})

    def test_list_shaped_markers_in_base_and_extra(self) -> None:
        base = {
            "markers": [
                {"key": "apob", "id": "apob", "value": 72},
                {"id": "ferritin", "value": 90},
            ],
        }
        extra = {
            "markers": [
                {"key": "apob_dup", "id": "Apolipoprotein B", "value": 99},
                {"key": "glucose", "id": "glucose", "value": 85},
            ],
        }
        merged = union_markers(base, extra)
        self.assertIsInstance(merged["markers"], dict)
        self.assertEqual(merged["markers"]["apob"]["value"], 72)
        self.assertEqual(merged["markers"]["1"]["value"], 90)
        self.assertEqual(merged["markers"]["glucose"]["value"], 85)
        self.assertNotIn("apob_dup", merged["markers"])
        self.assertEqual(merged["marker_order"], ["apob", "1", "glucose"])

    def test_legacy_scalar_markers_preserved_and_deduped_by_key(self) -> None:
        base = {"markers": {"apob": 78}}
        extra = {
            "markers": {
                "apolipoprotein_b": {"id": "apob", "value": 100},
                "ferritin": 105,
            }
        }
        merged = union_markers(base, extra)
        self.assertEqual(merged["markers"]["apob"], 78)
        self.assertEqual(merged["markers"]["ferritin"], 105)
        self.assertNotIn("apolipoprotein_b", merged["markers"])

    def test_backfills_blank_metadata_fields_without_overwriting_existing(self) -> None:
        base = {
            "panel_id": "BASE-PID",
            "order_id": "   ",
            "draw_time": "",
            "reported": "2026-08-03",
            "collected": "",
            "markers": {},
        }
        extra = {
            "panel_id": "EXTRA-PID",
            "order_id": "ORD-55",
            "draw_time": "07:15",
            "reported": "2026-08-09",
            "collected": "2026-08-01",
            "markers": {},
        }
        merged = union_markers(base, extra)
        self.assertEqual(merged["panel_id"], "BASE-PID")
        self.assertEqual(merged["order_id"], "ORD-55")
        self.assertEqual(merged["draw_time"], "07:15")
        self.assertEqual(merged["reported"], "2026-08-03")
        self.assertEqual(merged["collected"], "2026-08-01")

    def test_fasting_backfill_respects_false_vs_none(self) -> None:
        # None on base accepts False from extra.
        merged_from_none = union_markers(
            {"fasting": None, "markers": {}},
            {"fasting": False, "markers": {}},
        )
        self.assertIs(merged_from_none["fasting"], False)

        # False on base is NOT overwritten by True from extra.
        merged_keep_false = union_markers(
            {"fasting": False, "markers": {}},
            {"fasting": True, "markers": {}},
        )
        self.assertIs(merged_keep_false["fasting"], False)

    def test_context_merge_base_wins_and_falls_back_for_draw_time_and_fasting(self) -> None:
        base = {
            "context": {"note": "base-note"},
            "markers": {},
        }
        extra = {
            "context": {
                "note": "extra-note",
                "draw_time": "08:00",
                "fasted": True,
                "posture": "seated",
            },
            "markers": {},
        }
        merged = union_markers(base, extra)
        self.assertEqual(
            merged["context"],
            {
                "note": "base-note",
                "draw_time": "08:00",
                "fasted": True,
                "posture": "seated",
            },
        )
        self.assertEqual(merged["draw_time"], "08:00")
        self.assertIs(merged["fasting"], True)

        # Explicit fasting=False on base is not overridden by context.fasted=True.
        merged_false = union_markers(
            {"fasting": False, "draw_time": "06:30", "markers": {}},
            {"context": {"draw_time": "09:00", "fasted": True}, "markers": {}},
        )
        self.assertIs(merged_false["fasting"], False)
        self.assertEqual(merged_false["draw_time"], "06:30")

        # context.fasted=False maps to fasting=False when base fasting is None.
        merged_ctx_false = union_markers(
            {"markers": {}},
            {"context": {"fasted": False}, "markers": {}},
        )
        self.assertIs(merged_ctx_false["fasting"], False)

    def test_empty_context_not_added(self) -> None:
        merged = union_markers({"markers": {}}, {"markers": {}})
        self.assertNotIn("context", merged)

    def test_does_not_mutate_base_or_extra(self) -> None:
        base = {
            "markers": {"apob": {"id": "apob", "value": 75}},
            "marker_order": ["apob"],
            "context": {"a": 1},
        }
        extra = {
            "markers": {"ferritin": {"id": "ferritin", "value": 100}},
            "marker_order": ["ferritin"],
            "context": {"b": 2},
        }
        base_snap = deepcopy(base)
        extra_snap = deepcopy(extra)

        merged = union_markers(base, extra)
        merged["markers"]["apob"]["value"] = 0
        merged["markers"]["ferritin"]["value"] = 0
        merged["marker_order"].append("extra_key")
        merged["context"]["a"] = 999

        self.assertEqual(base, base_snap)
        self.assertEqual(extra, extra_snap)


class UnionPanelsTests(unittest.TestCase):
    def test_merges_matching_panel_in_place_and_appends_new_panel(self) -> None:
        base = [
            {
                "date": "2026-03-01",
                "lab": "Lab Alpha",
                "markers": {"apob": {"id": "apob", "value": 70}},
            },
            {
                "date": "2026-04-01",
                "lab": "Lab Alpha",
                "markers": {"glucose": {"id": "glucose", "value": 85}},
            },
        ]
        extra = [
            {
                "date": "2026-03-01",
                "lab": "lab alpha",
                "order_id": "ORD-301",
                "markers": {
                    "apob": {"id": "apob", "value": 99},
                    "ferritin": {"id": "ferritin", "value": 115},
                },
            },
            {
                "date": "2026-05-01",
                "lab": "Lab Beta",
                "markers": {"hdl": {"id": "hdl", "value": 62}},
            },
        ]
        out = union_panels(base, extra)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0]["date"], "2026-03-01")
        self.assertEqual(out[0]["order_id"], "ORD-301")
        self.assertEqual(out[0]["markers"]["apob"]["value"], 70)
        self.assertEqual(out[0]["markers"]["ferritin"]["value"], 115)
        self.assertEqual(out[1]["date"], "2026-04-01")
        self.assertEqual(out[2]["date"], "2026-05-01")
        self.assertEqual(out[2]["markers"]["hdl"]["value"], 62)

    def test_merges_duplicate_matching_panels_within_extra(self) -> None:
        extra = [
            {
                "date": "2026-06-01",
                "lab": "Lab Alpha",
                "markers": {"apob": {"id": "apob", "value": 72}},
            },
            {
                "collected": "2026-06-01",
                "date": "2026-06-03",
                "lab": "lab alpha",
                "markers": {
                    "apob": {"id": "apob", "value": 99},
                    "ferritin": {"id": "ferritin", "value": 88},
                },
            },
        ]
        out = union_panels([], extra)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["markers"]["apob"]["value"], 72)
        self.assertEqual(out[0]["markers"]["ferritin"]["value"], 88)

    def test_keeps_distinct_order_ids_on_same_day_separate(self) -> None:
        base = [
            {
                "date": "2026-06-01",
                "lab": "Lab Alpha",
                "order_id": "ORD-1",
                "markers": {"apob": {"id": "apob", "value": 70}},
            }
        ]
        extra = [
            {
                "date": "2026-06-01",
                "lab": "Lab Alpha",
                "order_id": "ORD-2",
                "markers": {"ferritin": {"id": "ferritin", "value": 90}},
            }
        ]
        out = union_panels(base, extra)
        self.assertEqual(len(out), 2)
        self.assertEqual([p["order_id"] for p in out], ["ORD-1", "ORD-2"])

    def test_skips_non_dict_entries_and_handles_empty_or_none_extra(self) -> None:
        base = [
            None,
            "bad",
            {"date": "2026-06-01", "lab": "Lab Alpha", "markers": {}},
        ]
        extra = [
            123,
            None,
            {"date": "2026-06-02", "lab": "Lab Beta", "markers": {}},
        ]
        out = union_panels(base, extra)  # type: ignore[arg-type]
        self.assertEqual([p["date"] for p in out], ["2026-06-01", "2026-06-02"])

        out_none = union_panels(base, None)  # type: ignore[arg-type]
        self.assertEqual([p["date"] for p in out_none], ["2026-06-01"])

    def test_does_not_mutate_input_lists_or_panels(self) -> None:
        base = [
            {
                "date": "2026-06-01",
                "lab": "Lab Alpha",
                "markers": {"apob": {"id": "apob", "value": 70}},
            }
        ]
        extra = [
            {
                "date": "2026-06-01",
                "lab": "Lab Alpha",
                "markers": {"ferritin": {"id": "ferritin", "value": 90}},
            },
            {
                "date": "2026-06-10",
                "lab": "Lab Beta",
                "markers": {"hdl": {"id": "hdl", "value": 58}},
            },
        ]
        base_snap = deepcopy(base)
        extra_snap = deepcopy(extra)

        out = union_panels(base, extra)
        out[0]["markers"]["apob"]["value"] = 0
        out[1]["markers"]["hdl"]["value"] = 0
        out.append({"date": "2026-07-01"})

        self.assertEqual(base, base_snap)
        self.assertEqual(extra, extra_snap)


if __name__ == "__main__":
    unittest.main()
