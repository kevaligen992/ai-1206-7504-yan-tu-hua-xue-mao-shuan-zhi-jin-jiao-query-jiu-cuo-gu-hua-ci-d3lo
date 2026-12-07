"""Unit tests for wetbore_compat_gate borehole safety rules and UTC half-open windows."""

import unittest

from anchor_resin_query.wetbore_compat_gate import (
    BoreholeCondition,
    WetboreCompatGateService,
)


class TestWetboreCompatGate(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = WetboreCompatGateService(config_hash="cfg-gate-v1")

    def test_utc_half_open_windows_and_overlap_detection(self) -> None:
        # Adjacent windows [Oct 1, Nov 1) and [Nov 1, Apr 1) in +08:00 and Z must NOT overlap.
        w1 = self.gate.build_window("ed-oct", "2026-10-01T00:00:00+08:00", "2026-11-01T00:00:00+08:00")
        w2 = self.gate.build_window("ed-nov", "2026-10-31T16:00:00Z", "2027-04-01T00:00:00Z")
        self.assertEqual(self.gate.detect_window_overlaps([w1, w2]), [])

        # Boundary instant 2026-10-31T16:00:00Z belongs exclusively to w2, not w1.
        self.assertFalse(w1.contains(w2.start_epoch))
        self.assertTrue(w2.contains(w2.start_epoch))

        # Overlapping revision window must be detected with exact overlap seconds.
        w3 = self.gate.build_window("ed-overlap", "2026-12-01T00:00:00Z", "2026-12-10T00:00:00Z")
        conflicts = self.gate.detect_window_overlaps([w2, w3])
        self.assertEqual(len(conflicts), 1)
        self.assertAlmostEqual(conflicts[0].overlap_seconds, 9 * 86400.0, places=2)

    def test_flooded_borehole_blocks_epoxy_and_recommends_vinyl_ester(self) -> None:
        decision = self.gate.evaluate(
            "EPOXY_HYBRID",
            BoreholeCondition(
                borehole_state="flooded",
                orientation="horizontal",
                temperature_c=5.0,
                required_bond_mpa=18.0,
                query_timestamp="2026-12-05T08:00:00+08:00",
            ),
        )
        self.assertFalse(decision.allowed)
        self.assertIn("FLOODED_HOLE_BLOCKED", decision.reason_codes)
        self.assertEqual(decision.recommended_fallback, "VINYL_ESTER")

    def test_polyester_blocked_for_wet_overhead_and_structural_demands(self) -> None:
        decision = self.gate.evaluate(
            "UNSATURATED_POLYESTER",
            BoreholeCondition(
                borehole_state="wet",
                orientation="overhead",
                temperature_c=0.0,
                required_bond_mpa=20.0,
                structural_required=True,
                query_timestamp="2026-12-05T08:00:00Z",
            ),
        )
        self.assertFalse(decision.allowed)
        self.assertIn("WET_BORE_BLOCKED", decision.reason_codes)
        self.assertIn("OVERHEAD_DRIP_BLOCKED", decision.reason_codes)
        self.assertIn("LOW_TEMP_CURE_EXCEEDED", decision.reason_codes)
        self.assertIn("NON_STRUCTURAL_RESIN_BLOCKED", decision.reason_codes)
        self.assertIn("INSUFFICIENT_BOND_STRENGTH", decision.reason_codes)

    def test_vinyl_ester_passes_flooded_cold_overhead_borehole(self) -> None:
        decision = self.gate.evaluate(
            "VINYL_ESTER",
            BoreholeCondition(
                borehole_state="flooded",
                orientation="overhead",
                temperature_c=-8.0,
                required_bond_mpa=21.0,
                structural_required=True,
                query_timestamp="2026-12-05T08:00:00Z",
            ),
        )
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reason_codes, ("COMPATIBLE",))
        self.assertEqual(decision.window_status, "ACTIVE")

    def test_expired_window_endpoint_excluded(self) -> None:
        decision = self.gate.evaluate(
            "VINYL_ESTER",
            BoreholeCondition(
                borehole_state="dry",
                orientation="downward",
                temperature_c=20.0,
                query_timestamp="2027-04-01T00:00:00Z",  # exact end_epoch -> excluded
            ),
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.window_status, "EXPIRED_WINDOW")
        self.assertIn("EXPIRED_WINDOW", decision.reason_codes)

    def test_cache_hit_and_invalidation_on_policy_reload(self) -> None:
        cond = BoreholeCondition(borehole_state="wet", orientation="downward", temperature_c=10.0)
        d1 = self.gate.evaluate("VINYL_ESTER", cond)
        self.assertFalse(d1.cache_hit)
        d2 = self.gate.evaluate("VINYL_ESTER", cond)
        self.assertTrue(d2.cache_hit)
        self.gate.invalidate_cache("cfg-gate-v2")
        d3 = self.gate.evaluate("VINYL_ESTER", cond)
        self.assertFalse(d3.cache_hit)
        self.assertEqual(d3.config_hash, "cfg-gate-v2")


if __name__ == "__main__":
    unittest.main()
