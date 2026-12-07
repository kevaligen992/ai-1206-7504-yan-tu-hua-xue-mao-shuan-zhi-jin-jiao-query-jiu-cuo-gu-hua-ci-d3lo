"""Unit tests for anchor_term_lexer offset-preserving query normalization."""

import unittest

from anchor_resin_query.anchor_term_lexer import AnchorTermLexerService, TokenKind


class TestAnchorTermLexer(unittest.TestCase):
    def setUp(self) -> None:
        self.lexer = AnchorTermLexerService()

    def test_mixed_cjk_fullwidth_bom_emoji_span_fidelity(self) -> None:
        raw = "\ufeffＭ１６\u200b 湿孔 玻璃管胶 －５℃ 28kN 🔩 e\u0301"
        res = self.lexer.tokenize(raw)
        self.assertTrue(res.had_bom)
        self.assertEqual(res.dropped_zero_width, 2)
        self.assertTrue(res.all_spans_valid())

        raw_bytes = raw.encode("utf-8")
        for tok in res.tokens:
            self.assertEqual(raw[tok.char_start : tok.char_end], tok.raw_text)
            self.assertEqual(
                raw_bytes[tok.byte_start : tok.byte_end].decode("utf-8"),
                tok.raw_text,
            )

        norms = [t.normalized for t in res.tokens]
        self.assertIn("M16", norms)
        self.assertIn("-5°C", norms)
        self.assertIn("28kN", norms)

    def test_typo_correction_retains_original_raw_offsets(self) -> None:
        raw = "φ20 植筋交 乙烯机"
        res = self.lexer.tokenize(raw)
        self.assertEqual(res.typo_fix_count, 2)
        self.assertTrue(res.all_spans_valid())

        fixed_tokens = {t.raw_text: t for t in res.tokens}
        self.assertEqual(fixed_tokens["植筋交"].normalized, "植筋胶")
        self.assertTrue(fixed_tokens["植筋交"].typo_corrected)
        self.assertEqual(raw[fixed_tokens["植筋交"].char_start : fixed_tokens["植筋交"].char_end], "植筋交")
        self.assertEqual(fixed_tokens["乙烯机"].normalized, "乙烯基")

    def test_emoji_and_combining_marks_do_not_corrupt_following_spans(self) -> None:
        raw = "⚠️ Ｍ２０\u200c\u200d 大红管 45kN"
        res = self.lexer.tokenize(raw)
        self.assertTrue(res.all_spans_valid())
        anchor_toks = res.tokens_by_kind(TokenKind.ANCHOR_SPEC)
        self.assertEqual(len(anchor_toks), 1)
        self.assertEqual(anchor_toks[0].normalized, "M20")
        self.assertEqual(raw[anchor_toks[0].char_start : anchor_toks[0].char_end], "Ｍ２０")

    def test_empty_and_zero_width_only_query(self) -> None:
        res = self.lexer.tokenize("\ufeff\u200b\u200d   ")
        self.assertEqual(res.normalized_query, "")
        self.assertEqual(res.tokens, ())
        self.assertIn("EMPTY_QUERY", res.diagnostics)

    def test_fahrenheit_and_chinese_negative_temperature_tokens(self) -> None:
        raw = "M12 顶板胶 零下8度 32℉ 18.5kN"
        res = self.lexer.tokenize(raw)
        self.assertTrue(res.all_spans_valid())
        temp_toks = [t.normalized for t in res.tokens_by_kind(TokenKind.TEMPERATURE)]
        self.assertEqual(temp_toks, ["零下8度", "32°F"])

    def test_extract_search_terms_filters_emojis_and_numbers(self) -> None:
        raw = "🧱 HRB400-25 冬施胶 100"
        res = self.lexer.tokenize(raw)
        terms = self.lexer.extract_search_terms(res)
        self.assertEqual(terms, ["HRB400-25", "冬施胶"])
        self.assertEqual(res.utf8_byte_length, len(raw.encode("utf-8")))


if __name__ == "__main__":
    unittest.main()
