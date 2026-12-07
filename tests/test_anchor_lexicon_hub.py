"""Unit tests for anchor_lexicon_hub SQLite WAL optimistic locking and downstream invalidation."""

import json
import tempfile
import unittest
from pathlib import Path

from anchor_resin_query.anchor_lexicon_hub import AnchorLexiconHubService, PublishRequest
from anchor_resin_query.lexicon_sqlite import LexiconStorageError, StaleVersionConflictError
from anchor_resin_query.mortar_alias_tree import MortarAliasTreeService
from anchor_resin_query.mortar_receipt_log import MortarReceiptLogService
from anchor_resin_query.wetbore_compat_gate import BoreholeCondition, WetboreCompatGateService


class TestAnchorLexiconHub(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        seed_file = Path(__file__).resolve().parents[1] / "configs/mortar_seed.json"
        policy_file = Path(__file__).resolve().parents[1] / "configs/anchor_policy.json"
        self.seed = json.loads(seed_file.read_text(encoding="utf-8"))
        self.seed["chemistry_rules"] = json.loads(policy_file.read_text(encoding="utf-8"))["chemistry_rules"]

        self.alias_tree = MortarAliasTreeService.from_lexicon_payload(self.seed, config_hash="init")
        self.compat_gate = WetboreCompatGateService(config_hash="init")
        self.receipt_log = MortarReceiptLogService(config_hash="init")
        self.hub = AnchorLexiconHubService(
            db_path=self.tmp_path / "lexicon.sqlite",
            alias_tree=self.alias_tree,
            compat_gate=self.compat_gate,
            receipt_log=self.receipt_log,
        )
        self.v1 = self.hub.ensure_seeded(edition_id="cure-v1", payload=self.seed)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stale_expected_version_rejected_under_immediate_lock(self) -> None:
        v2_payload = dict(self.seed)
        v2_payload["edition_id"] = "cure-v2"
        out = self.hub.publish(
            PublishRequest(edition_id="cure-v2", expected_version=1, payload=v2_payload, actor="lead")
        )
        self.assertEqual(out.version, 2)

        with self.assertRaises(StaleVersionConflictError) as ctx:
            self.hub.publish(
                PublishRequest(edition_id="stale-v2", expected_version=1, payload=v2_payload, actor="stale")
            )
        self.assertIn("STALE_VERSION_CONFLICT", str(ctx.exception))
        self.assertEqual(self.hub.snapshot().active_version, 2)

    def test_version_rollout_invalidates_downstream_caches_via_config_hash(self) -> None:
        # Warm caches in all 3 downstream subpackages under v1 config_hash
        rw1 = self.alias_tree.expand_rewrites("玻璃管胶")
        self.assertFalse(rw1.cache_hit)
        self.assertTrue(self.alias_tree.expand_rewrites("玻璃管胶").cache_hit)

        cond = BoreholeCondition(borehole_state="wet", orientation="downward", temperature_c=5.0)
        self.assertFalse(self.compat_gate.evaluate("VINYL_ESTER", cond).cache_hit)
        self.assertTrue(self.compat_gate.evaluate("VINYL_ESTER", cond).cache_hit)

        self.receipt_log.append_receipt(
            query_id="Q-1",
            normalized_query="M16 湿孔 玻璃管胶",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        self.assertFalse(self.receipt_log.summarize().cache_hit)
        self.assertTrue(self.receipt_log.summarize().cache_hit)

        # Publish v2 with modified alias edge -> must invalidate all 3 caches
        v2_payload = json.loads(json.dumps(self.seed))
        v2_payload["edition_id"] = "cure-v2"
        v2_payload["alias_edges"].append({"src": "玻璃管胶", "dst": "低温环氧乙烯基酯植筋胶", "log_prob": -0.08})
        out = self.hub.publish(
            PublishRequest(edition_id="cure-v2", expected_version=1, payload=v2_payload, actor="release")
        )
        self.assertNotEqual(out.config_hash, self.v1.config_hash)
        self.assertEqual(out.invalidated_caches["mortar_alias_tree"], 1)
        self.assertEqual(out.invalidated_caches["wetbore_compat_gate"], 1)
        self.assertEqual(out.invalidated_caches["mortar_receipt_log"], 1)

        # Subsequent queries must recompute under new config_hash (cache_hit=False)
        rw2 = self.alias_tree.expand_rewrites("玻璃管胶")
        self.assertFalse(rw2.cache_hit)
        self.assertEqual(rw2.config_hash, out.config_hash)
        c2 = self.compat_gate.evaluate("VINYL_ESTER", cond)
        self.assertFalse(c2.cache_hit)
        self.assertEqual(c2.config_hash, out.config_hash)
        s2 = self.receipt_log.summarize()
        self.assertFalse(s2.cache_hit)
        self.assertEqual(s2.config_hash, out.config_hash)

    def test_canary_routing_and_rollback_restores_baseline(self) -> None:
        v2_payload = dict(self.seed)
        v2_payload["edition_id"] = "cure-canary"
        canary_out = self.hub.publish_canary(
            PublishRequest(
                edition_id="cure-canary",
                expected_version=1,
                payload=v2_payload,
                canary_ratio=0.5,
                actor="canary-bot",
            )
        )
        self.assertEqual(canary_out.status, "canary")
        routed = {self.hub.resolve_edition_for_query(f"Q-{i}").version for i in range(40)}
        self.assertEqual(routed, {1, 2})

        rb_out = self.hub.rollback(
            target_version=1,
            expected_version=2,
            actor="ops",
            reason="canary rollback",
        )
        self.assertEqual(rb_out.version, 1)
        self.assertIsNone(self.hub.snapshot().canary_version)
        self.assertEqual(self.hub.snapshot().active_config_hash, self.v1.config_hash)

    def test_unwritable_blocker_regular_file_triggers_safe_fallback(self) -> None:
        blocker = self.tmp_path / "regular_blocker"
        blocker.write_text("not-a-directory", encoding="utf-8")
        degraded_hub = AnchorLexiconHubService(db_path=blocker / "nested.sqlite", allow_storage_fallback=True)
        snap = degraded_hub.snapshot()
        self.assertTrue(snap.degraded_storage)
        self.assertIsNotNone(snap.degraded_reason)
        degraded_hub.ensure_seeded(edition_id="mem-v1", payload=self.seed)
        self.assertEqual(degraded_hub.snapshot().active_version, 1)

    def test_strict_storage_raises_on_blocker_file(self) -> None:
        blocker = self.tmp_path / "strict_blocker"
        blocker.write_text("not-a-directory", encoding="utf-8")
        with self.assertRaises(LexiconStorageError):
            AnchorLexiconHubService(db_path=blocker / "nested.sqlite", allow_storage_fallback=False)

    def test_rollback_unknown_version_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.hub.rollback(target_version=99, expected_version=1, actor="ops")


if __name__ == "__main__":
    unittest.main()
