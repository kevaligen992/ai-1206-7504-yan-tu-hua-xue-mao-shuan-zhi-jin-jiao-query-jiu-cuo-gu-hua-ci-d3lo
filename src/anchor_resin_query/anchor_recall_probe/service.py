"""Offline MRR, NDCG@k, Recall@k, and PR-AUC evaluator with zero-division and negative-bucket guards."""

from __future__ import annotations

import math
from typing import Iterable, Sequence

from anchor_resin_query.anchor_recall_probe.contracts import (
    EvalCase,
    EvalStatus,
    ProbeBatchReport,
    QueryEvalMetric,
)


def _compute_dcg(gains: Sequence[int]) -> float:
    total = 0.0
    for idx, g in enumerate(gains):
        if g > 0:
            total += g / math.log2(idx + 2)
    return total


def _compute_pr_auc(scored_pairs: list[tuple[float, int]]) -> float | None:
    """Compute step-interpolated PR-AUC across candidate scores; None if no positives exist."""
    total_positives = sum(label for _, label in scored_pairs)
    if total_positives == 0 or not scored_pairs:
        return None
    ordered = sorted(scored_pairs, key=lambda pair: pair[0], reverse=True)
    tp = 0
    fp = 0
    prev_recall = 0.0
    auc = 0.0
    for _score, label in ordered:
        if label == 1:
            tp += 1
        else:
            fp += 1
        precision = tp / (tp + fp)
        recall = tp / total_positives
        auc += (recall - prev_recall) * precision
        prev_recall = recall
    return auc


class AnchorRecallProbeService:
    """Computes offline search quality metrics without dividing by zero on empty sets."""

    def evaluate_case(self, case: EvalCase, k: int = 5) -> QueryEvalMetric:
        """Evaluate MRR, NDCG@k, and Recall@k for a single query with explicit status."""
        if k <= 0:
            raise ValueError(f"k must be positive, got {k}")
        if not case.relevant_ids:
            return QueryEvalMetric(
                query_id=case.query_id,
                status=EvalStatus.EMPTY_RELEVANT_SET,
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                hit_count=0,
                k=k,
            )
        if not case.ranked_ids:
            return QueryEvalMetric(
                query_id=case.query_id,
                status=EvalStatus.EMPTY_PREDICTIONS,
                mrr=0.0,
                ndcg_at_k=0.0,
                recall_at_k=0.0,
                hit_count=0,
                k=k,
            )

        # Deduplicate ranked predictions preserving top rank order.
        dedup_ranked: list[str] = []
        seen: set[str] = set()
        for item in case.ranked_ids:
            if item not in seen:
                seen.add(item)
                dedup_ranked.append(item)

        top_k = dedup_ranked[:k]
        mrr = 0.0
        for rank_idx, doc_id in enumerate(dedup_ranked, start=1):
            if doc_id in case.relevant_ids:
                mrr = 1.0 / rank_idx
                break

        gains = [1 if doc_id in case.relevant_ids else 0 for doc_id in top_k]
        hit_count = sum(gains)
        dcg = _compute_dcg(gains)
        ideal_ones = min(len(case.relevant_ids), k)
        idcg = _compute_dcg([1] * ideal_ones)
        ndcg = (dcg / idcg) if idcg > 0.0 else 0.0
        recall = hit_count / len(case.relevant_ids)

        return QueryEvalMetric(
            query_id=case.query_id,
            status=EvalStatus.OK,
            mrr=mrr,
            ndcg_at_k=ndcg,
            recall_at_k=recall,
            hit_count=hit_count,
            k=k,
        )

    def evaluate_batch(self, cases: Iterable[EvalCase], k: int = 5) -> ProbeBatchReport:
        """Evaluate a batch of queries and isolate empty/all-negative edge buckets safely."""
        if k <= 0:
            raise ValueError(f"k must be positive, got {k}")
        case_list = list(cases)
        if not case_list:
            return ProbeBatchReport(
                k=k,
                bucket_status=EvalStatus.EMPTY_BATCH,
                total_queries=0,
                scorable_queries=0,
                empty_relevant_count=0,
                empty_prediction_count=0,
                mean_mrr=0.0,
                mean_ndcg_at_k=0.0,
                mean_recall_at_k=0.0,
                micro_recall_at_k=0.0,
                pr_auc=None,
                per_query=(),
            )

        per_query: list[QueryEvalMetric] = []
        empty_rel = 0
        empty_pred = 0
        scorable_metrics: list[QueryEvalMetric] = []
        micro_hits = 0
        micro_rel_total = 0
        pr_pairs: list[tuple[float, int]] = []

        for case in case_list:
            metric = self.evaluate_case(case, k=k)
            per_query.append(metric)
            if metric.status == EvalStatus.EMPTY_RELEVANT_SET:
                empty_rel += 1
            elif metric.status == EvalStatus.EMPTY_PREDICTIONS:
                empty_pred += 1
                scorable_metrics.append(metric)
                micro_rel_total += len(case.relevant_ids)
            else:
                scorable_metrics.append(metric)
                micro_hits += metric.hit_count
                micro_rel_total += len(case.relevant_ids)

            if case.predicted_probs and len(case.predicted_probs) == len(case.ranked_ids):
                for doc_id, prob in zip(case.ranked_ids, case.predicted_probs):
                    pr_pairs.append((prob, 1 if doc_id in case.relevant_ids else 0))

        if empty_rel == len(case_list):
            return ProbeBatchReport(
                k=k,
                bucket_status=EvalStatus.ALL_NEGATIVE_BUCKET,
                total_queries=len(case_list),
                scorable_queries=0,
                empty_relevant_count=empty_rel,
                empty_prediction_count=empty_pred,
                mean_mrr=0.0,
                mean_ndcg_at_k=0.0,
                mean_recall_at_k=0.0,
                micro_recall_at_k=0.0,
                pr_auc=None,
                per_query=tuple(per_query),
            )

        denom = len(scorable_metrics)
        mean_mrr = sum(m.mrr for m in scorable_metrics) / denom if denom else 0.0
        mean_ndcg = sum(m.ndcg_at_k for m in scorable_metrics) / denom if denom else 0.0
        mean_recall = sum(m.recall_at_k for m in scorable_metrics) / denom if denom else 0.0
        micro_recall = (micro_hits / micro_rel_total) if micro_rel_total > 0 else 0.0
        pr_auc = _compute_pr_auc(pr_pairs)

        return ProbeBatchReport(
            k=k,
            bucket_status=EvalStatus.OK,
            total_queries=len(case_list),
            scorable_queries=denom,
            empty_relevant_count=empty_rel,
            empty_prediction_count=empty_pred,
            mean_mrr=mean_mrr,
            mean_ndcg_at_k=mean_ndcg,
            mean_recall_at_k=mean_recall,
            micro_recall_at_k=micro_recall,
            pr_auc=pr_auc,
            per_query=tuple(per_query),
        )
