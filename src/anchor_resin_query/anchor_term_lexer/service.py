"""Query normalization service maintaining strict character and UTF-8 byte span fidelity."""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

from anchor_resin_query.anchor_term_lexer.contracts import (
    DEFAULT_TYPO_MAP,
    ZERO_WIDTH_CODEPOINTS,
    LexerResult,
    LexToken,
    TokenKind,
)

_TOKEN_PATTERN = re.compile(
    r"(?:"
    r"(?:HRB\d{3}-?\d{1,2})|"
    r"(?:[MΦφDd]\d{1,2}(?:\.\d+)?)|"
    r"(?:(?:零下|负|-|\+)?\d+(?:\.\d+)?\s*(?:°C|℃|°F|℉|度|C|F))|"
    r"(?:\d+(?:\.\d+)?\s*(?:kN|KN|kn|tf|kgf|MPa|mpa|mm|N))|"
    r"(?:[\u4e00-\u9fff]+)|"
    r"(?:[A-Za-z0-9_+.-]+)|"
    r"(?:\S)"
    r")",
    re.UNICODE,
)


def _is_emoji_char(ch: str) -> bool:
    code = ord(ch)
    if 0x1F300 <= code <= 0x1FAFF:
        return True
    if 0x2600 <= code <= 0x27BF:
        return True
    if code in (0xFE0F, 0xFE0E):
        return True
    return False


def _classify_token(norm_text: str, raw_text: str) -> TokenKind:
    if any(_is_emoji_char(ch) for ch in raw_text):
        return TokenKind.EMOJI
    if re.fullmatch(r"(?:HRB\d{3}-?\d{1,2}|[MΦφDd]\d{1,2}(?:\.\d+)?)", norm_text, re.IGNORECASE):
        return TokenKind.ANCHOR_SPEC
    if re.fullmatch(r"(?:零下|负|-|\+)?\d+(?:\.\d+)?\s*(?:°C|°F|度|C|F)", norm_text, re.IGNORECASE):
        return TokenKind.TEMPERATURE
    if re.fullmatch(r"\d+(?:\.\d+)?\s*(?:kN|tf|kgf|MPa|mm|N)", norm_text, re.IGNORECASE):
        return TokenKind.FORCE
    if re.fullmatch(r"\d+(?:\.\d+)?", norm_text):
        return TokenKind.NUMBER
    if all("\u4e00" <= ch <= "\u9fff" for ch in norm_text) and norm_text:
        return TokenKind.CJK_TERM
    if re.fullmatch(r"[A-Za-z0-9_+.-]+", norm_text):
        return TokenKind.ASCII_TERM
    return TokenKind.OTHER


def _compute_utf8_byte_offsets(raw_query: str) -> list[int]:
    offsets = [0]
    acc = 0
    for ch in raw_query:
        acc += len(ch.encode("utf-8"))
        offsets.append(acc)
    return offsets


class AnchorTermLexerService:
    """Normalizes dirty site queries while mapping every token back to exact raw spans."""

    def __init__(self, typo_map: dict[str, str] | None = None) -> None:
        self.typo_map: dict[str, str] = dict(DEFAULT_TYPO_MAP)
        if typo_map:
            self.typo_map.update(typo_map)

    def update_typo_map(self, typo_map: dict[str, str]) -> None:
        """Replace or extend active typo dictionary entries."""
        self.typo_map = dict(DEFAULT_TYPO_MAP)
        self.typo_map.update(typo_map)

    def _build_aligned_buffer(self, raw_query: str) -> tuple[str, list[tuple[int, int]], int, bool]:
        """Normalize character stream via NFKC while keeping exact [start, end) raw char bounds."""
        norm_chars: list[str] = []
        span_map: list[tuple[int, int]] = []
        dropped_zero_width = 0
        had_bom = raw_query.startswith("\ufeff")

        for idx, ch in enumerate(raw_query):
            if ch in ZERO_WIDTH_CODEPOINTS:
                dropped_zero_width += 1
                continue
            if unicodedata.combining(ch):
                # Attach combining diacritics to previous raw character span so slices never split a cluster.
                if span_map:
                    prev_start, _ = span_map[-1]
                    span_map[-1] = (prev_start, idx + 1)
                continue
            nfkc = unicodedata.normalize("NFKC", ch)
            if nfkc == "℃":
                nfkc = "°C"
            elif nfkc == "℉":
                nfkc = "°F"
            elif ch == "－":
                nfkc = "-"
            elif ch == "＋":
                nfkc = "+"
            if not nfkc:
                continue
            for out_ch in nfkc:
                # Fold ASCII whitespace variants to single space
                mapped = " " if out_ch.isspace() else out_ch
                norm_chars.append(mapped)
                span_map.append((idx, idx + 1))

        return "".join(norm_chars), span_map, dropped_zero_width, had_bom

    def _apply_typo_correction(self, text: str) -> tuple[str, bool, str | None]:
        if text in self.typo_map:
            fixed = self.typo_map[text]
            return fixed, True, fixed
        updated = text
        changed = False
        for bad, good in sorted(self.typo_map.items(), key=lambda kv: len(kv[0]), reverse=True):
            if bad in updated:
                updated = updated.replace(bad, good)
                changed = True
        return updated, changed, updated if changed else None

    def tokenize(self, raw_query: str) -> LexerResult:
        """Normalize a raw query string and emit tokens with char & UTF-8 byte spans."""
        if not isinstance(raw_query, str):
            raise TypeError("raw_query must be a string")
        if not raw_query.strip():
            return LexerResult(
                raw_query=raw_query,
                normalized_query="",
                tokens=(),
                dropped_zero_width=sum(1 for c in raw_query if c in ZERO_WIDTH_CODEPOINTS),
                had_bom=raw_query.startswith("\ufeff"),
                utf8_byte_length=len(raw_query.encode("utf-8")),
                typo_fix_count=0,
                diagnostics=("EMPTY_QUERY",),
            )

        byte_offsets = _compute_utf8_byte_offsets(raw_query)
        norm_buf, span_map, dropped_zw, had_bom = self._build_aligned_buffer(raw_query)

        tokens: list[LexToken] = []
        norm_pieces: list[str] = []
        typo_fixes = 0
        diagnostics: list[str] = []
        if had_bom:
            diagnostics.append("STRIPPED_UTF8_BOM")
        if dropped_zw > 0:
            diagnostics.append(f"DROPPED_ZERO_WIDTH:{dropped_zw}")

        for match in _TOKEN_PATTERN.finditer(norm_buf):
            n_start, n_end = match.span()
            token_norm_raw = match.group(0)
            if not token_norm_raw.strip():
                continue
            orig_spans = span_map[n_start:n_end]
            if not orig_spans:
                continue
            char_start = min(s for s, _ in orig_spans)
            char_end = max(e for _, e in orig_spans)
            raw_slice = raw_query[char_start:char_end]
            byte_start = byte_offsets[char_start]
            byte_end = byte_offsets[char_end]

            # Compact internal spaces inside numbers+unit tokens (e.g. "-5 °C" -> "-5°C")
            compact_norm = re.sub(r"\s+", "", token_norm_raw)
            fixed_norm, corrected, hint = self._apply_typo_correction(compact_norm)
            if corrected:
                typo_fixes += 1
            kind = _classify_token(fixed_norm, raw_slice)
            tokens.append(
                LexToken(
                    raw_text=raw_slice,
                    normalized=fixed_norm,
                    char_start=char_start,
                    char_end=char_end,
                    byte_start=byte_start,
                    byte_end=byte_end,
                    kind=kind,
                    typo_corrected=corrected,
                    canonical_hint=hint,
                )
            )
            if kind != TokenKind.EMOJI:
                norm_pieces.append(fixed_norm)

        normalized_query = " ".join(norm_pieces)
        if not tokens:
            diagnostics.append("EMPTY_QUERY")
        return LexerResult(
            raw_query=raw_query,
            normalized_query=normalized_query,
            tokens=tuple(tokens),
            dropped_zero_width=dropped_zw,
            had_bom=had_bom,
            utf8_byte_length=byte_offsets[-1],
            typo_fix_count=typo_fixes,
            diagnostics=tuple(diagnostics),
        )

    def extract_search_terms(self, result: LexerResult, include_kinds: Iterable[TokenKind] | None = None) -> list[str]:
        """Extract normalized search terms suitable for downstream alias tree lookup."""
        allowed = set(include_kinds) if include_kinds is not None else {
            TokenKind.CJK_TERM,
            TokenKind.ASCII_TERM,
            TokenKind.ANCHOR_SPEC,
        }
        return [tok.normalized for tok in result.tokens if tok.kind in allowed]
