"""Top-level orchestration pipeline wiring all eight independent anchor resin subpackages."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anchor_resin_query.anchor_lexicon_hub import AnchorLexiconHubService, PublishRequest
from anchor_resin_query.anchor_recall_probe import AnchorRecallProbeService, EvalCase
from anchor_resin_query.anchor_term_lexer import AnchorTermLexerService, TokenKind
from anchor_resin_query.cure_temp_norm import CureTempNormService
from anchor_resin_query.lexicon_sqlite import StaleVersionConflictError
from anchor_resin_query.mortar_alias_tree import MortarAliasTreeService
from anchor_resin_query.mortar_receipt_log import MortarReceiptLogService
from anchor_resin_query.resin_rank_cal import ResinRankCalService
from anchor_resin_query.wetbore_compat_gate import BoreholeCondition, WetboreCompatGateService


def _default_root() -> Path:
    return Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class PipelineConfig:
    """Runtime paths and calibration defaults for the anchor resin query pipeline."""

    policy_path: Path
    seed_path: Path
    db_path: Path
    receipt_export_path: Path
    allow_storage_fallback: bool = True

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> "PipelineConfig":
        root = base_dir or _default_root()
        return cls(
            policy_path=Path(os.environ.get("ANCHOR_POLICY_PATH", root / "configs/anchor_policy.json")),
            seed_path=Path(os.environ.get("ANCHOR_SEED_PATH", root / "configs/mortar_seed.json")),
            db_path=Path(os.environ.get("ANCHOR_DB_PATH", "/tmp/anchor_resin_query/lexicon.sqlite")),
            receipt_export_path=Path(
                os.environ.get("ANCHOR_RECEIPT_EXPORT", "/tmp/anchor_resin_query/receipts_export.json")
            ),
        )


def _load_json_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class AnchorQueryPipeline:
    """Coordinates query lexing, physical spec norm, alias rewriting, gating, calibration, and receipts."""

    def __init__(self, config: PipelineConfig | None = None) -> None:
        self.config = config or PipelineConfig.from_env()
        self.policy = _load_json_file(self.config.policy_path)
        self.seed = _load_json_file(self.config.seed_path)

        cal_cfg = self.policy.get("calibration") or {}
        temp_cfg = self.policy.get("temperature_range_c") or {}
        beam_cfg = self.policy.get("beam_search") or {}
        self.beam_cfg = beam_cfg

        self.lexer = AnchorTermLexerService(typo_map=self.seed.get("typo_corrections"))
        self.phys_norm = CureTempNormService(
            cure_curves=self._convert_cure_curves(self.seed.get("cure_curves_minutes") or {}),
            min_temp_c=float(temp_cfg.get("min", -10.0)),
            max_temp_c=float(temp_cfg.get("max", 40.0)),
        )
        self.alias_tree = MortarAliasTreeService.from_lexicon_payload(
            payload=self.seed,
            config_hash="bootstrap",
            min_structural_bond_mpa=float(beam_cfg.get("min_structural_bond_mpa", 18.0)),
        )
        self.compat_gate = WetboreCompatGateService(config_hash="bootstrap")
        self.rank_cal = ResinRankCalService(
            temperature=float(cal_cfg.get("default_temperature", 1.35)),
            energy_threshold=float(cal_cfg.get("helmholtz_energy_threshold", -1.25)),
            min_confidence=float(cal_cfg.get("min_calibrated_confidence", 0.42)),
        )
        self.receipt_log = MortarReceiptLogService(config_hash="bootstrap")
        self.lexicon_hub = AnchorLexiconHubService(
            db_path=self.config.db_path,
            alias_tree=self.alias_tree,
            compat_gate=self.compat_gate,
            receipt_log=self.receipt_log,
            allow_storage_fallback=self.config.allow_storage_fallback,
        )
        self.recall_probe = AnchorRecallProbeService()

        seed_payload = dict(self.seed)
        seed_payload["chemistry_rules"] = self.policy.get("chemistry_rules")
        self.lexicon_hub.ensure_seeded(
            edition_id=str(self.seed.get("edition_id", "cure-lexicon-v2026.12")),
            payload=seed_payload,
            effective_start_utc=str(self.seed.get("effective_start_utc", "2026-11-01T00:00:00Z")),
            effective_end_utc=str(self.seed.get("effective_end_utc", "2027-04-01T00:00:00Z")),
        )

    @staticmethod
    def _convert_cure_curves(raw_curves: dict[str, Any]) -> dict[str, dict[float, tuple[float, float]]]:
        converted: dict[str, dict[float, tuple[float, float]]] = {}
        for chem, points in raw_curves.items():
            converted[chem] = {
                float(t): (float(vals["gel"]), float(vals["cure"])) for t, vals in points.items()
            }
        return converted

    def process_query(
        self,
        *,
        raw_query: str,
        query_id: str = "Q-LIVE",
        borehole_state: str = "dry",
        orientation: str = "downward",
        timestamp: str = "2026-12-05T08:00:00Z",
        logits: list[float] | None = None,
    ) -> dict[str, Any]:
        """Execute full query correction, alias tree expansion, compatibility gate, calibration, and receipt."""
        if not raw_query or not raw_query.strip():
            raise ValueError("INVALID_QUERY: query text must be non-empty")
        if borehole_state.lower() not in {"dry", "wet", "flooded"}:
            raise ValueError(f"INVALID_BOREHOLE_STATE: {borehole_state}")
        if orientation.lower() not in {"downward", "horizontal", "overhead"}:
            raise ValueError(f"INVALID_ORIENTATION: {orientation}")

        edition = self.lexicon_hub.resolve_edition_for_query(query_id)
        if edition.config_hash != self.alias_tree.config_hash:
            self.alias_tree.reload_lexicon(edition.payload, edition.config_hash)

        lex_res = self.lexer.tokenize(raw_query)
        terms = self.lexer.extract_search_terms(
            lex_res,
            include_kinds={TokenKind.ANCHOR_SPEC, TokenKind.TEMPERATURE, TokenKind.FORCE, TokenKind.CJK_TERM, TokenKind.ASCII_TERM},
        )
        all_tokens = [t.normalized for t in lex_res.tokens]
        phys_spec = self.phys_norm.normalize_tokens(all_tokens)

        # Match CJK slang/material terms in alias graph
        matched_rewrites = []
        blocked_downgrades = []
        for tok in lex_res.tokens:
            if tok.kind in {TokenKind.CJK_TERM, TokenKind.ASCII_TERM} and tok.normalized in self.alias_tree.nodes:
                rw = self.alias_tree.expand_rewrites(
                    tok.normalized,
                    beam_width=int(self.beam_cfg.get("beam_width", 4)),
                    max_depth=int(self.beam_cfg.get("max_depth", 4)),
                    length_alpha=float(self.beam_cfg.get("length_alpha", 0.7)),
                    no_repeat_ngram_size=int(self.beam_cfg.get("no_repeat_ngram_size", 1)),
                )
                matched_rewrites.append(rw.to_dict())
                blocked_downgrades.extend(rw.blocked_downgrades)

        # Determine primary chemistry candidate from rewrite tree or fallback
        candidate_chem = "VINYL_ESTER"
        if matched_rewrites and matched_rewrites[0]["candidates"]:
            candidate_chem = matched_rewrites[0]["candidates"][0]["chemistry"]
        elif any(k in lex_res.normalized_query for k in ("环氧", "大红管", "双管")):
            candidate_chem = "EPOXY_HYBRID"
        elif any(k in lex_res.normalized_query for k in ("聚酯", "黄胶")):
            candidate_chem = "UNSATURATED_POLYESTER"
        elif any(k in lex_res.normalized_query for k in ("触变", "顶板", "流挂")):
            candidate_chem = "URETHANE_METHACRYLATE"

        eval_logits = logits if logits is not None else [6.2, 4.1, 2.0, -1.5]
        cal_out = self.rank_cal.score_and_calibrate(eval_logits)

        required_mpa = phys_spec.pullout.required_bond_mpa if phys_spec.pullout else 18.0
        eval_temp = phys_spec.temperature_c if phys_spec.temperature_c is not None else 20.0
        compat = self.compat_gate.evaluate(
            candidate_chem,
            BoreholeCondition(
                borehole_state=borehole_state,
                orientation=orientation,
                temperature_c=eval_temp,
                required_bond_mpa=required_mpa,
                structural_required=True,
                query_timestamp=timestamp,
            ),
        )

        final_chem = candidate_chem if compat.allowed else (compat.recommended_fallback or "BLOCKED")
        if cal_out.ood_verdict.is_ood:
            final_chem = "OOD_REJECTED"

        receipt = self.receipt_log.append_receipt(
            query_id=query_id,
            normalized_query=lex_res.normalized_query,
            selected_chemistry=final_chem,
            compat_allowed=compat.allowed and not cal_out.ood_verdict.is_ood,
            reason_codes=compat.reason_codes if not cal_out.ood_verdict.is_ood else (cal_out.ood_verdict.status,),
            ood_rejected=cal_out.ood_verdict.is_ood,
            blocked_downgrades=len(blocked_downgrades),
            config_hash=edition.config_hash,
        )

        return {
            "query_id": query_id,
            "edition": {"version": edition.version, "edition_id": edition.edition_id, "config_hash": edition.config_hash},
            "lexer": lex_res.to_dict(),
            "search_terms": terms,
            "physical_spec": phys_spec.to_dict(),
            "rewrite_trees": matched_rewrites,
            "blocked_downgrades": blocked_downgrades,
            "calibration": cal_out.to_dict(),
            "compatibility": compat.to_dict(),
            "final_chemistry": final_chem,
            "receipt": receipt.to_dict(),
        }


def run_standard_demo(config: PipelineConfig | None = None) -> dict[str, Any]:
    """Run end-to-end standard demo across sample queries, rollout, receipt export, and probe."""
    with tempfile.TemporaryDirectory(prefix="anchor_demo_") as tmp:
        tmp_dir = Path(tmp)
        cfg = config or PipelineConfig(
            policy_path=_default_root() / "configs/anchor_policy.json",
            seed_path=_default_root() / "configs/mortar_seed.json",
            db_path=tmp_dir / "lexicon.sqlite",
            receipt_export_path=tmp_dir / "receipts_export.json",
        )
        pipe = AnchorQueryPipeline(cfg)
        queries = json.loads((_default_root() / "sample_data/field_queries_mixed.json").read_text(encoding="utf-8"))
        eval_raw = json.loads((_default_root() / "sample_data/offline_eval_queries.json").read_text(encoding="utf-8"))

        results = []
        for q in queries[:4]:
            results.append(
                pipe.process_query(
                    raw_query=q["raw_query"],
                    query_id=q["query_id"],
                    borehole_state=q["borehole_state"],
                    orientation=q["orientation"],
                    timestamp=q["timestamp"],
                    logits=q["logits"],
                )
            )

        # Demonstrate lexicon canary + rollback invalidating caches
        v1_snap = pipe.lexicon_hub.snapshot()
        updated_payload = dict(pipe.seed)
        updated_payload["chemistry_rules"] = pipe.policy["chemistry_rules"]
        updated_payload["edition_id"] = "cure-lexicon-v2027.01-canary"
        canary_out = pipe.lexicon_hub.publish_canary(
            PublishRequest(
                edition_id="cure-lexicon-v2027.01-canary",
                expected_version=v1_snap.latest_version,
                payload=updated_payload,
                canary_ratio=0.25,
                actor="demo-runner",
                notes="winter field canary",
            )
        )
        rollback_out = pipe.lexicon_hub.rollback(
            target_version=v1_snap.active_version,
            expected_version=canary_out.version,
            actor="demo-runner",
            reason="restore baseline after canary verification",
        )

        export_out = pipe.receipt_log.export_json_atomic(cfg.receipt_export_path)
        probe_cases = [EvalCase.from_dict(c) for c in eval_raw["cases"][:2]]
        probe_report = pipe.recall_probe.evaluate_batch(probe_cases, k=int(eval_raw.get("k", 3)))

        return {
            "mode": "standard_demo",
            "processed_queries": results,
            "rollout_canary": canary_out.to_dict(),
            "rollout_rollback": rollback_out.to_dict(),
            "receipt_export": export_out.to_dict(),
            "chain_verification": pipe.receipt_log.verify_chain().to_dict(),
            "recall_probe": probe_report.to_dict(),
        }


def run_degraded_demo(config: PipelineConfig | None = None) -> dict[str, Any]:
    """Run dirty/degraded edge-case demonstration across all 8 subpackages."""
    with tempfile.TemporaryDirectory(prefix="anchor_degraded_") as tmp:
        tmp_dir = Path(tmp)
        blocker_file = tmp_dir / "blocker_file"
        blocker_file.write_text("regular-file-blocker", encoding="utf-8")

        cfg = config or PipelineConfig(
            policy_path=_default_root() / "configs/anchor_policy.json",
            seed_path=_default_root() / "configs/mortar_seed.json",
            db_path=blocker_file / "nested.sqlite",  # triggers safe fallback
            receipt_export_path=blocker_file / "receipts.json",
        )
        pipe = AnchorQueryPipeline(cfg)

        queries = json.loads((_default_root() / "sample_data/field_queries_mixed.json").read_text(encoding="utf-8"))
        editions_raw = json.loads((_default_root() / "sample_data/curing_lexicon_editions.json").read_text(encoding="utf-8"))
        eval_raw = json.loads((_default_root() / "sample_data/offline_eval_queries.json").read_text(encoding="utf-8"))

        extreme_res = pipe.process_query(
            raw_query=queries[4]["raw_query"],
            query_id=queries[4]["query_id"],
            borehole_state=queries[4]["borehole_state"],
            orientation=queries[4]["orientation"],
            timestamp=queries[4]["timestamp"],
            logits=queries[4]["logits"],
        )
        ood_res = pipe.process_query(
            raw_query=queries[5]["raw_query"],
            query_id=queries[5]["query_id"],
            borehole_state=queries[5]["borehole_state"],
            orientation=queries[5]["orientation"],
            timestamp=queries[5]["timestamp"],
            logits=queries[5]["logits"],
        )

        # Window overlap detection on mixed +08:00 and Z editions
        windows = [
            pipe.compat_gate.build_window(e["edition_id"], e["effective_start"], e["effective_end"])
            for e in editions_raw["editions"]
        ]
        overlaps = [c.to_dict() for c in pipe.compat_gate.detect_window_overlaps(windows)]

        # Optimistic lock conflict test
        stale_error = ""
        try:
            pipe.lexicon_hub.publish(
                PublishRequest(
                    edition_id="stale-attempt",
                    expected_version=0,
                    payload=pipe.seed,
                    actor="stale-worker",
                )
            )
        except StaleVersionConflictError as exc:
            stale_error = str(exc)

        # Unwritable receipt export fallback test
        export_fallback = pipe.receipt_log.export_json_atomic(blocker_file / "receipts.json")

        # Empty & all-negative probe test
        neg_cases = [EvalCase.from_dict(c) for c in eval_raw["all_negative_bucket"]]
        neg_report = pipe.recall_probe.evaluate_batch(neg_cases, k=3)
        mixed_cases = [EvalCase.from_dict(c) for c in eval_raw["cases"]]
        mixed_report = pipe.recall_probe.evaluate_batch(mixed_cases, k=3)

        return {
            "mode": "degraded_demo",
            "storage_degraded": pipe.lexicon_hub.snapshot().to_dict(),
            "extreme_logits_query": extreme_res,
            "ood_plumbing_query": ood_res,
            "window_overlap_conflicts": overlaps,
            "stale_version_rejected": stale_error,
            "unwritable_export_fallback": export_fallback.to_dict(),
            "all_negative_probe": neg_report.to_dict(),
            "mixed_edge_probe": mixed_report.to_dict(),
        }
