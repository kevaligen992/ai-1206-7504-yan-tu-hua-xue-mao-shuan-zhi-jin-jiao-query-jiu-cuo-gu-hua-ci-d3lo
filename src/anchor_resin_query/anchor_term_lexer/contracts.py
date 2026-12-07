"""Data contracts for offset-preserving geotechnical query lexical analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


ZERO_WIDTH_CODEPOINTS: frozenset[str] = frozenset(
    {
        "\ufeff",
        "\u200b",
        "\u200c",
        "\u200d",
        "\u200e",
        "\u200f",
        "\u2060",
        "\u00ad",
    }
)

DEFAULT_TYPO_MAP: dict[str, str] = {
    "锚全": "锚栓",
    "植筋交": "植筋胶",
    "乙烯机": "乙烯基",
    "环氧树脂交": "环氧树脂胶",
    "不饱合": "不饱和",
    "触便": "触变",
    "破璃管": "玻璃管",
    "水下交": "水下胶",
}


class TokenKind(str, Enum):
    """Semantic token categories for anchor and adhesive field queries."""

    ANCHOR_SPEC = "ANCHOR_SPEC"
    TEMPERATURE = "TEMPERATURE"
    FORCE = "FORCE"
    CJK_TERM = "CJK_TERM"
    ASCII_TERM = "ASCII_TERM"
    EMOJI = "EMOJI"
    NUMBER = "NUMBER"
    OTHER = "OTHER"


@dataclass(frozen=True)
class LexToken:
    """Single normalized token anchored to exact raw character and UTF-8 byte spans."""

    raw_text: str
    normalized: str
    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    kind: TokenKind
    typo_corrected: bool = False
    canonical_hint: str | None = None

    def validate_against_raw(self, raw_query: str) -> bool:
        """Verify character slice and UTF-8 byte slice match the raw query string."""
        if self.char_start < 0 or self.char_end > len(raw_query) or self.char_start >= self.char_end:
            return False
        raw_bytes = raw_query.encode("utf-8")
        if self.byte_start < 0 or self.byte_end > len(raw_bytes) or self.byte_start >= self.byte_end:
            return False
        char_slice = raw_query[self.char_start : self.char_end]
        byte_slice = raw_bytes[self.byte_start : self.byte_end].decode("utf-8", errors="strict")
        return char_slice == byte_slice == self.raw_text

    def to_dict(self) -> dict[str, Any]:
        """Convert token to JSON-serializable dictionary."""
        return {
            "raw_text": self.raw_text,
            "normalized": self.normalized,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "byte_start": self.byte_start,
            "byte_end": self.byte_end,
            "kind": self.kind.value,
            "typo_corrected": self.typo_corrected,
            "canonical_hint": self.canonical_hint,
        }


@dataclass(frozen=True)
class LexerResult:
    """Full lexical normalization output with diagnostics and exact spans."""

    raw_query: str
    normalized_query: str
    tokens: tuple[LexToken, ...]
    dropped_zero_width: int
    had_bom: bool
    utf8_byte_length: int
    typo_fix_count: int
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def all_spans_valid(self) -> bool:
        """Check whether every token span aligns exactly with raw character & byte slices."""
        return all(tok.validate_against_raw(self.raw_query) for tok in self.tokens)

    def tokens_by_kind(self, kind: TokenKind) -> tuple[LexToken, ...]:
        """Filter tokens belonging to a specific semantic category."""
        return tuple(tok for tok in self.tokens if tok.kind == kind)

    def to_dict(self) -> dict[str, Any]:
        """Serialize lexical output for CLI and HTTP responses."""
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "tokens": [t.to_dict() for t in self.tokens],
            "dropped_zero_width": self.dropped_zero_width,
            "had_bom": self.had_bom,
            "utf8_byte_length": self.utf8_byte_length,
            "typo_fix_count": self.typo_fix_count,
            "all_spans_valid": self.all_spans_valid(),
            "diagnostics": list(self.diagnostics),
        }
