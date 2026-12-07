"""Unit tests for resin_rank_cal numerical stability, temperature scaling, and OOD rejection."""

import math
import unittest

from anchor_resin_query.resin_rank_cal import (
    ResinRankCalService,
    compute_ece,
    decimal_logsumexp,
    decimal_softmax,
    helmholtz_free_energy,
    shifted_logsumexp,
    shifted_softmax,
)


class TestResinRankCal(unittest.TestCase):
    def test_shifted_logsumexp_softmax_extreme_500_matches_decimal(self) -> None:
        extreme_pos = [500.0, 498.5, -500.0, 120.0]
        extreme_neg = [-500.0, -501.2, -503.0, -505.0]

        for vec in (extreme_pos, extreme_neg):
            lse_flt = shifted_logsumexp(vec)
            lse_dec = float(decimal_logsumexp(vec))
            self.assertTrue(math.isfinite(lse_flt))
            self.assertLess(abs(lse_flt - lse_dec), 1e-9)

            probs_flt = shifted_softmax(vec, temperature=1.35)
            probs_dec = decimal_softmax(vec, temperature=1.35)
            self.assertAlmostEqual(sum(probs_flt), 1.0, places=12)
            for pf, pd in zip(probs_flt, probs_dec):
                self.assertTrue(math.isfinite(pf))
                self.assertLess(abs(pf - pd), 1e-9)

    def test_naive_unshifted_exp_overflows_on_extreme_counterexample(self) -> None:
        with self.assertRaises(OverflowError):
            _ = math.exp(800.0)
        with self.assertRaises(ZeroDivisionError):
            exps = [math.exp(x) for x in (-800.0, -801.0)]
            _ = [e / sum(exps) for e in exps]
        # Shifted softmax handles both ±500 and ±800 cleanly
        probs = shifted_softmax([800.0, 799.0, -800.0])
        self.assertGreater(probs[0], probs[1])
        self.assertEqual(probs[2], 0.0)

    def test_temperature_scaling_reduces_ece_and_free_energy_rejects_ood(self) -> None:
        # Overconfident validation logits: model has ~67% accuracy but ~89% raw confidence at T=1.0
        val_logits = [
            [2.6, 0.4, -1.5, -2.0],
            [2.5, 0.3, -1.5, -2.0],
            [2.4, 0.3, -1.5, -2.0],
            [2.5, 0.4, -1.5, -2.0],
            [2.3, 0.3, -1.5, -2.0],
            [2.4, 0.4, -1.5, -2.0],
        ]
        val_labels = [0, 0, 1, 0, 1, 0]

        cal = ResinRankCalService(temperature=1.0, energy_threshold=-1.25, min_confidence=0.42)
        report = cal.fit_temperature(val_logits, val_labels)
        self.assertGreater(report.temperature, 1.0)
        self.assertLess(report.calibrated_ece, report.uncalibrated_ece)
        self.assertTrue(report.ece_improved)

        in_dist = cal.score_and_calibrate([6.8, 3.0, 0.5, -2.0])
        self.assertFalse(in_dist.ood_verdict.is_ood)
        self.assertEqual(in_dist.ood_verdict.status, "IN_DISTRIBUTION")

        ood_out = cal.score_and_calibrate([-4.5, -4.8, -5.2, -5.9])
        self.assertTrue(ood_out.ood_verdict.is_ood)
        self.assertEqual(ood_out.ood_verdict.status, "OOD_ENERGY_REJECTED")
        self.assertGreater(ood_out.ood_verdict.free_energy, cal.energy_threshold)

    def test_helmholtz_free_energy_monotone_with_logit_scale(self) -> None:
        f_high = helmholtz_free_energy([6.0, 4.0, 1.0], temperature=1.35)
        f_low = helmholtz_free_energy([-4.0, -5.0, -6.0], temperature=1.35)
        self.assertLess(f_high, f_low)

    def test_low_confidence_flat_logits_triggers_ood_low_confidence(self) -> None:
        cal = ResinRankCalService(temperature=1.0, energy_threshold=10.0, min_confidence=0.45)
        out = cal.score_and_calibrate([0.1, 0.05, 0.0, -0.05])
        self.assertTrue(out.ood_verdict.is_ood)
        self.assertEqual(out.ood_verdict.status, "OOD_LOW_CONFIDENCE")

    def test_invalid_logits_and_temperature_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            shifted_logsumexp([])
        with self.assertRaises(ValueError):
            shifted_softmax([1.0, float("nan")])
        with self.assertRaises(ValueError):
            shifted_softmax([1.0, 2.0], temperature=0.0)
        with self.assertRaises(ValueError):
            compute_ece([], [])


if __name__ == "__main__":
    unittest.main()
