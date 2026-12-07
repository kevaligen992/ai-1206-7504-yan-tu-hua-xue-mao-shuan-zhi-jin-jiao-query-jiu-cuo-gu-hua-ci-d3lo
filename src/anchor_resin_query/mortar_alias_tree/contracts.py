"""Data contracts for resin alias graph SCC folding and beam-search query rewriting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AliasNodeSpec:
    """Metadata for a slang or canonical adhesive term in the alias graph."""

    term: str
    canonical: str
    chemistry: str
    bond_mpa: float

    @property
    def is_structural(self) -> bool:
        return self.chemistry != "UNSATURATED_POLYESTER" and self.bond_mpa >= 18.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "term": self.term,
            "canonical": self.canonical,
            "chemistry": self.chemistry,
            "bond_mpa": round(self.bond_mpa, 2),
            "is_structural": self.is_structural,
        }


@dataclass(frozen=True)
class AliasEdge:
    """Directed weighted rewrite transition in the mortar synonym graph."""

    src: str
    dst: str
    log_prob: float

    def to_dict(self) -> dict[str, Any]:
        return {"src": self.src, "dst": self.dst, "log_prob": round(self.log_prob, 4)}


@dataclass(frozen=True)
class CycleWitness:
    """Strongly connected component or self-loop detected by Tarjan SCC."""

    representative: str
    members: tuple[str, ...]
    is_self_loop: bool
    witness_path: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "representative": self.representative,
            "members": list(self.members),
            "is_self_loop": self.is_self_loop,
            "witness_path": list(self.witness_path),
        }


@dataclass(frozen=True)
class FoldedGraphSummary:
    """Acyclic alias graph summary after Tarjan SCC condensation."""

    node_count: int
    edge_count: int
    folded_node_count: int
    cycles_folded: tuple[CycleWitness, ...]
    representative_map: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_count": self.node_count,
            "edge_count": self.edge_count,
            "folded_node_count": self.folded_node_count,
            "cycles_folded": [c.to_dict() for c in self.cycles_folded],
            "representative_map": dict(self.representative_map),
        }


@dataclass(frozen=True)
class BeamCandidate:
    """Single length-normalized rewrite path produced by constrained beam search."""

    path: tuple[str, ...]
    target_term: str
    canonical: str
    chemistry: str
    bond_mpa: float
    raw_log_prob: float
    normalized_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": list(self.path),
            "target_term": self.target_term,
            "canonical": self.canonical,
            "chemistry": self.chemistry,
            "bond_mpa": round(self.bond_mpa, 2),
            "raw_log_prob": round(self.raw_log_prob, 4),
            "normalized_score": round(self.normalized_score, 4),
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Full rewrite tree output with blocked downgrade guards and cache provenance."""

    source_term: str
    config_hash: str
    cache_hit: bool
    candidates: tuple[BeamCandidate, ...]
    blocked_downgrades: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    blocked_repeats: int = 0
    cycles_folded: tuple[CycleWitness, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_term": self.source_term,
            "config_hash": self.config_hash,
            "cache_hit": self.cache_hit,
            "candidates": [c.to_dict() for c in self.candidates],
            "blocked_downgrades": list(self.blocked_downgrades),
            "blocked_repeats": self.blocked_repeats,
            "cycles_folded": [c.to_dict() for c in self.cycles_folded],
        }
