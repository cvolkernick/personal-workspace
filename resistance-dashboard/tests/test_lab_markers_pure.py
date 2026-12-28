"""Pure unit tests for rt_dashboard.lab_markers helpers.

Synthetic standard lab marker names and dicts only — no real lab results or
personal values.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rt_dashboard import biomarkers_config as cfg  # noqa: E402
from rt_dashboard.lab_markers import (  # noqa: E402
    KNOWN_DIGIT_IDS,
    canonical_id,
    canonical_ids_in_text,
    display_name,
    public_marker_id,
    unit_key,
)


class CanonicalIdTests(unittest.TestCase):
    def test_known_canonical_ids_pass_through(self):
        for cid in ("ldl", "apob", "vitamin_b12", "hs_crp", "ldl_apob", "egfr", "hba1c", "free_t3"):
            with self.subTest(cid=cid):
                self.assertEqual(canonical_id(cid), cid)

    def test_display_names_and_aliases_resolve_to_canonical_id(self):
        cases = [
            ("LDL", "ldl"),
            ("LDL-C", "ldl"),
            ("LDL Cholesterol", "ldl"),
            ("LDL Cholesterol Calc", "ldl"),
            ("ApoB", "apob"),
            ("Apolipoprotein B", "apob"),
            ("Apo B", "apob"),
            ("Vitamin B12", "vitamin_b12"),
            ("B12", "vitamin_b12"),
            ("Cobalamin", "vitamin_b12"),
            ("hs-CRP", "hs_crp"),
            ("hs-CRP (High-Sensitivity C-Reactive Protein)", "hs_crp"),
            ("CRP", "hs_crp"),
            ("LDL/ApoB Ratio", "ldl_apob"),
            ("HbA1c", "hba1c"),
            ("A1c", "hba1c"),
            ("Hemoglobin A1c", "hba1c"),
            ("eGFR", "egfr"),
            ("Estimated GFR", "egfr"),
            ("Vitamin D 25-OH", "vitamin_d"),
            ("Vit D", "vitamin_d"),
            ("Cortisol (AM)", "cortisol"),
            ("Morning Cortisol", "cortisol"),
            ("Free T3", "free_t3"),
            ("FT3", "free_t3"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_id(raw), expected)

    def test_legacy_unit_suffixed_ids_resolve_to_canonical_id(self):
        cases = [
            ("ldl_mg_dl", "ldl"),
            ("vitamin_b12_pg_ml", "vitamin_b12"),
            ("ferritin_ng_ml", "ferritin"),
            ("hs_crp_mg_l", "hs_crp"),
            ("tsh_uiu_ml", "tsh"),
            ("hba1c_pct", "hba1c"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_id(raw), expected)

    def test_unknown_names_stay_snake_case(self):
        cases = [
            ("Homocysteine", "homocysteine"),
            ("Free T4", "free_t4"),
            ("Serum Folate-Total", "serum_folate_total"),
            ("Custom Marker / Index", "custom_marker_index"),
            ("homocysteine_umol_l", "homocysteine"),
            ("Lipoprotein (a)", "lipoprotein"),
            ("Beta-\u00b5Globulin", "beta_uglobulin"),
            ("Beta-\u03bcGlobulin", "beta_uglobulin"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_id(raw), expected)

    def test_empty_and_punctuation_only_return_unknown(self):
        for raw in ("", "   ", "---/()", None):
            with self.subTest(raw=raw):
                self.assertEqual(canonical_id(raw), "unknown")


class DisplayNameTests(unittest.TestCase):
    def test_all_configured_markers_return_config_display_name(self):
        for cid, (expected, _aliases) in cfg.MARKERS.items():
            with self.subTest(cid=cid):
                self.assertEqual(display_name(cid), expected)

    def test_aliases_and_stored_ids_resolve_via_canonical_id(self):
        cases = [
            ("LDL", "LDL-C"),
            ("LDL Cholesterol", "LDL-C"),
            ("ldl_mg_dl", "LDL-C"),
            ("Apolipoprotein B", "ApoB"),
            ("cobalamin", "Vitamin B12"),
            ("vitamin_b12_pg_ml", "Vitamin B12"),
            ("a1c", "HbA1c"),
            ("LDL/ApoB Ratio", "LDL/ApoB ratio"),
            ("glucose", "Fasting glucose"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(display_name(raw), expected)

    def test_known_marker_ignores_fallback(self):
        self.assertEqual(display_name("ldl", fallback="Custom LDL"), "LDL-C")
        self.assertEqual(display_name("B12", fallback="Ignored"), "Vitamin B12")

    def test_unknown_marker_uses_explicit_fallback(self):
        self.assertEqual(display_name("free_t4", fallback="Free T4"), "Free T4")
        self.assertEqual(
            display_name("homocysteine", fallback="Homocysteine (Plasma)"),
            "Homocysteine (Plasma)",
        )

    def test_unknown_marker_without_fallback_title_cases_snake_id(self):
        cases = [
            ("free_t4", "Free T4"),
            ("homocysteine", "Homocysteine"),
            ("homocysteine_umol_l", "Homocysteine"),
            ("serum_folate", "Serum Folate"),
            ("custom-marker name", "Custom Marker Name"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(display_name(raw), expected)
                self.assertEqual(display_name(raw, fallback=""), expected)

    def test_empty_marker_fallback_behavior(self):
        self.assertEqual(display_name(""), "Unknown")
        self.assertEqual(display_name("", fallback="Unnamed Marker"), "Unnamed Marker")


class UnitKeyTests(unittest.TestCase):
    def test_micro_sign_and_greek_mu_normalize_to_u(self):
        # \u00b5 is MICRO SIGN; \u03bc is GREEK SMALL LETTER MU.
        self.assertEqual(unit_key("\u00b5IU/mL"), "uiu/ml")
        self.assertEqual(unit_key("\u03bcIU/mL"), "uiu/ml")
        self.assertEqual(unit_key("uIU/mL"), "uiu/ml")
        self.assertEqual(unit_key("\u00b5g/dL"), "ug/dl")
        self.assertEqual(unit_key("\u03bcg/dL"), "ug/dl")
        self.assertEqual(unit_key("\u00b5mol/L"), "umol/l")
        self.assertEqual(unit_key("\u03bcmol/L"), "umol/l")
        self.assertEqual(unit_key("\u00b5g/\u03bcL"), "ug/ul")

    def test_lowercased_and_whitespace_removed(self):
        cases = [
            ("mg/dL", "mg/dl"),
            ("MG/DL", "mg/dl"),
            (" mg / dL ", "mg/dl"),
            ("mL / min / 1.73 m2", "ml/min/1.73m2"),
            ("\tng/\n mL ", "ng/ml"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(unit_key(raw), expected)

    def test_no_unit_conversion_between_systems(self):
        self.assertNotEqual(unit_key("mg/dL"), unit_key("mmol/L"))
        self.assertNotEqual(unit_key("ng/dL"), unit_key("nmol/L"))
        self.assertNotEqual(unit_key("pg/mL"), unit_key("pmol/L"))
        self.assertNotEqual(unit_key("ug/dL"), unit_key("ng/mL"))
        self.assertNotEqual(unit_key("mg/L"), unit_key("mg/dL"))

    def test_empty_whitespace_and_none(self):
        self.assertEqual(unit_key(""), "")
        self.assertEqual(unit_key("   \t\n "), "")
        self.assertEqual(unit_key(None), "")


class CanonicalIdsInTextTests(unittest.TestCase):
    def test_empty_and_non_marker_text(self):
        self.assertEqual(canonical_ids_in_text(""), [])
        self.assertEqual(canonical_ids_in_text("   "), [])
        self.assertEqual(canonical_ids_in_text(None), [])
        self.assertEqual(canonical_ids_in_text("no known biomarkers here"), [])

    def test_single_marker_mentions(self):
        self.assertEqual(canonical_ids_in_text("LDL"), ["ldl"])
        self.assertEqual(canonical_ids_in_text("ApoB"), ["apob"])
        self.assertEqual(canonical_ids_in_text("Vitamin B12"), ["vitamin_b12"])

    def test_order_of_appearance_is_preserved(self):
        self.assertEqual(
            canonical_ids_in_text("Vitamin B12 then ApoB then LDL"),
            ["vitamin_b12", "apob", "ldl"],
        )
        self.assertEqual(
            canonical_ids_in_text("LDL then ApoB then Vitamin B12"),
            ["ldl", "apob", "vitamin_b12"],
        )
        self.assertEqual(
            canonical_ids_in_text("eGFR mL/min LDL/ApoB Ratio"),
            ["egfr", "ldl_apob"],
        )

    def test_each_canonical_id_appears_once_keeping_first_position(self):
        self.assertEqual(
            canonical_ids_in_text("ApoB, LDL, Apolipoprotein B, and LDL Cholesterol"),
            ["apob", "ldl"],
        )
        self.assertEqual(
            canonical_ids_in_text("Vitamin B12 and B12 and cobalamin"),
            ["vitamin_b12"],
        )
        self.assertEqual(
            canonical_ids_in_text("HbA1c, A1c, and Hemoglobin A1c"),
            ["hba1c"],
        )

    def test_word_boundaries_prevent_partial_word_matches(self):
        non_matching = [
            "salt alternating default cobalt",  # contains "alt"
            "fasting last master cast",         # contains "ast"
            "environment ironic",               # contains "iron"
            "check back stack",                 # contains "ck"
            "outgrow phase2 nonhdl ab12c",      # contains "tg", "e2", "hdl", "b12"
        ]
        for text in non_matching:
            with self.subTest(text=text):
                self.assertEqual(canonical_ids_in_text(text), [])

    def test_punctuation_acts_as_word_boundary(self):
        self.assertEqual(canonical_ids_in_text("ALT/AST"), ["alt", "ast"])
        self.assertEqual(
            canonical_ids_in_text("HDL,ApoB;Ferritin"),
            ["hdl", "apob", "ferritin"],
        )

    def test_longest_alias_wins_over_shorter_overlapping_aliases(self):
        cases = [
            ("LDL/ApoB Ratio", ["ldl_apob"]),
            ("LDL ApoB", ["ldl_apob"]),
            ("Free Testosterone", ["free_testosterone"]),
            ("Hemoglobin A1c", ["hba1c"]),
            ("Hgb A1c", ["hba1c"]),
            ("hs-CRP High-Sensitivity C-Reactive Protein", ["hs_crp"]),
            ("Free Testosterone vs Free Testosterone", ["free_testosterone"]),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(canonical_ids_in_text(text), expected)


class PublicMarkerIdTests(unittest.TestCase):
    def test_collapsed_row_with_two_or_more_embedded_ids_joins_with_plus(self):
        self.assertEqual(
            public_marker_id({
                "id": "egfr_99_ldl_apob_1",
                "name": "eGFR 99 mL/min LDL/ApoB Ratio",
            }),
            "egfr+ldl_apob",
        )
        self.assertEqual(
            public_marker_id({"marker_name": "Vitamin B12 and ApoB"}),
            "vitamin_b12+apob",
        )
        self.assertEqual(
            public_marker_id({"name": "HDL", "marker_name": "ApoB"}),
            "hdl+apob",
        )
        self.assertEqual(
            public_marker_id({"name": "Ferritin, ApoB, Vitamin B12"}),
            "ferritin+apob+vitamin_b12",
        )

    def test_known_ids_and_aliases_pass_through(self):
        cases = [
            ({"id": "ldl"}, "ldl"),
            ({"id": "LDL-C"}, "ldl"),
            ({"id": "ldl_mg_dl"}, "ldl"),
            ({"marker": "ApoB"}, "apob"),
            ({"name": "Vitamin B12"}, "vitamin_b12"),
            ({"marker_name": "HbA1c"}, "hba1c"),
        ]
        for marker, expected in cases:
            with self.subTest(marker=marker):
                self.assertEqual(public_marker_id(marker), expected)

    def test_known_digit_ids_pass_through_even_outside_markers_config(self):
        self.assertIn("free_t4", KNOWN_DIGIT_IDS)
        self.assertNotIn("free_t4", cfg.MARKERS)
        self.assertEqual(public_marker_id({"id": "free_t4"}), "free_t4")
        self.assertEqual(public_marker_id({"name": "Free T4"}), "free_t4")
        for kid in KNOWN_DIGIT_IDS:
            with self.subTest(kid=kid):
                self.assertEqual(public_marker_id({"id": kid}), kid)

    def test_field_precedence_id_then_marker_then_name(self):
        self.assertEqual(
            public_marker_id({"id": "apob", "marker": "ldl", "name": "Ferritin"}),
            "apob",
        )
        self.assertEqual(
            public_marker_id({"marker": "ldl", "name": "Ferritin"}),
            "ldl",
        )
        self.assertEqual(
            public_marker_id({"id": "", "marker": "apob", "name": "Ferritin"}),
            "apob",
        )
        self.assertEqual(
            public_marker_id({"id": "", "marker": "", "name": "Vitamin B12"}),
            "vitamin_b12",
        )

    def test_unknown_ids_without_digits_pass_through_as_snake_case(self):
        self.assertEqual(public_marker_id({"id": "homocysteine"}), "homocysteine")
        self.assertEqual(public_marker_id({"name": "Serum Folate"}), "serum_folate")

    def test_unknown_ids_with_digits_redact_to_single_embedded_id_or_collapsed(self):
        # Single embedded known marker id in name/marker_name is preserved.
        self.assertEqual(
            public_marker_id({"id": "apob_99_mg_dl", "name": "ApoB"}),
            "apob",
        )
        self.assertEqual(
            public_marker_id({"id": "row_12345", "marker_name": "Vitamin B12 panel"}),
            "vitamin_b12",
        )
        self.assertEqual(
            public_marker_id({"name": "LDL 999 mg/dL"}),
            "ldl",
        )
        # No embedded known marker id -> redacted to "collapsed".
        for marker in (
            {"id": "row_12345"},
            {"id": "unknown_marker_42", "name": "Unknown Marker 42"},
            {"name": "Mystery Panel 100"},
            {"marker": "panel_2026_01"},
        ):
            with self.subTest(marker=marker):
                self.assertEqual(public_marker_id(marker), "collapsed")

    def test_empty_inputs_return_unknown(self):
        for marker in (
            {},
            None,
            {"id": "", "name": "", "marker": "", "marker_name": ""},
            {"id": "   ", "name": "  "},
        ):
            with self.subTest(marker=marker):
                self.assertEqual(public_marker_id(marker), "unknown")


if __name__ == "__main__":
    unittest.main()
