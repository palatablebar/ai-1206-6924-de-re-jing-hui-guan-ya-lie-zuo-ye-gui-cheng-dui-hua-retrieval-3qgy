"""Tests for working-condition (工况) carry-over, inquiry modes, and issuance revalidation."""

import tempfile
import unittest
from pathlib import Path

from geothermal_well_rag import GeothermalRagOrchestrator
from geothermal_well_rag.frac_dialog_lexer import (
    INQUIRY_HISTORICAL_REVOKED,
    REGIME_PROCEDURE_SWITCH,
    REGIME_SAME_CONTEXT,
    REGIME_WELL_SWITCH,
    DialogTurn,
    FracDialogLexerService,
)
from geothermal_well_rag.well_clause_fuser import ClauseCorpusItem, WellClauseFuserService


def _field(working_condition: dict, name: str) -> dict:
    for f in working_condition["fields"]:
        if f["field_name"] == name:
            return f
    raise AssertionError(f"field {name} missing from working condition")


class TestWorkingConditionCarryOver(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.orch = GeothermalRagOrchestrator(db_path=Path(self._tmpdir.name) / "wc.sqlite3")
        self.op = self.orch.seed_data["principals"][0]

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_checklist_records_applied_working_condition(self) -> None:
        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=[
                {"turn_id": "t1", "raw_text": "RB-04 井东区回灌压裂，井底 128℃"},
                {"turn_id": "t2", "raw_text": "泵压上限是多少？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
        )
        self.assertEqual(res["grounding"]["decision"], "CHECKLIST_ISSUED")

        wc = res["working_condition"]
        self.assertEqual(wc["regime"], REGIME_SAME_CONTEXT)
        self.assertEqual(_field(wc, "well_id")["source"], "inherited")
        self.assertEqual(_field(wc, "well_id")["source_turn_id"], "t1")
        self.assertEqual(_field(wc, "temperature")["value"], "128.0 degC")
        self.assertEqual(_field(wc, "temperature")["source"], "inherited")

        # The issued checklist (grounding) and the tamper-evident ledger receipt both
        # state the working condition applied for this answer.
        self.assertEqual(res["grounding"]["working_condition"], wc)
        receipt_payload = res["ledger_receipt"]["payload"]
        self.assertEqual(receipt_payload["working_condition"], wc)
        self.assertEqual(receipt_payload["issuance_attempts"], 1)

    def test_same_procedure_followup_uses_carried_temp_and_decayed_terms(self) -> None:
        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=[
                {"turn_id": "t1", "raw_text": "RB-04 井东区回灌压裂，井底 128℃"},
                {"turn_id": "t2", "raw_text": "泵压上限是多少？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        lexer = res["lexer"]
        carried_temp = [q for q in lexer["carried_quantities"] if q["dimension"] == "temperature"]
        self.assertEqual(len(carried_temp), 1)
        self.assertTrue(carried_temp[0]["inherited"])
        self.assertAlmostEqual(carried_temp[0]["standard_value"], 128.0, places=4)
        self.assertAlmostEqual(carried_temp[0]["decay_weight"], 0.85, places=4)

        # Decayed history retrieval terms still feed the recall.
        hist = lexer["history_term_weights"]
        self.assertIn("rb-04", hist)
        self.assertAlmostEqual(hist["rb-04"], 0.85, places=4)
        self.assertTrue(any("回灌" in term for term in hist))

        # Recall stays anchored on the east-zone reinjection clause.
        self.assertEqual(res["fusion"]["hits"][0]["clause_id"], "CL-EAST-REINJ-02")
        self.assertIn("CL-EAST-REINJ-02", res["grounding"]["cited_clause_ids"])

    def test_procedure_switch_resets_procedure_scoped_conditions(self) -> None:
        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=[
                {"turn_id": "t1", "raw_text": "RB-04 井东区回灌，井底 128℃，泵压准备打到 38.5 MPa"},
                {"turn_id": "t2", "raw_text": "改做热刺激，限压多少？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        wc = res["working_condition"]
        self.assertEqual(wc["regime"], REGIME_PROCEDURE_SWITCH)

        # Well-scoped conditions are still inherited on the same well.
        self.assertEqual(_field(wc, "well_id")["source"], "inherited")
        self.assertEqual(_field(wc, "well_zone")["source"], "inherited")
        self.assertEqual(_field(wc, "temperature")["source"], "inherited")
        self.assertEqual(_field(wc, "operation")["source"], "explicit")

        # Procedure-scoped pressure is reset, not inherited; the checklist shows the drop.
        pressure_field = _field(wc, "pressure")
        self.assertEqual(pressure_field["source"], "reset")
        self.assertEqual(pressure_field["value"], "38.5 MPa")
        self.assertEqual(pressure_field["decay_weight"], 0.0)
        carried_pressure = [q for q in res["lexer"]["carried_quantities"] if q["dimension"] == "pressure"]
        self.assertEqual(carried_pressure, [])

        # Old-procedure vocabulary and stale operating coordinates leave the retrieval terms.
        hist = res["lexer"]["history_term_weights"]
        self.assertFalse(any("回灌" in term for term in hist))
        self.assertFalse(any(term.startswith("pressure:") for term in hist))
        self.assertFalse(any(term.startswith("flow_rate:") for term in hist))
        self.assertIn("rb-04", hist)

        # The reset stale pressure must not raise a phantom exceed-limit alarm.
        self.assertFalse(
            any("PRESSURE_EXCEEDS_LIMIT" in w for w in res["grounding"]["parameter_warnings"])
        )
        # Recall retargets the thermal-stimulation clause of the same well zone.
        self.assertIn("CL-EAST-THERM-01", res["grounding"]["cited_clause_ids"])

    def test_explicit_well_switch_drops_all_carried_conditions(self) -> None:
        lexer = FracDialogLexerService(carry_decay=0.85, max_history_turns=6)
        res = lexer.lex_conversation(
            [
                DialogTurn("t1", "RB-04 井东区回灌，井底 128℃"),
                DialogTurn("t2", "GR-07 井的泵压上限呢？"),
            ]
        )
        self.assertEqual(res.working_condition.regime, REGIME_WELL_SWITCH)
        self.assertEqual(res.well_ids, ("GR-07",))
        self.assertEqual(res.carried_quantities, ())
        self.assertEqual(res.history_term_weights, {})


class TestAbolishedLimitInquiry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.orch = GeothermalRagOrchestrator(db_path=Path(self._tmpdir.name) / "inq.sqlite3")
        self.op = self.orch.seed_data["principals"][0]

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_abolished_limit_inquiry_does_not_raise_exceed_alarm(self) -> None:
        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=["东区旧版已作废的回灌限压 42.0 MPa 是哪一条规程？"],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        self.assertEqual(res["inquiry_mode"], INQUIRY_HISTORICAL_REVOKED)
        self.assertEqual(res["grounding"]["decision"], "CHECKLIST_ISSUED")
        warnings = res["grounding"]["parameter_warnings"]
        self.assertFalse(any("PRESSURE_EXCEEDS_LIMIT" in w for w in warnings))
        self.assertTrue(any("HISTORICAL_REVOKED_LIMIT_INQUIRY" in w for w in warnings))
        # The answer cites the active successor clause, never the revoked one.
        self.assertIn("CL-EAST-REINJ-02", res["grounding"]["cited_clause_ids"])
        self.assertNotIn("CL-EAST-REINJ-01", res["grounding"]["cited_clause_ids"])

    def test_operating_request_quoting_old_value_still_alarms(self) -> None:
        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=["东区回灌旧版不是 42.0 MPa 吗，能按 42.0 MPa 打吗？"],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        self.assertEqual(res["inquiry_mode"], "NORMAL")
        self.assertTrue(
            any("PRESSURE_EXCEEDS_LIMIT" in w for w in res["grounding"]["parameter_warnings"])
        )

    def test_historical_mode_inherited_until_operating_request(self) -> None:
        res_hist = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=[
                {"turn_id": "t1", "raw_text": "东区旧版已作废的回灌限压 42.0 MPa 是哪一条？"},
                {"turn_id": "t2", "raw_text": "旧版排量 140.0 m3/h 呢？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        self.assertEqual(res_hist["inquiry_mode"], INQUIRY_HISTORICAL_REVOKED)
        self.assertFalse(
            any("FLOW_EXCEEDS_LIMIT" in w for w in res_hist["grounding"]["parameter_warnings"])
        )

        res_oper = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=[
                {"turn_id": "t1", "raw_text": "东区旧版已作废的回灌限压 42.0 MPa 是哪一条？"},
                {"turn_id": "t2", "raw_text": "那我能不能按 42.0 MPa 打？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
            record_ledger=False,
        )
        self.assertEqual(res_oper["inquiry_mode"], "NORMAL")
        self.assertTrue(
            any("PRESSURE_EXCEEDS_LIMIT" in w for w in res_oper["grounding"]["parameter_warnings"])
        )


class TestIssuanceRevalidation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.orch = GeothermalRagOrchestrator(db_path=Path(self._tmpdir.name) / "toctou.sqlite3")
        self.op = self.orch.seed_data["principals"][0]

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_concurrent_revoke_before_issuance_invalidates_stale_recall(self) -> None:
        fired: list[int] = []

        def revoke_once() -> None:
            if not fired:
                fired.append(1)
                self.orch.revoke_clause(
                    expected_version=1,
                    clause_id="CL-EAST-REINJ-02",
                    author="chief",
                    reason="concurrent revocation before issuance",
                )

        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=["RB-04 井东区回灌压裂泵压上限是多少？"],
            query_utc="2026-06-15T08:00:00Z",
            pre_issuance_hook=revoke_once,
        )
        # Stale v1 recall was discarded; the checklist was reissued on v2.
        self.assertEqual(res["issuance_attempts"], 2)
        self.assertEqual(res["edition_version"], 2)
        self.assertEqual(len(res["stale_recalls"]), 1)
        stale = res["stale_recalls"][0]
        self.assertEqual(stale["recalled_edition_version"], 1)
        self.assertIn("CL-EAST-REINJ-02", stale["invalidated_cited_clause_ids"])

        # The issued checklist and the ledger receipt never cite the withdrawn clause.
        self.assertNotIn("CL-EAST-REINJ-02", res["grounding"]["cited_clause_ids"])
        self.assertEqual(res["grounding"]["decision"], "CHECKLIST_ISSUED")
        receipt = res["ledger_receipt"]
        self.assertNotIn("CL-EAST-REINJ-02", receipt["cited_clause_ids"])
        self.assertEqual(receipt["payload"]["stale_recalls"], res["stale_recalls"])
        self.assertEqual(receipt["config_hash"], res["config_hash"])

    def test_persistent_concurrent_mutation_abstains_with_zero_citations(self) -> None:
        def republish_every_time() -> None:
            cur = self.orch.vault.get_active_edition()
            self.orch.publish_edition(
                expected_version=cur.version_num,
                edition_id=f"ED-RACE-{cur.version_num + 1}",
                clauses=[dict(c) for c in cur.clauses],
                effective_start_utc=cur.effective_start_utc,
                effective_end_utc=cur.effective_end_utc,
                author="racer",
                note="persistent concurrent republish",
            )

        res = self.orch.ask_checklist(
            operator_dict=self.op,
            turns=["RB-04 井东区回灌压裂泵压上限是多少？"],
            query_utc="2026-06-15T08:00:00Z",
            pre_issuance_hook=republish_every_time,
            max_issuance_attempts=3,
        )
        self.assertEqual(res["grounding"]["decision"], "ABSTAIN_EDITION_MUTATED")
        self.assertEqual(res["grounding"]["cited_clause_ids"], [])
        self.assertEqual(res["grounding"]["checklist_items"], [])
        self.assertEqual(res["issuance_attempts"], 3)
        self.assertEqual(len(res["stale_recalls"]), 3)
        self.assertTrue(
            any("EDITION_MUTATED_BEFORE_ISSUANCE" in w for w in res["grounding"]["parameter_warnings"])
        )
        # The abstaining receipt is anchored to the newest active edition and cites nothing.
        receipt = res["ledger_receipt"]
        self.assertEqual(receipt["verdict"], "ABSTAIN_EDITION_MUTATED")
        self.assertEqual(receipt["cited_clause_ids"], [])
        active = self.orch.vault.get_active_edition()
        self.assertEqual(receipt["config_hash"], active.config_hash)


class TestWeightedHistoryTermRetrieval(unittest.TestCase):
    def test_decayed_history_terms_shift_bm25_ranking(self) -> None:
        corpus = [
            ClauseCorpusItem(
                clause_id="CL-A",
                sop_id="SOP-A",
                well_zone="ZONE-EAST-REINJ",
                allowed_ops=("REINJECTION",),
                title="东区回灌泵压规范",
                body="东区回灌井泵压上限 35.5 MPa。",
                pressure_limit_mpa=35.5,
                temp_limit_degc=135.0,
                flow_limit_m3h=115.0,
            ),
            ClauseCorpusItem(
                clause_id="CL-B",
                sop_id="SOP-B",
                well_zone="ZONE-EAST-REINJ",
                allowed_ops=("REINJECTION",),
                title="东区回灌预冷规范",
                body="东区回灌井阶梯预冷防套管热应力。",
                pressure_limit_mpa=32.0,
                temp_limit_degc=130.0,
                flow_limit_m3h=100.0,
            ),
        ]
        fuser = WellClauseFuserService()
        plain = fuser.fuse_candidates(query_text="限压多少", corpus=corpus)
        boosted = fuser.fuse_candidates(
            query_text="限压多少",
            corpus=corpus,
            query_term_weights={"阶梯预冷": 0.85},
        )
        self.assertEqual(plain.hits[0].clause_id, "CL-A")
        self.assertEqual(boosted.hits[0].clause_id, "CL-B")
        self.assertIn("预冷", boosted.hits[0].matched_terms)


if __name__ == "__main__":
    unittest.main()
