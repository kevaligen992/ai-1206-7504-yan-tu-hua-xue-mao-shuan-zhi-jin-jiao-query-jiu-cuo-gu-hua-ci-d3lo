"""SQLite WAL persistence layer for curing lexicon editions and optimistic locking."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class LexiconStorageError(RuntimeError):
    """Raised when the SQLite lexicon ledger cannot be initialized or written."""


class StaleVersionConflictError(RuntimeError):
    """Raised when an optimistic-lock expected_version mismatches current DB state."""

    def __init__(self, expected_version: int, actual_version: int, edition_id: str) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        self.edition_id = edition_id
        super().__init__(
            f"STALE_VERSION_CONFLICT: expected version {expected_version}, "
            f"actual version {actual_version} (edition={edition_id})"
        )


def compute_canonical_hash(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest over sorted canonical JSON."""
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EditionRow:
    """Persisted lexicon edition metadata and payload snapshot."""

    version: int
    edition_id: str
    status: str
    config_hash: str
    effective_start_utc: str
    effective_end_utc: str
    canary_ratio: float
    payload: dict[str, Any]
    created_at_utc: str
    actor: str
    notes: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize row summary without duplicating full payload unless needed."""
        return {
            "version": self.version,
            "edition_id": self.edition_id,
            "status": self.status,
            "config_hash": self.config_hash,
            "effective_start_utc": self.effective_start_utc,
            "effective_end_utc": self.effective_end_utc,
            "canary_ratio": self.canary_ratio,
            "created_at_utc": self.created_at_utc,
            "actor": self.actor,
            "notes": self.notes,
        }


def _utc_iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class LexiconSQLiteStore:
    """SQLite WAL ledger with BEGIN IMMEDIATE optimistic version control."""

    def __init__(self, db_path: str | Path, timeout_sec: float = 5.0) -> None:
        self.db_path = Path(db_path)
        self.timeout_sec = timeout_sec
        self.degraded_reason: str | None = None
        self._in_memory_fallback: sqlite3.Connection | None = None
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._in_memory_fallback is not None:
            return self._in_memory_fallback
        parent = self.db_path.parent
        if parent.exists() and not parent.is_dir():
            raise OSError(f"Parent path is not a directory: {parent}")
        parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.timeout_sec,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA busy_timeout={int(self.timeout_sec * 1000)};")
        return conn

    def _init_schema(self) -> None:
        try:
            conn = self._connect()
        except (OSError, sqlite3.Error) as exc:
            raise LexiconStorageError(f"DB_INIT_FAILED: {exc}") from exc
        try:
            self._apply_ddl(conn)
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    @classmethod
    def open_with_fallback(cls, db_path: str | Path, timeout_sec: float = 5.0) -> "LexiconSQLiteStore":
        """Open SQLite store or gracefully fall back to in-memory WAL-compatible store."""
        try:
            return cls(db_path=db_path, timeout_sec=timeout_sec)
        except LexiconStorageError as exc:
            inst = cls.__new__(cls)
            inst.db_path = Path(db_path)
            inst.timeout_sec = timeout_sec
            inst.degraded_reason = str(exc)
            conn = sqlite3.connect(":memory:", isolation_level=None)
            conn.row_factory = sqlite3.Row
            inst._in_memory_fallback = conn
            inst._apply_ddl(conn)
            return inst

    @staticmethod
    def _apply_ddl(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lexicon_editions (
                version INTEGER PRIMARY KEY,
                edition_id TEXT NOT NULL,
                status TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                effective_start_utc TEXT NOT NULL,
                effective_end_utc TEXT NOT NULL,
                canary_ratio REAL NOT NULL,
                payload_json TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                actor TEXT NOT NULL,
                notes TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lexicon_state (
                singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                active_version INTEGER NOT NULL,
                canary_version INTEGER,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lexicon_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                from_version INTEGER,
                to_version INTEGER NOT NULL,
                config_hash TEXT NOT NULL,
                actor TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                detail TEXT NOT NULL
            )
            """
        )

    def _row_to_edition(self, row: sqlite3.Row) -> EditionRow:
        return EditionRow(
            version=int(row["version"]),
            edition_id=str(row["edition_id"]),
            status=str(row["status"]),
            config_hash=str(row["config_hash"]),
            effective_start_utc=str(row["effective_start_utc"]),
            effective_end_utc=str(row["effective_end_utc"]),
            canary_ratio=float(row["canary_ratio"]),
            payload=json.loads(row["payload_json"]),
            created_at_utc=str(row["created_at_utc"]),
            actor=str(row["actor"]),
            notes=str(row["notes"]),
        )

    def current_state(self) -> dict[str, Any]:
        """Return active edition, optional canary edition, and latest version number."""
        conn = self._connect()
        try:
            state = conn.execute("SELECT * FROM lexicon_state WHERE singleton_id = 1").fetchone()
            if state is None:
                return {"latest_version": 0, "active": None, "canary": None}
            latest_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS mx FROM lexicon_editions").fetchone()
            latest_ver = int(latest_row["mx"]) if latest_row else 0
            active_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE version = ?", (int(state["active_version"]),)
            ).fetchone()
            canary_row = None
            if state["canary_version"] is not None:
                canary_row = conn.execute(
                    "SELECT * FROM lexicon_editions WHERE version = ?", (int(state["canary_version"]),)
                ).fetchone()
            return {
                "latest_version": latest_ver,
                "active": self._row_to_edition(active_row) if active_row else None,
                "canary": self._row_to_edition(canary_row) if canary_row else None,
            }
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    def get_edition(self, version: int) -> EditionRow | None:
        """Fetch a single edition by monotonic version number."""
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM lexicon_editions WHERE version = ?", (version,)).fetchone()
            return self._row_to_edition(row) if row else None
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    def list_editions(self) -> list[EditionRow]:
        """List all persisted lexicon editions ordered by version descending."""
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM lexicon_editions ORDER BY version DESC").fetchall()
            return [self._row_to_edition(r) for r in rows]
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent version transition events."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM lexicon_events ORDER BY event_id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    def commit_edition(
        self,
        *,
        edition_id: str,
        payload: dict[str, Any],
        expected_version: int,
        action: str = "publish",
        effective_start_utc: str = "2026-11-01T00:00:00Z",
        effective_end_utc: str = "2027-04-01T00:00:00Z",
        canary_ratio: float = 1.0,
        actor: str = "system",
        notes: str = "",
    ) -> EditionRow:
        """Atomically append and activate/canary a new lexicon edition under BEGIN IMMEDIATE."""
        if action not in {"publish", "canary"}:
            raise ValueError(f"Unsupported commit action: {action}")
        if not (0.0 <= canary_ratio <= 1.0):
            raise ValueError(f"canary_ratio must be in [0, 1], got {canary_ratio}")

        config_hash = compute_canonical_hash(payload)
        payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        now = _utc_iso_now()

        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            latest_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS mx FROM lexicon_editions").fetchone()
            actual_version = int(latest_row["mx"]) if latest_row else 0
            if expected_version != actual_version:
                conn.execute("ROLLBACK;")
                raise StaleVersionConflictError(expected_version, actual_version, edition_id)

            new_version = actual_version + 1
            state_row = conn.execute("SELECT * FROM lexicon_state WHERE singleton_id = 1").fetchone()
            prev_active = int(state_row["active_version"]) if state_row else None

            if action == "publish":
                if prev_active is not None:
                    conn.execute(
                        "UPDATE lexicon_editions SET status = 'archived' WHERE version = ? AND status = 'active'",
                        (prev_active,),
                    )
                status = "active"
                active_ver = new_version
                canary_ver = None
            else:
                if prev_active is None:
                    conn.execute("ROLLBACK;")
                    raise ValueError("Cannot publish canary before an active baseline edition exists")
                conn.execute(
                    "UPDATE lexicon_editions SET status = 'archived' WHERE status = 'canary'"
                )
                status = "canary"
                active_ver = prev_active
                canary_ver = new_version

            conn.execute(
                """
                INSERT INTO lexicon_editions (
                    version, edition_id, status, config_hash,
                    effective_start_utc, effective_end_utc, canary_ratio,
                    payload_json, created_at_utc, actor, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_version,
                    edition_id,
                    status,
                    config_hash,
                    effective_start_utc,
                    effective_end_utc,
                    float(canary_ratio),
                    payload_json,
                    now,
                    actor,
                    notes,
                ),
            )
            conn.execute(
                """
                INSERT INTO lexicon_state (singleton_id, active_version, canary_version, updated_at_utc)
                VALUES (1, ?, ?, ?)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    active_version = excluded.active_version,
                    canary_version = excluded.canary_version,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (active_ver, canary_ver, now),
            )
            conn.execute(
                """
                INSERT INTO lexicon_events (action, from_version, to_version, config_hash, actor, created_at_utc, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (action, actual_version, new_version, config_hash, actor, now, notes or edition_id),
            )
            conn.execute("COMMIT;")
            row = conn.execute("SELECT * FROM lexicon_editions WHERE version = ?", (new_version,)).fetchone()
            return self._row_to_edition(row)
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            if self._in_memory_fallback is None:
                conn.close()

    def rollback_to_version(
        self,
        *,
        target_version: int,
        expected_version: int,
        actor: str = "system",
        reason: str = "",
    ) -> EditionRow:
        """Atomically roll back active edition to a prior version under BEGIN IMMEDIATE."""
        now = _utc_iso_now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            latest_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS mx FROM lexicon_editions").fetchone()
            actual_version = int(latest_row["mx"]) if latest_row else 0
            if expected_version != actual_version:
                conn.execute("ROLLBACK;")
                raise StaleVersionConflictError(expected_version, actual_version, f"rollback->{target_version}")

            target_row = conn.execute(
                "SELECT * FROM lexicon_editions WHERE version = ?", (target_version,)
            ).fetchone()
            if target_row is None:
                conn.execute("ROLLBACK;")
                raise ValueError(f"UNKNOWN_TARGET_VERSION: {target_version}")

            state_row = conn.execute("SELECT * FROM lexicon_state WHERE singleton_id = 1").fetchone()
            prev_active = int(state_row["active_version"]) if state_row else None
            if prev_active is not None:
                conn.execute(
                    "UPDATE lexicon_editions SET status = 'rolled_back' WHERE version = ?",
                    (prev_active,),
                )
            conn.execute("UPDATE lexicon_editions SET status = 'archived' WHERE status = 'canary'")
            conn.execute("UPDATE lexicon_editions SET status = 'active' WHERE version = ?", (target_version,))
            conn.execute(
                """
                UPDATE lexicon_state
                SET active_version = ?, canary_version = NULL, updated_at_utc = ?
                WHERE singleton_id = 1
                """,
                (target_version, now),
            )
            conn.execute(
                """
                INSERT INTO lexicon_events (action, from_version, to_version, config_hash, actor, created_at_utc, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "rollback",
                    prev_active,
                    target_version,
                    str(target_row["config_hash"]),
                    actor,
                    now,
                    reason or f"rollback to v{target_version}",
                ),
            )
            conn.execute("COMMIT;")
            updated = conn.execute(
                "SELECT * FROM lexicon_editions WHERE version = ?", (target_version,)
            ).fetchone()
            return self._row_to_edition(updated)
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            if self._in_memory_fallback is None:
                conn.close()
