"""Standard library ThreadingHTTPServer exposing anchor_resin_query JSON API."""

from __future__ import annotations

import argparse
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from anchor_resin_query.anchor_lexicon_hub import PublishRequest
from anchor_resin_query.anchor_recall_probe import EvalCase
from anchor_resin_query.lexicon_sqlite import StaleVersionConflictError
from anchor_resin_query.pipeline import AnchorQueryPipeline, PipelineConfig
from anchor_resin_query.wetbore_compat_gate import BoreholeCondition

ROUTE_TABLE: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service liveness and active lexicon hash"},
    {"method": "GET", "path": "/routes", "summary": "List registered HTTP JSON endpoints"},
    {"method": "GET", "path": "/api/lexicon/state", "summary": "Active/canary lexicon state and cache telemetry"},
    {"method": "GET", "path": "/api/receipts", "summary": "Hash-chained audit receipt ledger and verification"},
    {"method": "POST", "path": "/api/query/rewrite", "summary": "Normalize query, expand alias tree, check compat & calibrate"},
    {"method": "POST", "path": "/api/compat/check", "summary": "Evaluate wet-borehole/overhead & UTC half-open window"},
    {"method": "POST", "path": "/api/lexicon/publish", "summary": "Publish or canary lexicon edition with optimistic lock"},
    {"method": "POST", "path": "/api/lexicon/rollback", "summary": "Roll back active lexicon edition with optimistic lock"},
    {"method": "POST", "path": "/api/probe/evaluate", "summary": "Compute offline MRR, NDCG@k, Recall@k with safe status codes"},
)


class AnchorHTTPRequestHandler(BaseHTTPRequestHandler):
    """HTTP JSON handler dispatching requests to the AnchorQueryPipeline."""

    pipeline: AnchorQueryPipeline  # attached by factory

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length")
        if not length_header:
            raise ValueError("MISSING_BODY: Content-Length header is required")
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("INVALID_CONTENT_LENGTH") from exc
        if length <= 0 or length > 2_000_000:
            raise ValueError("INVALID_BODY_SIZE")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"MALFORMED_JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("INVALID_JSON_OBJECT: body must be a JSON object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            snap = self.pipeline.lexicon_hub.snapshot()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "anchor_resin_query",
                    "active_version": snap.active_version,
                    "active_edition_id": snap.active_edition_id,
                    "config_hash": snap.active_config_hash,
                    "degraded_storage": snap.degraded_storage,
                },
            )
            return
        if path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_TABLE)})
            return
        if path == "/api/lexicon/state":
            history = self.pipeline.lexicon_hub.history()
            history["caches"] = {
                "mortar_alias_tree": self.pipeline.alias_tree.cache_stats(),
                "wetbore_compat_gate": self.pipeline.compat_gate.cache_stats(),
                "mortar_receipt_log": self.pipeline.receipt_log.cache_stats(),
            }
            self._send_json(HTTPStatus.OK, history)
            return
        if path == "/api/receipts":
            self._send_json(
                HTTPStatus.OK,
                {
                    "summary": self.pipeline.receipt_log.summarize().to_dict(),
                    "chain_verification": self.pipeline.receipt_log.verify_chain().to_dict(),
                    "receipts": [e.to_dict() for e in self.pipeline.receipt_log.entries()],
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_REQUEST", "detail": str(exc)})
            return

        try:
            if path == "/api/query/rewrite":
                raw_query = body.get("query")
                if not isinstance(raw_query, str) or not raw_query.strip():
                    raise ValueError("MISSING_QUERY: 'query' must be a non-empty string")
                logits = body.get("logits")
                if logits is not None:
                    if not isinstance(logits, list) or not all(isinstance(x, (int, float)) for x in logits):
                        raise ValueError("INVALID_LOGITS: 'logits' must be a numeric list")
                    logits = [float(x) for x in logits]
                res = self.pipeline.process_query(
                    raw_query=raw_query,
                    query_id=str(body.get("query_id", "Q-HTTP")),
                    borehole_state=str(body.get("borehole_state", "dry")),
                    orientation=str(body.get("orientation", "downward")),
                    timestamp=str(body.get("timestamp", "2026-12-05T08:00:00Z")),
                    logits=logits,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/compat/check":
                chemistry = body.get("chemistry")
                if not isinstance(chemistry, str) or not chemistry.strip():
                    raise ValueError("MISSING_CHEMISTRY")
                cond = BoreholeCondition(
                    borehole_state=str(body.get("borehole_state", "dry")),
                    orientation=str(body.get("orientation", "downward")),
                    temperature_c=float(body.get("temperature_c", 20.0)),
                    required_bond_mpa=float(body.get("required_bond_mpa", 18.0)),
                    structural_required=bool(body.get("structural_required", True)),
                    query_timestamp=str(body.get("timestamp", "2026-12-05T08:00:00Z")),
                )
                decision = self.pipeline.compat_gate.evaluate(chemistry, cond)
                self._send_json(HTTPStatus.OK, decision.to_dict())
                return

            if path == "/api/lexicon/publish":
                edition_id = body.get("edition_id")
                if not isinstance(edition_id, str) or not edition_id.strip():
                    raise ValueError("MISSING_EDITION_ID")
                if "expected_version" not in body:
                    raise ValueError("MISSING_EXPECTED_VERSION")
                payload = body.get("payload") or dict(
                    self.pipeline.seed,
                    chemistry_rules=self.pipeline.policy.get("chemistry_rules"),
                )
                req = PublishRequest(
                    edition_id=edition_id,
                    expected_version=int(body["expected_version"]),
                    payload=payload,
                    effective_start_utc=str(body.get("effective_start_utc", "2026-11-01T00:00:00Z")),
                    effective_end_utc=str(body.get("effective_end_utc", "2027-04-01T00:00:00Z")),
                    canary_ratio=float(body.get("canary_ratio", 1.0)),
                    actor=str(body.get("actor", "api-client")),
                    notes=str(body.get("notes", "")),
                )
                action = str(body.get("action", "publish"))
                out = (
                    self.pipeline.lexicon_hub.publish_canary(req)
                    if action == "canary"
                    else self.pipeline.lexicon_hub.publish(req)
                )
                self._send_json(HTTPStatus.OK, out.to_dict())
                return

            if path == "/api/lexicon/rollback":
                if "target_version" not in body or "expected_version" not in body:
                    raise ValueError("MISSING_VERSION_FIELDS")
                out = self.pipeline.lexicon_hub.rollback(
                    target_version=int(body["target_version"]),
                    expected_version=int(body["expected_version"]),
                    actor=str(body.get("actor", "api-client")),
                    reason=str(body.get("reason", "")),
                )
                self._send_json(HTTPStatus.OK, out.to_dict())
                return

            if path == "/api/probe/evaluate":
                raw_cases = body.get("cases")
                if not isinstance(raw_cases, list):
                    raise ValueError("INVALID_CASES: 'cases' must be a list")
                k = int(body.get("k", 5))
                cases = [EvalCase.from_dict(c) for c in raw_cases]
                report = self.pipeline.recall_probe.evaluate_batch(cases, k=k)
                self._send_json(HTTPStatus.OK, report.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})

        except StaleVersionConflictError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": "CONFLICT", "detail": str(exc)})
        except (ValueError, TypeError, KeyError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_REQUEST", "detail": str(exc)})


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    config: PipelineConfig | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance ready for serve_forever()."""
    pipeline = AnchorQueryPipeline(config)

    class BoundHandler(AnchorHTTPRequestHandler):
        pass

    BoundHandler.pipeline = pipeline
    return ThreadingHTTPServer((host, port), BoundHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="anchor_resin_query HTTP JSON server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = create_server(host=args.host, port=args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
