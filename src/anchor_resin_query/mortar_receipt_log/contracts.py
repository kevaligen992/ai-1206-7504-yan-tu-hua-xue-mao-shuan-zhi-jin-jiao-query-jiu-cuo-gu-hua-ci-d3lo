"""Data contracts for SHA-256 hash-chained rewrite receipts and atomic JSON export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


GENESIS_HASH: str = "0" * 64


@dataclass(frozen=True)
class ReceiptEntry:
    """Single tamper-evident audit receipt entry linked to predecessor hash."""

    seq: int
    prev_hash: str
    receipt_hash: str
    config_hash: str
    query_id: str
    normalized_query: str
    selected_chemistry: str
    compat_allowed: bool
    reason_codes: tuple[str, ...]
    ood_rejected: bool
    blocked_downgrades: int
    timestamp_utc: str

    def body_dict(self) -> dict[str, Any]:
        """Return canonical body fields covered by receipt_hash."""
        return {
            "seq": self.seq,
            "prev_hash": self.prev_hash,
            "config_hash": self.config_hash,
            "query_id": self.query_id,
            "normalized_query": self.normalized_query,
            "selected_chemistry": self.selected_chemistry,
            "compat_allowed": self.compat_allowed,
            "reason_codes": list(self.reason_codes),
            "ood_rejected": self.ood_rejected,
            "blocked_downgrades": self.blocked_downgrades,
            "timestamp_utc": self.timestamp_utc,
        }

    def to_dict(self) -> dict[str, Any]:
        data = self.body_dict()
        data["receipt_hash"] = self.receipt_hash
        return data


@dataclass(frozen=True)
class ChainVerification:
    """Integrity verification verdict across the full receipt hash chain."""

    valid: bool
    checked_count: int
    broken_seq: int | None = None
    error_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "checked_count": self.checked_count,
            "broken_seq": self.broken_seq,
            "error_reason": self.error_reason,
        }


@dataclass(frozen=True)
class ReceiptSummary:
    """Cached per-config_hash receipt rollup."""

    config_hash: str
    cache_hit: bool
    total_receipts: int
    allowed_count: int
    blocked_count: int
    ood_count: int
    downgrades_blocked: int
    chemistry_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "total_receipts": self.total_receipts,
            "allowed_count": self.allowed_count,
            "blocked_count": self.blocked_count,
            "ood_count": self.ood_count,
            "downgrades_blocked": self.downgrades_blocked,
            "chemistry_counts": dict(self.chemistry_counts),
        }


@dataclass(frozen=True)
class ExportOutcome:
    """Result of atomic temp-file fsync + os.replace export with safe fallback on unwritable paths."""

    ok: bool
    status: str
    target_path: str
    exported_count: int
    chain_valid: bool
    error_detail: str | None = None
    fallback_payload: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "target_path": self.target_path,
            "exported_count": self.exported_count,
            "chain_valid": self.chain_valid,
            "error_detail": self.error_detail,
            "has_fallback_payload": self.fallback_payload is not None,
        }
