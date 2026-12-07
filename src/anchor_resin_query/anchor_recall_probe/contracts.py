"""Data contracts for offline MRR, NDCG@k, Recall@k, and safe empty/negative bucket handling."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EvalStatus(str, Enum):
    """Explicit evaluation status codes preventing silent 0/0 or inflated negative-bucket scores."""

    OK = "OK"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"
    EMPTY_BATCH = "EMPTY_BATCH"


@dataclass(frozen=True)
class EvalCase:
    """Single offline query evaluation input."""

    query_id: str
    ranked_ids: tuple[str, ...]
    relevant_ids: frozenset[str]
    predicted_probs: tuple[float, ...] = field(default_factory=tuple)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "EvalCase":
        return cls(
            query_id=str(raw["query_id"]),
            ranked_ids=tuple(str(x) for x in raw.get("ranked_ids") or ()),
            relevant_ids=frozenset(str(x) for x in raw.get("relevant_ids") or ()),
            predicted_probs=tuple(float(x) for x in raw.get("predicted_probs") or ()),
        )


@dataclass(frozen=True)
class QueryEvalMetric:
    """Per-query ranking metric breakdown with explicit edge-case status."""

    query_id: str
    status: EvalStatus
    mrr: float
    ndcg_at_k: float
    recall_at_k: float
    hit_count: int
    k: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "status": self.status.value,
            "mrr": round(self.mrr, 6),
            "ndcg_at_k": round(self.ndcg_at_k, 6),
            "recall_at_k": round(self.recall_at_k, 6),
            "hit_count": self.hit_count,
            "k": self.k,
        }


@dataclass(frozen=True)
class ProbeBatchReport:
    """Aggregated offline probe report separating scorable queries from empty/negative cases."""

    k: int
    bucket_status: EvalStatus
    total_queries: int
    scorable_queries: int
    empty_relevant_count: int
    empty_prediction_count: int
    mean_mrr: float
    mean_ndcg_at_k: float
    mean_recall_at_k: float
    micro_recall_at_k: float
    pr_auc: float | None
    per_query: tuple[QueryEvalMetric, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "k": self.k,
            "bucket_status": self.bucket_status.value,
            "total_queries": self.total_queries,
            "scorable_queries": self.scorable_queries,
            "empty_relevant_count": self.empty_relevant_count,
            "empty_prediction_count": self.empty_prediction_count,
            "mean_mrr": round(self.mean_mrr, 6),
            "mean_ndcg_at_k": round(self.mean_ndcg_at_k, 6),
            "mean_recall_at_k": round(self.mean_recall_at_k, 6),
            "micro_recall_at_k": round(self.micro_recall_at_k, 6),
            "pr_auc": round(self.pr_auc, 6) if self.pr_auc is not None else None,
            "per_query": [q.to_dict() for q in self.per_query],
        }
