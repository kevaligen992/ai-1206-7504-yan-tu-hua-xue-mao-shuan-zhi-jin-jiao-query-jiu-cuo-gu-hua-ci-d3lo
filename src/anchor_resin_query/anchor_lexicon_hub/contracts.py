"""Data contracts for curing lexicon publication, canary rollout, rollback, and invalidation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PublishRequest:
    """Payload to publish or canary a new curing lexicon edition with optimistic version lock."""

    edition_id: str
    expected_version: int
    payload: dict[str, Any]
    effective_start_utc: str = "2026-11-01T00:00:00Z"
    effective_end_utc: str = "2027-04-01T00:00:00Z"
    canary_ratio: float = 1.0
    actor: str = "engineer"
    notes: str = ""


@dataclass(frozen=True)
class LexiconSnapshot:
    """Current active and optional canary curing lexicon pointers."""

    latest_version: int
    active_version: int
    active_edition_id: str
    active_config_hash: str
    canary_version: int | None
    canary_edition_id: str | None
    canary_config_hash: str | None
    canary_ratio: float
    degraded_storage: bool = False
    degraded_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "latest_version": self.latest_version,
            "active_version": self.active_version,
            "active_edition_id": self.active_edition_id,
            "active_config_hash": self.active_config_hash,
            "canary_version": self.canary_version,
            "canary_edition_id": self.canary_edition_id,
            "canary_config_hash": self.canary_config_hash,
            "canary_ratio": self.canary_ratio,
            "degraded_storage": self.degraded_storage,
            "degraded_reason": self.degraded_reason,
        }


@dataclass(frozen=True)
class RolloutOutcome:
    """Result of a publish, canary, or rollback operation plus cache invalidation receipts."""

    action: str
    version: int
    edition_id: str
    status: str
    config_hash: str
    invalidated_caches: dict[str, int] = field(default_factory=dict)
    snapshot: LexiconSnapshot | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "version": self.version,
            "edition_id": self.edition_id,
            "status": self.status,
            "config_hash": self.config_hash,
            "invalidated_caches": dict(self.invalidated_caches),
            "snapshot": self.snapshot.to_dict() if self.snapshot else None,
        }
