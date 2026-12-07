"""Unit tests for mortar_alias_tree Tarjan SCC cycle folding and constrained beam search."""

import unittest

from anchor_resin_query.mortar_alias_tree import (
    AliasEdge,
    AliasNodeSpec,
    MortarAliasTreeService,
)


class TestMortarAliasTree(unittest.TestCase):
    def _build_cyclic_service(self) -> MortarAliasTreeService:
        nodes = {
            "玻璃管胶": AliasNodeSpec("玻璃管胶", "玻璃管装化学锚栓药剂", "VINYL_ESTER", 22.8),
            "环氧改性胶": AliasNodeSpec("环氧改性胶", "双组分注射式改性环氧植筋胶", "EPOXY_HYBRID", 25.5),
            "耐候结构胶": AliasNodeSpec("耐候结构胶", "双组分注射式改性环氧植筋胶", "EPOXY_HYBRID", 25.5),
            "双组分环氧胶": AliasNodeSpec("双组分环氧胶", "双组分注射式改性环氧植筋胶", "EPOXY_HYBRID", 25.5),
            "低温乙烯基植筋胶": AliasNodeSpec("低温乙烯基植筋胶", "低温环氧乙烯基酯植筋胶", "VINYL_ESTER", 23.4),
            "普通聚酯胶": AliasNodeSpec("普通聚酯胶", "普通不饱和聚酯非结构锚固胶", "UNSATURATED_POLYESTER", 11.2),
        }
        edges = [
            AliasEdge("玻璃管胶", "玻璃管胶", -0.05),
            AliasEdge("玻璃管胶", "低温乙烯基植筋胶", -0.25),
            AliasEdge("环氧改性胶", "耐候结构胶", -0.20),
            AliasEdge("耐候结构胶", "双组分环氧胶", -0.20),
            AliasEdge("双组分环氧胶", "环氧改性胶", -0.20),
            AliasEdge("双组分环氧胶", "低温乙烯基植筋胶", -0.35),
            AliasEdge("双组分环氧胶", "普通聚酯胶", -0.05),
        ]
        return MortarAliasTreeService(nodes=nodes, edges=edges, config_hash="cfg-v1")

    def test_tarjan_scc_folds_self_and_multi_node_cycles(self) -> None:
        svc = self._build_cyclic_service()
        summary = svc.summarize_graph()
        self.assertEqual(summary.node_count, 6)
        self.assertEqual(summary.folded_node_count, 4)
        self.assertEqual(len(summary.cycles_folded), 2)
        cycle_reps = {c.representative: c for c in summary.cycles_folded}
        self.assertIn("玻璃管胶", cycle_reps)
        self.assertTrue(cycle_reps["玻璃管胶"].is_self_loop)
        multi = next(c for c in summary.cycles_folded if not c.is_self_loop)
        self.assertEqual(set(multi.members), {"双组分环氧胶", "环氧改性胶", "耐候结构胶"})

    def test_beam_search_length_norm_no_repeat_and_blocks_weak_bond_downgrade(self) -> None:
        svc = self._build_cyclic_service()
        res = svc.expand_rewrites("环氧改性胶", beam_width=4, max_depth=4, length_alpha=0.7, no_repeat_ngram_size=1)
        targets = [c.target_term for c in res.candidates]
        self.assertNotIn("普通聚酯胶", targets)
        self.assertTrue(any(d["reason"] == "BLOCKED_POLYESTER_DOWNGRADE" for d in res.blocked_downgrades))
        self.assertIn("低温乙烯基植筋胶", targets)
        # Ensure no repeated node appears in any beam path
        for cand in res.candidates:
            self.assertEqual(len(cand.path), len(set(cand.path)))

    def test_length_normalization_prevents_short_fragment_bias(self) -> None:
        nodes = {
            "湿孔胶": AliasNodeSpec("湿孔胶", "湿孔胶", "VINYL_ESTER", 22.8),
            "中转词": AliasNodeSpec("中转词", "中转词", "VINYL_ESTER", 22.8),
            "耐水潮湿钻孔环氧乙烯基胶": AliasNodeSpec("耐水潮湿钻孔环氧乙烯基胶", "耐水潮湿钻孔环氧乙烯基胶", "VINYL_ESTER", 23.0),
            "旁路词": AliasNodeSpec("旁路词", "旁路词", "VINYL_ESTER", 22.0),
        }
        edges = [
            AliasEdge("湿孔胶", "中转词", -0.2),
            AliasEdge("中转词", "耐水潮湿钻孔环氧乙烯基胶", -0.2),
            AliasEdge("湿孔胶", "旁路词", -0.45),
        ]
        svc = MortarAliasTreeService(nodes=nodes, edges=edges, config_hash="cfg-len")
        res = svc.expand_rewrites("湿孔胶", beam_width=3, max_depth=3, length_alpha=0.8)
        self.assertEqual(res.candidates[0].target_term, "耐水潮湿钻孔环氧乙烯基胶")
        self.assertGreater(res.candidates[0].normalized_score, res.candidates[0].raw_log_prob)

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        svc = self._build_cyclic_service()
        r1 = svc.expand_rewrites("玻璃管胶")
        self.assertFalse(r1.cache_hit)
        r2 = svc.expand_rewrites("玻璃管胶")
        self.assertTrue(r2.cache_hit)
        cleared = svc.invalidate_cache("cfg-v2")
        self.assertEqual(cleared, 1)
        r3 = svc.expand_rewrites("玻璃管胶")
        self.assertFalse(r3.cache_hit)
        self.assertEqual(r3.config_hash, "cfg-v2")

    def test_unknown_source_term_returns_empty_candidates_safely(self) -> None:
        svc = self._build_cyclic_service()
        res = svc.expand_rewrites("不存在的胶水词")
        self.assertEqual(res.candidates, ())
        self.assertEqual(res.blocked_downgrades, ())

    def test_weak_bond_starting_term_can_expand_within_non_structural_tier(self) -> None:
        nodes = {
            "快干黄胶": AliasNodeSpec("快干黄胶", "普通不饱和聚酯非结构锚固胶", "UNSATURATED_POLYESTER", 11.2),
            "普通聚酯胶": AliasNodeSpec("普通聚酯胶", "普通不饱和聚酯非结构锚固胶", "UNSATURATED_POLYESTER", 11.2),
        }
        edges = [AliasEdge("快干黄胶", "普通聚酯胶", -0.2)]
        svc = MortarAliasTreeService(nodes=nodes, edges=edges)
        res = svc.expand_rewrites("快干黄胶")
        self.assertIn("普通聚酯胶", [c.target_term for c in res.candidates])
        self.assertEqual(res.blocked_downgrades, ())


if __name__ == "__main__":
    unittest.main()
