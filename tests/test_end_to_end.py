"""End-to-end integration tests across orchestrator, CLI, HTTP API, and edition invalidation."""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from geothermal_well_rag import GeothermalRagOrchestrator
from geothermal_well_rag.api_server import create_http_server
from geothermal_well_rag.cli import main as cli_main


class TestEndToEndGeothermalRag(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)
        self.db_path = self.tmp / "e2e.sqlite3"
        self.orch = GeothermalRagOrchestrator(db_path=self.db_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_cross_three_module_cache_invalidation_on_edition_publish_and_rollback(self) -> None:
        op_east = self.orch.seed_data["principals"][0]
        r1 = self.orch.ask_checklist(
            operator_dict=op_east,
            turns=["RB-04 井东区回灌压裂泵压上限是多少？"],
            query_utc="2026-06-15T08:00:00Z",
        )
        self.assertEqual(r1["grounding"]["decision"], "CHECKLIST_ISSUED")
        self.assertIn("CL-EAST-REINJ-02", r1["grounding"]["cited_clause_ids"])
        self.assertNotIn("CL-EAST-REINJ-01", r1["grounding"]["cited_clause_ids"])

        # Warm ledger cache
        self.orch.ledger.list_receipts(limit=10, config_hash=r1["config_hash"])
        self.assertGreaterEqual(self.orch.acl_pruner.cache_stats()["cached_entries"], 1)
        self.assertGreaterEqual(self.orch.rev_resolver.cache_stats()["cached_entries"], 1)
        self.assertGreaterEqual(self.orch.ledger.cache_stats()["cached_entries"], 1)

        # Revoke CL-EAST-REINJ-02 -> v2 must broadcast invalidation to all 3 modules
        rev_mut = self.orch.revoke_clause(expected_version=1, clause_id="CL-EAST-REINJ-02", author="chief")
        self.assertEqual(rev_mut.edition.version_num, 2)
        self.assertEqual(self.orch.acl_pruner.active_config_hash, rev_mut.edition.config_hash)
        self.assertEqual(self.orch.rev_resolver.active_config_hash, rev_mut.edition.config_hash)
        self.assertEqual(self.orch.ledger.active_config_hash, rev_mut.edition.config_hash)
        self.assertEqual(self.orch.acl_pruner.cache_stats()["cached_entries"], 0)
        self.assertEqual(self.orch.rev_resolver.cache_stats()["cached_entries"], 0)
        self.assertEqual(self.orch.ledger.cache_stats()["cached_entries"], 0)

        # Query after revocation must NEVER cite CL-EAST-REINJ-02
        r2 = self.orch.ask_checklist(
            operator_dict=op_east,
            turns=["RB-04 井东区回灌压裂泵压上限是多少？"],
            query_utc="2026-06-15T08:00:00Z",
        )
        self.assertNotIn("CL-EAST-REINJ-02", r2["grounding"]["cited_clause_ids"])

        # Rollback to v1 restores CL-EAST-REINJ-02
        rb_mut = self.orch.rollback_edition(expected_version=2, target_version=1, author="chief")
        self.assertEqual(rb_mut.edition.version_num, 3)
        r3 = self.orch.ask_checklist(
            operator_dict=op_east,
            turns=["RB-04 井东区回灌压裂泵压上限是多少？"],
            query_utc="2026-06-15T08:00:00Z",
        )
        self.assertIn("CL-EAST-REINJ-02", r3["grounding"]["cited_clause_ids"])

    def test_pre_retrieval_acl_zero_leakage_across_zones(self) -> None:
        op_south = self.orch.seed_data["principals"][1]
        res = self.orch.ask_checklist(
            operator_dict=op_south,
            turns=["请给出先导试验井区高温酸化预处理 72 MPa 泵压规范"],
            query_utc="2026-06-15T08:00:00Z",
        )
        self.assertEqual(res["grounding"]["decision"], "ABSTAIN_OOD")
        self.assertEqual(res["grounding"]["cited_clause_ids"], [])
        self.assertNotIn("CL-PILOT-ACID-01", res["acl_prune"]["permitted_clause_ids"])

    def test_dirty_multiturn_query_pipeline_warns_on_excess_pressure(self) -> None:
        op_east = self.orch.seed_data["principals"][0]
        res = self.orch.ask_checklist(
            operator_dict=op_east,
            turns=[
                "\ufeffＲＢ－０４井\u200b东区回灌压裂，井底１２８℃、泵压准备打到３８５ｂａｒ🔥？",
                "改用１８００Ｌ／ｍｉｎ排量，能按 38.5 MPa 泵压打吗？",
            ],
            query_utc="2026-06-15T08:00:00+08:00",
        )
        self.assertEqual(res["grounding"]["decision"], "CHECKLIST_ISSUED")
        self.assertEqual(res["grounding"]["revoked_citation_count"], 0)
        self.assertTrue(any("PRESSURE_EXCEEDS_LIMIT" in w for w in res["grounding"]["parameter_warnings"]))

    def test_demo_and_degraded_modes_run_cleanly(self) -> None:
        demo_out = self.orch.run_demo()
        self.assertEqual(demo_out["checklist_decision"], "CHECKLIST_ISSUED")
        self.assertTrue(demo_out["eval_summary"]["zero_leakage_pass"])
        self.assertTrue(demo_out["ledger_verification"]["valid"])

        deg_out = self.orch.run_degraded()
        self.assertEqual(len(deg_out["scenarios"]), 3)
        self.assertTrue(len(deg_out["cycle_paths"]) >= 1)
        self.assertTrue(len(deg_out["overlap_conflicts"]) >= 1)

    def test_http_api_server_health_query_and_optimistic_conflict(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, orchestrator=self.orch)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            health = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(health["status"], "ok")

            # Query endpoint
            req_body = json.dumps(
                {
                    "operator": self.orch.seed_data["principals"][0],
                    "turns": ["东区回灌压裂泵压上限"],
                }
            ).encode("utf-8")
            conn.request("POST", "/api/rag/query", body=req_body, headers={"Content-Type": "application/json"})
            q_resp = conn.getresponse()
            self.assertEqual(q_resp.status, 200)
            q_data = json.loads(q_resp.read().decode("utf-8"))
            self.assertEqual(q_data["grounding"]["decision"], "CHECKLIST_ISSUED")

            # Stale version conflict returns 409
            stale_body = json.dumps({"expected_version": 999, "clause_id": "CL-EAST-REINJ-02"}).encode("utf-8")
            conn.request("POST", "/api/editions/revoke", body=stale_body, headers={"Content-Type": "application/json"})
            c_resp = conn.getresponse()
            self.assertEqual(c_resp.status, 409)
            c_resp.read()
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_export_and_verify_ledger(self) -> None:
        export_path = self.tmp / "cli_ledger.json"
        rc_demo = cli_main(["--db-path", str(self.db_path), "demo"])
        self.assertEqual(rc_demo, 0)
        rc_verify = cli_main(["--db-path", str(self.db_path), "ledger", "verify"])
        self.assertEqual(rc_verify, 0)
        rc_exp = cli_main(["--db-path", str(self.db_path), "ledger", "export", "--output", str(export_path)])
        self.assertEqual(rc_exp, 0)
        self.assertTrue(export_path.is_file())


if __name__ == "__main__":
    unittest.main()
