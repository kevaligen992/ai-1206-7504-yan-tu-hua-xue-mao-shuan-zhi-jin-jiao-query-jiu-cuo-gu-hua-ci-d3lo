"""Unit tests for anchor_recall_probe MRR, NDCG@k, Recall@k, and empty/negative guards."""

import math
import unittest

from anchor_resin_query.anchor_recall_probe import (
    AnchorRecallProbeService,
    EvalCase,
    EvalStatus,
)


class TestAnchorRecallProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = AnchorRecallProbeService()

    def test_mrr_ndcg_recall_exact_math(self) -> None:
        case = EvalCase(
            query_id="E1",
            ranked_ids=("D2", "D1", "D3"),
            relevant_ids=frozenset({"D1", "D3"}),
            predicted_probs=(0.6, 0.3, 0.1),
        )
        m = self.probe.evaluate_case(case, k=3)
        self.assertEqual(m.status, EvalStatus.OK)
        self.assertAlmostEqual(m.mrr, 0.5, places=6)
        self.assertAlmostEqual(m.recall_at_k, 1.0, places=6)
        dcg = 1.0 / math.log2(3) + 1.0 / math.log2(4)
        idcg = 1.0 / math.log2(2) + 1.0 / math.log2(3)
        self.assertAlmostEqual(m.ndcg_at_k, dcg / idcg, places=6)

    def test_empty_relevant_set_returns_safe_status_no_zero_division(self) -> None:
        case = EvalCase(query_id="E-EMPTY-REL", ranked_ids=("D1", "D2"), relevant_ids=frozenset())
        m = self.probe.evaluate_case(case, k=3)
        self.assertEqual(m.status, EvalStatus.EMPTY_RELEVANT_SET)
        self.assertEqual(m.mrr, 0.0)
        self.assertEqual(m.ndcg_at_k, 0.0)
        self.assertEqual(m.recall_at_k, 0.0)

    def test_empty_predictions_returns_safe_status(self) -> None:
        case = EvalCase(query_id="E-EMPTY-PRED", ranked_ids=(), relevant_ids=frozenset({"D1"}))
        m = self.probe.evaluate_case(case, k=3)
        self.assertEqual(m.status, EvalStatus.EMPTY_PREDICTIONS)
        self.assertEqual(m.mrr, 0.0)
        self.assertEqual(m.recall_at_k, 0.0)

    def test_all_negative_bucket_status_and_null_pr_auc(self) -> None:
        cases = [
            EvalCase("N1", ("D1", "D2"), frozenset(), (0.9, 0.1)),
            EvalCase("N2", ("D3",), frozenset(), (0.8,)),
        ]
        rep = self.probe.evaluate_batch(cases, k=3)
        self.assertEqual(rep.bucket_status, EvalStatus.ALL_NEGATIVE_BUCKET)
        self.assertEqual(rep.scorable_queries, 0)
        self.assertEqual(rep.empty_relevant_count, 2)
        self.assertIsNone(rep.pr_auc)
        self.assertEqual(rep.mean_ndcg_at_k, 0.0)

    def test_mixed_batch_excludes_empty_relevant_from_denominator_and_computes_pr_auc(self) -> None:
        cases = [
            EvalCase("Q1", ("D1", "D2"), frozenset({"D1"}), (0.9, 0.1)),
            EvalCase("Q2", ("D2", "D1"), frozenset({"D1"}), (0.55, 0.45)),
            EvalCase("Q3", ("D1",), frozenset(), (0.7,)),
        ]
        rep = self.probe.evaluate_batch(cases, k=2)
        self.assertEqual(rep.bucket_status, EvalStatus.OK)
        self.assertEqual(rep.total_queries, 3)
        self.assertEqual(rep.scorable_queries, 2)
        self.assertEqual(rep.empty_relevant_count, 1)
        self.assertAlmostEqual(rep.mean_mrr, 0.75, places=6)
        self.assertIsNotNone(rep.pr_auc)
        assert rep.pr_auc is not None
        self.assertGreater(rep.pr_auc, 0.5)

    def test_empty_batch_and_invalid_k_handling(self) -> None:
        rep = self.probe.evaluate_batch([], k=3)
        self.assertEqual(rep.bucket_status, EvalStatus.EMPTY_BATCH)
        self.assertEqual(rep.total_queries, 0)
        with self.assertRaises(ValueError):
            self.probe.evaluate_batch([], k=0)


if __name__ == "__main__":
    unittest.main()
