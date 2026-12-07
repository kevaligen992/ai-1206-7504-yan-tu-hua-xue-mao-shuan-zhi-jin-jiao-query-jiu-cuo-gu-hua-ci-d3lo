"""Unit tests for mortar_receipt_log SHA-256 hash chain and atomic export."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from anchor_resin_query.mortar_receipt_log import GENESIS_HASH, MortarReceiptLogService


class TestMortarReceiptLog(unittest.TestCase):
    def setUp(self) -> None:
        self.log = MortarReceiptLogService(config_hash="cfg-log-v1")

    def test_hash_chain_links_from_genesis_and_verifies(self) -> None:
        r1 = self.log.append_receipt(
            query_id="Q1",
            normalized_query="M16 湿孔 玻璃管胶",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        r2 = self.log.append_receipt(
            query_id="Q2",
            normalized_query="M24 积水孔 普通聚酯胶",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=False,
            reason_codes=("FLOODED_HOLE_BLOCKED",),
            ood_rejected=False,
            blocked_downgrades=1,
        )
        self.assertEqual(r1.prev_hash, GENESIS_HASH)
        self.assertEqual(r2.prev_hash, r1.receipt_hash)
        ver = self.log.verify_chain()
        self.assertTrue(ver.valid)
        self.assertEqual(ver.checked_count, 2)

    def test_tampered_entry_breaks_hash_chain_verification(self) -> None:
        self.log.append_receipt(
            query_id="Q1",
            normalized_query="M16 湿孔",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        self.log._entries[0] = replace(self.log._entries[0], selected_chemistry="UNSATURATED_POLYESTER")
        ver = self.log.verify_chain()
        self.assertFalse(ver.valid)
        self.assertEqual(ver.broken_seq, 1)
        self.assertEqual(ver.error_reason, "RECEIPT_HASH_TAMPERED")

    def test_atomic_json_export_writes_valid_payload_and_leaves_no_temp_files(self) -> None:
        self.log.append_receipt(
            query_id="Q1",
            normalized_query="M12 顶板胶",
            selected_chemistry="URETHANE_METHACRYLATE",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "exports/receipts.json"
            out = self.log.export_json_atomic(target)
            self.assertTrue(out.ok)
            self.assertEqual(out.status, "EXPORTED_ATOMIC")
            self.assertEqual(out.exported_count, 1)
            loaded = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(loaded["receipt_count"], 1)
            self.assertTrue(loaded["chain_verification"]["valid"])
            leftover = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftover, [])

    def test_unwritable_blocker_path_returns_degraded_outcome(self) -> None:
        self.log.append_receipt(
            query_id="Q1",
            normalized_query="M16 玻璃管胶",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker_file"
            blocker.write_text("file-not-dir", encoding="utf-8")
            out = self.log.export_json_atomic(blocker / "receipts.json")
            self.assertFalse(out.ok)
            self.assertEqual(out.status, "EXPORT_WRITE_FAILED_DEGRADED")
            self.assertIsNotNone(out.fallback_payload)
            assert out.fallback_payload is not None
            self.assertEqual(out.fallback_payload["receipt_count"], 1)

    def test_summary_cache_hit_and_config_hash_invalidation(self) -> None:
        self.log.append_receipt(
            query_id="Q1",
            normalized_query="M16",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=1,
        )
        s1 = self.log.summarize()
        self.assertFalse(s1.cache_hit)
        self.assertEqual(s1.downgrades_blocked, 1)
        s2 = self.log.summarize()
        self.assertTrue(s2.cache_hit)

        cleared = self.log.invalidate_cache("cfg-log-v2")
        self.assertEqual(cleared, 1)
        s3 = self.log.summarize()
        self.assertFalse(s3.cache_hit)
        self.assertEqual(s3.config_hash, "cfg-log-v2")
        self.assertEqual(s3.total_receipts, 0)

    def test_append_invalidates_stale_summary_for_same_config_hash(self) -> None:
        self.log.append_receipt(
            query_id="Q1",
            normalized_query="M16",
            selected_chemistry="VINYL_ESTER",
            compat_allowed=True,
            reason_codes=("COMPATIBLE",),
            ood_rejected=False,
            blocked_downgrades=0,
        )
        self.assertEqual(self.log.summarize().total_receipts, 1)
        self.log.append_receipt(
            query_id="Q2",
            normalized_query="OOD",
            selected_chemistry="OOD_REJECTED",
            compat_allowed=False,
            reason_codes=("OOD_ENERGY_REJECTED",),
            ood_rejected=True,
            blocked_downgrades=0,
        )
        s_updated = self.log.summarize()
        self.assertFalse(s_updated.cache_hit)
        self.assertEqual(s_updated.total_receipts, 2)
        self.assertEqual(s_updated.ood_count, 1)


if __name__ == "__main__":
    unittest.main()
