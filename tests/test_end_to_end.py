"""End-to-end tests covering pipeline, CLI subcommands, and ThreadingHTTPServer endpoints."""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from anchor_resin_query.pipeline import (
    AnchorQueryPipeline,
    PipelineConfig,
    run_degraded_demo,
    run_standard_demo,
)
from anchor_resin_query.server import create_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEnd(unittest.TestCase):
    def test_standard_and_degraded_demos_execute_cleanly(self) -> None:
        std = run_standard_demo()
        self.assertEqual(std["mode"], "standard_demo")
        self.assertEqual(len(std["processed_queries"]), 4)
        self.assertTrue(std["chain_verification"]["valid"])
        self.assertTrue(std["receipt_export"]["ok"])

        deg = run_degraded_demo()
        self.assertEqual(deg["mode"], "degraded_demo")
        self.assertTrue(deg["storage_degraded"]["degraded_storage"])
        self.assertTrue(deg["ood_plumbing_query"]["calibration"]["ood_verdict"]["is_ood"])
        self.assertEqual(len(deg["window_overlap_conflicts"]), 1)
        self.assertIn("STALE_VERSION_CONFLICT", deg["stale_version_rejected"])
        self.assertEqual(deg["unwritable_export_fallback"]["status"], "EXPORT_WRITE_FAILED_DEGRADED")
        self.assertEqual(deg["all_negative_probe"]["bucket_status"], "ALL_NEGATIVE_BUCKET")

    def test_cli_subcommands_demo_rewrite_lexicon_probe(self) -> None:
        env = {"PYTHONPATH": str(PROJECT_ROOT / "src")}
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.sqlite"

            r_rw = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "anchor_resin_query.cli",
                    "--db-path",
                    str(db_path),
                    "--policy-path",
                    str(PROJECT_ROOT / "configs/anchor_policy.json"),
                    "--seed-path",
                    str(PROJECT_ROOT / "configs/mortar_seed.json"),
                    "rewrite",
                    "--query",
                    "\ufeffＭ１６\u200b 湿孔 玻璃管胶 －５℃ 28kN",
                    "--wetbore",
                    "wet",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            rw_data = json.loads(r_rw.stdout)
            self.assertEqual(rw_data["final_chemistry"], "VINYL_ESTER")
            self.assertTrue(rw_data["lexer"]["all_spans_valid"])

            r_lex = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "anchor_resin_query.cli",
                    "--db-path",
                    str(db_path),
                    "--policy-path",
                    str(PROJECT_ROOT / "configs/anchor_policy.json"),
                    "--seed-path",
                    str(PROJECT_ROOT / "configs/mortar_seed.json"),
                    "lexicon",
                    "status",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            lex_data = json.loads(r_lex.stdout)
            self.assertEqual(lex_data["snapshot"]["active_version"], 1)

            r_probe = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "anchor_resin_query.cli",
                    "--db-path",
                    str(db_path),
                    "--policy-path",
                    str(PROJECT_ROOT / "configs/anchor_policy.json"),
                    "--seed-path",
                    str(PROJECT_ROOT / "configs/mortar_seed.json"),
                    "probe",
                    "--input",
                    str(PROJECT_ROOT / "sample_data/offline_eval_queries.json"),
                    "--k",
                    "3",
                ],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            probe_data = json.loads(r_probe.stdout)
            self.assertEqual(probe_data["bucket_status"], "OK")
            self.assertEqual(probe_data["empty_relevant_count"], 1)
            self.assertEqual(probe_data["empty_prediction_count"], 1)

    def test_http_server_healthz_routes_rewrite_and_400_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                policy_path=PROJECT_ROOT / "configs/anchor_policy.json",
                seed_path=PROJECT_ROOT / "configs/mortar_seed.json",
                db_path=Path(tmp) / "http.sqlite",
                receipt_export_path=Path(tmp) / "receipts.json",
            )
            srv = create_server(host="127.0.0.1", port=0, config=cfg)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))
                    paths = {r["path"] for r in routes["routes"]}
                    self.assertIn("/api/query/rewrite", paths)
                    self.assertIn("/api/lexicon/publish", paths)

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/query/rewrite",
                    data=json.dumps(
                        {
                            "query": "M24 积水孔 大红管 -5°C 60kN",
                            "borehole_state": "flooded",
                            "orientation": "horizontal",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    rw = json.loads(resp.read().decode("utf-8"))
                    self.assertFalse(rw["compatibility"]["allowed"])
                    self.assertIn("FLOODED_HOLE_BLOCKED", rw["compatibility"]["reason_codes"])
                    self.assertEqual(rw["final_chemistry"], "VINYL_ESTER")

                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/query/rewrite",
                    data=json.dumps({"query": "   "}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_pipeline_deterministic_replay_on_mixed_sample_queries(self) -> None:
        queries = json.loads((PROJECT_ROOT / "sample_data/field_queries_mixed.json").read_text(encoding="utf-8"))
        outputs = []
        for _ in range(2):
            with tempfile.TemporaryDirectory() as tmp:
                cfg = PipelineConfig(
                    policy_path=PROJECT_ROOT / "configs/anchor_policy.json",
                    seed_path=PROJECT_ROOT / "configs/mortar_seed.json",
                    db_path=Path(tmp) / "replay.sqlite",
                    receipt_export_path=Path(tmp) / "receipts.json",
                )
                pipe = AnchorQueryPipeline(cfg)
                run_res = [
                    pipe.process_query(
                        raw_query=q["raw_query"],
                        query_id=q["query_id"],
                        borehole_state=q["borehole_state"],
                        orientation=q["orientation"],
                        timestamp=q["timestamp"],
                        logits=q["logits"],
                    )["final_chemistry"]
                    for q in queries
                ]
                outputs.append(run_res)
        self.assertEqual(outputs[0], outputs[1])

    def test_http_lexicon_publish_conflict_returns_409(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                policy_path=PROJECT_ROOT / "configs/anchor_policy.json",
                seed_path=PROJECT_ROOT / "configs/mortar_seed.json",
                db_path=Path(tmp) / "http_conflict.sqlite",
                receipt_export_path=Path(tmp) / "receipts.json",
            )
            srv = create_server(host="127.0.0.1", port=0, config=cfg)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                stale_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/lexicon/publish",
                    data=json.dumps({"edition_id": "stale-ed", "expected_version": 0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(stale_req, timeout=3)
                self.assertEqual(ctx.exception.code, 409)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_http_malformed_json_returns_400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                policy_path=PROJECT_ROOT / "configs/anchor_policy.json",
                seed_path=PROJECT_ROOT / "configs/mortar_seed.json",
                db_path=Path(tmp) / "http_bad.sqlite",
                receipt_export_path=Path(tmp) / "receipts.json",
            )
            srv = create_server(host="127.0.0.1", port=0, config=cfg)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/probe/evaluate",
                    data=b"{not-valid-json",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=3)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
