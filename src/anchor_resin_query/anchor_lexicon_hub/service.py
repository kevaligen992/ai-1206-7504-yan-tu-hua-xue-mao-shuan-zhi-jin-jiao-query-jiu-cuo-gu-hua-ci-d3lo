"""Curing lexicon hub managing SQLite WAL optimistic commits and downstream cache invalidation."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable

from anchor_resin_query.anchor_lexicon_hub.contracts import (
    LexiconSnapshot,
    PublishRequest,
    RolloutOutcome,
)
from anchor_resin_query.lexicon_sqlite import EditionRow, LexiconSQLiteStore
from anchor_resin_query.mortar_alias_tree.service import MortarAliasTreeService
from anchor_resin_query.mortar_receipt_log.service import MortarReceiptLogService
from anchor_resin_query.wetbore_compat_gate.service import WetboreCompatGateService


class AnchorLexiconHubService:
    """Coordinates versioned lexicon rollout and propagates config_hash invalidation downstream."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        alias_tree: MortarAliasTreeService | None = None,
        compat_gate: WetboreCompatGateService | None = None,
        receipt_log: MortarReceiptLogService | None = None,
        allow_storage_fallback: bool = True,
    ) -> None:
        if allow_storage_fallback:
            self.store = LexiconSQLiteStore.open_with_fallback(db_path)
        else:
            self.store = LexiconSQLiteStore(db_path)
        self.alias_tree = alias_tree
        self.compat_gate = compat_gate
        self.receipt_log = receipt_log
        self._extra_listeners: dict[str, Callable[[str, dict[str, Any]], int]] = {}

    def attach_downstream(
        self,
        *,
        alias_tree: MortarAliasTreeService | None = None,
        compat_gate: WetboreCompatGateService | None = None,
        receipt_log: MortarReceiptLogService | None = None,
    ) -> None:
        """Attach downstream subpackage services for automatic config_hash invalidation."""
        if alias_tree is not None:
            self.alias_tree = alias_tree
        if compat_gate is not None:
            self.compat_gate = compat_gate
        if receipt_log is not None:
            self.receipt_log = receipt_log

    def register_listener(self, name: str, callback: Callable[[str, dict[str, Any]], int]) -> None:
        """Register an additional cache-invalidation listener."""
        self._extra_listeners[name] = callback

    def ensure_seeded(
        self,
        *,
        edition_id: str,
        payload: dict[str, Any],
        effective_start_utc: str = "2026-11-01T00:00:00Z",
        effective_end_utc: str = "2027-04-01T00:00:00Z",
    ) -> EditionRow:
        """Seed baseline edition v1 if the SQLite lexicon store is empty."""
        state = self.store.current_state()
        if state["active"] is not None:
            active_row: EditionRow = state["active"]
            self._propagate_config_change(active_row)
            return active_row
        row = self.store.commit_edition(
            edition_id=edition_id,
            payload=payload,
            expected_version=0,
            action="publish",
            effective_start_utc=effective_start_utc,
            effective_end_utc=effective_end_utc,
            canary_ratio=1.0,
            actor="seed",
            notes="initial baseline lexicon",
        )
        self._propagate_config_change(row)
        return row

    def _propagate_config_change(self, edition: EditionRow) -> dict[str, int]:
        """Broadcast config_hash change to mortar_alias_tree, wetbore_compat_gate, and mortar_receipt_log."""
        counts: dict[str, int] = {}
        new_hash = edition.config_hash
        if self.alias_tree is not None:
            prior = len(self.alias_tree._cache)
            self.alias_tree.reload_lexicon(edition.payload, new_hash)
            counts["mortar_alias_tree"] = prior
        if self.compat_gate is not None:
            win = self.compat_gate.build_window(
                edition.edition_id,
                edition.effective_start_utc,
                edition.effective_end_utc,
            )
            prior = len(self.compat_gate._cache)
            self.compat_gate.reload_policy(
                rules_payload=edition.payload.get("chemistry_rules"),
                window=win,
                new_config_hash=new_hash,
            )
            counts["wetbore_compat_gate"] = prior
        if self.receipt_log is not None:
            counts["mortar_receipt_log"] = self.receipt_log.invalidate_cache(new_hash)
        for name, cb in self._extra_listeners.items():
            counts[name] = int(cb(new_hash, edition.payload))
        return counts

    def snapshot(self) -> LexiconSnapshot:
        """Return current active & canary lexicon metadata."""
        state = self.store.current_state()
        active: EditionRow | None = state["active"]
        canary: EditionRow | None = state["canary"]
        return LexiconSnapshot(
            latest_version=int(state["latest_version"]),
            active_version=active.version if active else 0,
            active_edition_id=active.edition_id if active else "",
            active_config_hash=active.config_hash if active else "",
            canary_version=canary.version if canary else None,
            canary_edition_id=canary.edition_id if canary else None,
            canary_config_hash=canary.config_hash if canary else None,
            canary_ratio=canary.canary_ratio if canary else 0.0,
            degraded_storage=self.store.degraded_reason is not None,
            degraded_reason=self.store.degraded_reason,
        )

    def resolve_edition_for_query(self, query_id: str) -> EditionRow:
        """Deterministically route a query to active or canary edition based on query_id hash."""
        state = self.store.current_state()
        active: EditionRow | None = state["active"]
        canary: EditionRow | None = state["canary"]
        if active is None:
            raise RuntimeError("NO_ACTIVE_LEXICON_EDITION")
        if canary is None or canary.canary_ratio <= 0.0:
            return active
        bucket = int(hashlib.sha256(query_id.encode("utf-8")).hexdigest()[:8], 16) / 0xFFFFFFFF
        return canary if bucket < canary.canary_ratio else active

    def publish(self, req: PublishRequest) -> RolloutOutcome:
        """Atomically publish a new active lexicon edition and invalidate downstream caches."""
        row = self.store.commit_edition(
            edition_id=req.edition_id,
            payload=req.payload,
            expected_version=req.expected_version,
            action="publish",
            effective_start_utc=req.effective_start_utc,
            effective_end_utc=req.effective_end_utc,
            canary_ratio=1.0,
            actor=req.actor,
            notes=req.notes,
        )
        invalidated = self._propagate_config_change(row)
        return RolloutOutcome(
            action="publish",
            version=row.version,
            edition_id=row.edition_id,
            status=row.status,
            config_hash=row.config_hash,
            invalidated_caches=invalidated,
            snapshot=self.snapshot(),
        )

    def publish_canary(self, req: PublishRequest) -> RolloutOutcome:
        """Atomically publish a canary edition alongside the active edition."""
        row = self.store.commit_edition(
            edition_id=req.edition_id,
            payload=req.payload,
            expected_version=req.expected_version,
            action="canary",
            effective_start_utc=req.effective_start_utc,
            effective_end_utc=req.effective_end_utc,
            canary_ratio=req.canary_ratio,
            actor=req.actor,
            notes=req.notes,
        )
        # Invalidate caches when canary takes partial traffic so stale config_hash cannot leak.
        invalidated = self._propagate_config_change(row)
        return RolloutOutcome(
            action="canary",
            version=row.version,
            edition_id=row.edition_id,
            status=row.status,
            config_hash=row.config_hash,
            invalidated_caches=invalidated,
            snapshot=self.snapshot(),
        )

    def rollback(
        self,
        *,
        target_version: int,
        expected_version: int,
        actor: str = "engineer",
        reason: str = "",
    ) -> RolloutOutcome:
        """Atomically roll back active edition to target_version and invalidate downstream caches."""
        row = self.store.rollback_to_version(
            target_version=target_version,
            expected_version=expected_version,
            actor=actor,
            reason=reason,
        )
        invalidated = self._propagate_config_change(row)
        return RolloutOutcome(
            action="rollback",
            version=row.version,
            edition_id=row.edition_id,
            status=row.status,
            config_hash=row.config_hash,
            invalidated_caches=invalidated,
            snapshot=self.snapshot(),
        )

    def history(self) -> dict[str, Any]:
        """Return persisted edition history and transition audit events."""
        return {
            "snapshot": self.snapshot().to_dict(),
            "editions": [e.to_dict() for e in self.store.list_editions()],
            "events": self.store.list_events(),
        }
