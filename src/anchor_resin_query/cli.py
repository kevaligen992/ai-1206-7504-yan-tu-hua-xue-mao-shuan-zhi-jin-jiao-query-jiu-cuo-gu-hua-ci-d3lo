"""Structured CLI entrypoints for anchor_resin_query."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from anchor_resin_query.anchor_lexicon_hub import PublishRequest
from anchor_resin_query.anchor_recall_probe import EvalCase
from anchor_resin_query.pipeline import (
    AnchorQueryPipeline,
    PipelineConfig,
    run_degraded_demo,
    run_standard_demo,
)


def _emit_json(payload: dict[str, Any], exit_code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m anchor_resin_query.cli",
        description="Geotechnical chemical anchor and rebar adhesive query rewrite & curing lexicon CLI",
    )
    parser.add_argument("--db-path", help="Override SQLite WAL lexicon path")
    parser.add_argument("--policy-path", help="Override anchor_policy.json path")
    parser.add_argument("--seed-path", help="Override mortar_seed.json path")

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run full standard demonstration across all 8 subpackages")
    sub.add_parser("degraded", help="Run dirty-input, OOD, conflict, and unwritable-path fallback demo")

    rw = sub.add_parser("rewrite", help="Rewrite and validate a single site anchor/resin query")
    rw.add_argument("--query", required=True, help="Raw site query string")
    rw.add_argument("--query-id", default="Q-CLI-001", help="Query identifier")
    rw.add_argument("--wetbore", default="dry", choices=["dry", "wet", "flooded"], help="Borehole moisture state")
    rw.add_argument("--orientation", default="downward", choices=["downward", "horizontal", "overhead"])
    rw.add_argument("--timestamp", default="2026-12-05T08:00:00Z", help="UTC/offset ISO timestamp")
    rw.add_argument("--logits", help="Optional comma-separated candidate logits (e.g. '6.2,4.1,2.0,-1.5')")

    lex = sub.add_parser("lexicon", help="Manage SQLite WAL curing lexicon editions")
    lex_sub = lex.add_subparsers(dest="lex_action", required=True)
    lex_sub.add_parser("status", help="Show active/canary snapshot and history")

    lex_pub = lex_sub.add_parser("publish", help="Publish a new curing lexicon edition")
    lex_pub.add_argument("--edition-id", required=True)
    lex_pub.add_argument("--expected-version", type=int, required=True)
    lex_pub.add_argument("--payload-file", help="Optional JSON payload file; defaults to seed payload")
    lex_pub.add_argument("--actor", default="cli-operator")
    lex_pub.add_argument("--notes", default="")

    lex_can = lex_sub.add_parser("canary", help="Launch a canary lexicon edition")
    lex_can.add_argument("--edition-id", required=True)
    lex_can.add_argument("--expected-version", type=int, required=True)
    lex_can.add_argument("--canary-ratio", type=float, default=0.25)
    lex_can.add_argument("--payload-file")
    lex_can.add_argument("--actor", default="cli-operator")

    lex_rb = lex_sub.add_parser("rollback", help="Roll back active lexicon to target version")
    lex_rb.add_argument("--target-version", type=int, required=True)
    lex_rb.add_argument("--expected-version", type=int, required=True)
    lex_rb.add_argument("--actor", default="cli-operator")
    lex_rb.add_argument("--reason", default="")

    prb = sub.add_parser("probe", help="Run offline ranking probe (MRR, NDCG@k, Recall@k)")
    prb.add_argument("--input", required=True, help="Path to offline evaluation JSON cases")
    prb.add_argument("--k", type=int, default=3, help="Cutoff rank k")

    return parser


def _resolve_config(args: argparse.Namespace) -> PipelineConfig:
    base = PipelineConfig.from_env()
    return PipelineConfig(
        policy_path=Path(args.policy_path) if args.policy_path else base.policy_path,
        seed_path=Path(args.seed_path) if args.seed_path else base.seed_path,
        db_path=Path(args.db_path) if args.db_path else base.db_path,
        receipt_export_path=base.receipt_export_path,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    cfg = _resolve_config(args)

    try:
        if args.command == "demo":
            return _emit_json(run_standard_demo(cfg if args.db_path else None))
        if args.command == "degraded":
            return _emit_json(run_degraded_demo(cfg if args.db_path else None))

        pipe = AnchorQueryPipeline(cfg)

        if args.command == "rewrite":
            logits = None
            if args.logits:
                logits = [float(x.strip()) for x in args.logits.split(",") if x.strip()]
            res = pipe.process_query(
                raw_query=args.query,
                query_id=args.query_id,
                borehole_state=args.wetbore,
                orientation=args.orientation,
                timestamp=args.timestamp,
                logits=logits,
            )
            return _emit_json(res)

        if args.command == "lexicon":
            if args.lex_action == "status":
                return _emit_json(pipe.lexicon_hub.history())
            if args.lex_action in {"publish", "canary"}:
                payload = (
                    json.loads(Path(args.payload_file).read_text(encoding="utf-8"))
                    if args.payload_file
                    else dict(pipe.seed, chemistry_rules=pipe.policy.get("chemistry_rules"))
                )
                req = PublishRequest(
                    edition_id=args.edition_id,
                    expected_version=args.expected_version,
                    payload=payload,
                    canary_ratio=getattr(args, "canary_ratio", 1.0),
                    actor=args.actor,
                    notes=getattr(args, "notes", ""),
                )
                out = (
                    pipe.lexicon_hub.publish(req)
                    if args.lex_action == "publish"
                    else pipe.lexicon_hub.publish_canary(req)
                )
                return _emit_json(out.to_dict())
            if args.lex_action == "rollback":
                out = pipe.lexicon_hub.rollback(
                    target_version=args.target_version,
                    expected_version=args.expected_version,
                    actor=args.actor,
                    reason=args.reason,
                )
                return _emit_json(out.to_dict())

        if args.command == "probe":
            raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
            cases = [EvalCase.from_dict(c) for c in raw.get("cases") or []]
            report = pipe.recall_probe.evaluate_batch(cases, k=args.k)
            return _emit_json(report.to_dict())

    except Exception as exc:
        return _emit_json({"error": type(exc).__name__, "detail": str(exc)}, exit_code=1)

    return 1


if __name__ == "__main__":
    sys.exit(main())
