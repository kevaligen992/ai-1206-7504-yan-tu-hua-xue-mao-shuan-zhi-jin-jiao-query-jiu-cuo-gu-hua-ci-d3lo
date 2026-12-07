"""Unit tests for cure_temp_norm physical sizing, temperature curves, and pullout loads."""

import math
import unittest

from anchor_resin_query.cure_temp_norm import CureTempNormService


class TestCureTempNorm(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CureTempNormService()

    def test_anchor_rod_m8_to_m36_geometry_table(self) -> None:
        m8 = self.service.parse_dimension("M8")
        m16 = self.service.parse_dimension("m16")
        m36 = self.service.parse_dimension("M36")
        self.assertIsNotNone(m8)
        self.assertIsNotNone(m16)
        self.assertIsNotNone(m36)
        assert m8 and m16 and m36
        self.assertEqual((m8.diameter_mm, m8.borehole_d0_mm, m8.recommended_hef_mm), (8, 10, 80))
        self.assertEqual((m16.diameter_mm, m16.borehole_d0_mm, m16.recommended_hef_mm), (16, 18, 125))
        self.assertEqual((m36.diameter_mm, m36.borehole_d0_mm, m36.recommended_hef_mm), (36, 42, 330))
        self.assertAlmostEqual(m16.bond_area_mm2, math.pi * 16 * 125, places=4)

    def test_rebar_diameter_and_unsupported_diameter_flags(self) -> None:
        rebar = self.service.parse_dimension("HRB400-25")
        weird = self.service.parse_dimension("M99")
        self.assertIsNotNone(rebar)
        self.assertIsNotNone(weird)
        assert rebar and weird
        self.assertEqual(rebar.kind, "rebar")
        self.assertEqual(rebar.diameter_mm, 25)
        self.assertEqual(rebar.status, "OK")
        self.assertEqual(weird.status, "UNSUPPORTED_ANCHOR_DIAMETER")

    def test_temperature_parsing_celsius_fahrenheit_and_out_of_range(self) -> None:
        t1, s1 = self.service.parse_temperature_c("零下8度")
        t2, s2 = self.service.parse_temperature_c("32°F")
        t3, s3 = self.service.parse_temperature_c("-25°C")
        self.assertEqual((t1, s1), (-8.0, "OK"))
        self.assertAlmostEqual(t2 or 0.0, 0.0, places=5)
        self.assertEqual(s2, "OK")
        self.assertEqual((t3, s3), (-25.0, "TEMP_OUT_OF_RANGE"))

    def test_cure_curve_interpolation_at_intermediate_low_temperature(self) -> None:
        # Halfway between -5C (gel=25, cure=150) and 0C (gel=18, cure=90) -> -2.5C
        est = self.service.estimate_cure_window("VINYL_ESTER", -2.5)
        self.assertEqual(est.status, "OK")
        self.assertAlmostEqual(est.gel_minutes, 21.5, places=4)
        self.assertAlmostEqual(est.full_cure_minutes, 120.0, places=4)

    def test_pullout_unit_conversions_and_baseline_exceed_flag(self) -> None:
        m16 = self.service.parse_dimension("M16")
        p_kn = self.service.normalize_pullout("28kN", m16)
        p_tf = self.service.normalize_pullout("5tf", m16)
        p_mpa = self.service.normalize_pullout("10MPa", m16)
        assert p_kn and p_tf and p_mpa
        self.assertFalse(p_kn.exceeds_baseline)
        self.assertAlmostEqual(p_tf.pullout_kn, 49.03325, places=4)
        self.assertTrue(p_tf.exceeds_baseline)
        self.assertEqual(p_tf.status, "EXCEEDS_C30_BASELINE")
        self.assertAlmostEqual(p_mpa.required_bond_mpa, 10.0, places=4)

    def test_normalize_tokens_end_to_end_with_missing_temp(self) -> None:
        spec = self.service.normalize_tokens(["M20", "大红管", "75kN"])
        self.assertIsNotNone(spec.dimension)
        self.assertIsNone(spec.temperature_c)
        self.assertEqual(spec.temperature_status, "MISSING_TEMPERATURE")
        self.assertIn("EXCEEDS_C30_BASELINE", spec.warnings)
        self.assertIn("VINYL_ESTER", spec.cure_estimates)


if __name__ == "__main__":
    unittest.main()
