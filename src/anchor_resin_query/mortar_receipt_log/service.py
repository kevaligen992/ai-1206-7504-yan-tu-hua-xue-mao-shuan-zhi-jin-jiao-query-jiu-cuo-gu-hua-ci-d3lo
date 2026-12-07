"""SHA-256 hash-chained receipt log with config_hash cache and atomic fsync + os.replace export."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from anchor_resin_query.mortar_receipt_log.contracts import (
    GENESIS_HASH,
    ChainVerification,
    ExportOutcome,
    ReceiptEntry,
    ReceiptSummary,
)


def _compute_entry_hash(body: dict[str, Any]) -> str:
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class MortarReceiptLogService:
    """Maintains hash-chained rewrite receipts, cached rollups, and atomic JSON exports."""

    def __init__(self, config_hash: str = "seed-default") -> None:
        self.config_hash = config_hash
        self._entries: list[ReceiptEntry] = []
        self._summary_cache: dict[str, ReceiptSummary] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._invalidation_count = 0

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Invalidate cached receipt summaries on lexicon rollout."""
        cleared = len(self._summary_cache)
        self._summary_cache.clear()
        if new_config_hash is not None:
            self.config_hash = new_config_hash
        self._invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "entries": len(self._summary_cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "invalidations": self._invalidation_count,
            "receipt_count": len(self._entries),
        }

    def append_receipt(
        self,
        *,
        query_id: str,
        normalized_query: str,
        selected_chemistry: str,
        compat_allowed: bool,
        reason_codes: Iterable[str],
        ood_rejected: bool,
        blocked_downgrades: int,
        config_hash: str | None = None,
        timestamp_utc: str | None = None,
    ) -> ReceiptEntry:
        """Append a new hash-chained receipt linked to the previous receipt's SHA-256."""
        eff_hash = config_hash or self.config_hash
        seq = len(self._entries) + 1
        prev_hash = self._entries[-1].receipt_hash if self._entries else GENESIS_HASH
        ts = timestamp_utc or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        draft = ReceiptEntry(
            seq=seq,
            prev_hash=prev_hash,
            receipt_hash="",
            config_hash=eff_hash,
            query_id=query_id,
            normalized_query=normalized_query,
            selected_chemistry=selected_chemistry,
            compat_allowed=bool(compat_allowed),
            reason_codes=tuple(reason_codes),
            ood_rejected=bool(ood_rejected),
            blocked_downgrades=int(blocked_downgrades),
            timestamp_utc=ts,
        )
        digest = _compute_entry_hash(draft.body_dict())
        entry = replace(draft, receipt_hash=digest)
        self._entries.append(entry)
        self._summary_cache.pop(eff_hash, None)
        return entry

    def entries(self, config_hash: str | None = None) -> list[ReceiptEntry]:
        """Return recorded receipts, optionally filtered by config_hash."""
        if config_hash is None:
            return list(self._entries)
        return [e for e in self._entries if e.config_hash == config_hash]

    def verify_chain(self) -> ChainVerification:
        """Verify monotonic sequence numbers, prev_hash links, and SHA-256 digests."""
        expected_prev = GENESIS_HASH
        for idx, entry in enumerate(self._entries, start=1):
            if entry.seq != idx:
                return ChainVerification(
                    valid=False,
                    checked_count=idx,
                    broken_seq=entry.seq,
                    error_reason=f"SEQUENCE_GAP: expected {idx}, got {entry.seq}",
                )
            if entry.prev_hash != expected_prev:
                return ChainVerification(
                    valid=False,
                    checked_count=idx,
                    broken_seq=entry.seq,
                    error_reason="PREV_HASH_MISMATCH",
                )
            recomputed = _compute_entry_hash(entry.body_dict())
            if entry.receipt_hash != recomputed:
                return ChainVerification(
                    valid=False,
                    checked_count=idx,
                    broken_seq=entry.seq,
                    error_reason="RECEIPT_HASH_TAMPERED",
                )
            expected_prev = entry.receipt_hash
        return ChainVerification(valid=True, checked_count=len(self._entries))

    def summarize(self, config_hash: str | None = None) -> ReceiptSummary:
        """Compute or retrieve cached receipt rollup for the target config_hash."""
        target_hash = config_hash or self.config_hash
        if target_hash in self._summary_cache:
            self._cache_hits += 1
            return replace(self._summary_cache[target_hash], cache_hit=True)

        self._cache_misses += 1
        scoped = self.entries(config_hash=target_hash)
        chem_counts: dict[str, int] = {}
        allowed = 0
        blocked = 0
        ood = 0
        downgrades = 0
        for e in scoped:
            chem_counts[e.selected_chemistry] = chem_counts.get(e.selected_chemistry, 0) + 1
            if e.compat_allowed:
                allowed += 1
            else:
                blocked += 1
            if e.ood_rejected:
                ood += 1
            downgrades += e.blocked_downgrades

        summary = ReceiptSummary(
            config_hash=target_hash,
            cache_hit=False,
            total_receipts=len(scoped),
            allowed_count=allowed,
            blocked_count=blocked,
            ood_count=ood,
            downgrades_blocked=downgrades,
            chemistry_counts=chem_counts,
        )
        self._summary_cache[target_hash] = summary
        return summary

    def export_json_atomic(self, target_path: str | Path, *, strict: bool = False) -> ExportOutcome:
        """Atomically write hash-chained receipt log via temp file + fsync + os.replace."""
        path = Path(target_path)
        chain = self.verify_chain()
        payload = {
            "active_config_hash": self.config_hash,
            "chain_verification": chain.to_dict(),
            "receipt_count": len(self._entries),
            "receipts": [e.to_dict() for e in self._entries],
        }
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

        tmp_path: str | None = None
        try:
            parent = path.parent
            if parent.exists() and not parent.is_dir():
                raise NotADirectoryError(f"Parent path is a regular file, not a directory: {parent}")
            parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=f".{path.name}.",
                suffix=".tmp",
                dir=str(parent),
            )
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
            tmp_path = None
            return ExportOutcome(
                ok=True,
                status="EXPORTED_ATOMIC",
                target_path=str(path),
                exported_count=len(self._entries),
                chain_valid=chain.valid,
            )
        except OSError as exc:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            if strict:
                raise
            return ExportOutcome(
                ok=False,
                status="EXPORT_WRITE_FAILED_DEGRADED",
                target_path=str(path),
                exported_count=len(self._entries),
                chain_valid=chain.valid,
                error_detail=f"{type(exc).__name__}: {exc}",
                fallback_payload=payload,
            )
