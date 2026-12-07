"""Unit tests for well_rag_eval subpackage."""

import unittest

from geothermal_well_rag.well_rag_eval import (
    EvalCasePrediction,
    EvalQueryCase,
    EvalStatusCode,
    WellRagEvalService,
)


class TestWellRagEval(unittest.TestCase):
    def setUp(self) -> None:
        self.evaluator = WellRagEvalService()

    def test_empty_relevant_and_all_negative_zero_division_guard(self) -> None:
        cases = [
            EvalQueryCase(
                case_id="C-EMPTY-REL",
                operator_id="op1",
                allowed_zones=("ZONE-EAST-REINJ",),
                clearance_level=2,
                certified_ops=("REINJECTION",),
                turns=("无关杂音问题",),
                expected_clause_ids=(),
                is_ood_case=True,
            ),
            EvalQueryCase(
                case_id="C-ALL-NEG",
                operator_id="op1",
                allowed_zones=("ZONE-EAST-REINJ",),
                clearance_level=2,
                certified_ops=("REINJECTION",),
                turns=("东区回灌压力",),
                expected_clause_ids=("CL-EAST-02",),
            ),
            EvalQueryCase(
                case_id="C-EMPTY-PRED",
                operator_id="op1",
                allowed_zones=("ZONE-EAST-REINJ",),
                clearance_level=2,
                certified_ops=("REINJECTION",),
                turns=("北区压裂",),
                expected_clause_ids=("CL-NORTH-02",),
            ),
        ]
        preds = [
            EvalCasePrediction("C-EMPTY-REL", (), (), 0, 0, True),
            EvalCasePrediction("C-ALL-NEG", ("CL-OTHER",), ("CL-OTHER",), 1, 1, False),
            EvalCasePrediction("C-EMPTY-PRED", (), (), 0, 0, False),
        ]
        summary = self.evaluator.evaluate_predictions(cases, preds, k=5)
        self.assertEqual(summary.empty_relevant_count, 1)
        self.assertEqual(summary.all_negative_bucket_count, 1)
        self.assertEqual(summary.empty_prediction_count, 1)
        self.assertEqual(summary.macro_recall_at_k, 0.0)
        self.assertEqual(summary.ood_rejection_accuracy, 1.0)
        statuses = {m.case_id: m.status_code for m in summary.case_metrics}
        self.assertEqual(statuses["C-EMPTY-REL"], EvalStatusCode.EMPTY_RELEVANT_SET)
        self.assertEqual(statuses["C-ALL-NEG"], EvalStatusCode.ALL_NEGATIVE_BUCKET)
        self.assertEqual(statuses["C-EMPTY-PRED"], EvalStatusCode.EMPTY_PREDICTIONS)

    def test_empty_suite_returns_safe_zeros(self) -> None:
        summary = self.evaluator.evaluate_predictions([], [])
        self.assertEqual(summary.total_cases, 0)
        self.assertTrue(summary.zero_leakage_pass)
        self.assertEqual(summary.macro_recall_at_k, 0.0)

    def test_perfect_recall_and_citation_precision(self) -> None:
        case = EvalQueryCase(
            case_id="C-OK",
            operator_id="op1",
            allowed_zones=("ZONE-EAST-REINJ",),
            clearance_level=3,
            certified_ops=("REINJECTION",),
            turns=("东区回灌限压",),
            expected_clause_ids=("CL-EAST-02",),
            forbidden_clause_ids=("CL-EAST-01",),
        )
        pred = EvalCasePrediction("C-OK", ("CL-EAST-02",), ("CL-EAST-02",), 1, 1, False)
        summary = self.evaluator.evaluate_predictions([case], [pred])
        self.assertEqual(summary.macro_recall_at_k, 1.0)
        self.assertEqual(summary.macro_citation_precision, 1.0)
        self.assertEqual(summary.citation_verification_rate, 1.0)
        self.assertTrue(summary.zero_leakage_pass)

    def test_acl_and_revoked_leak_detected(self) -> None:
        case = EvalQueryCase(
            case_id="C-LEAK",
            operator_id="op1",
            allowed_zones=("ZONE-EAST-REINJ",),
            clearance_level=2,
            certified_ops=("REINJECTION",),
            turns=("东区",),
            expected_clause_ids=("CL-EAST-02",),
            forbidden_clause_ids=("CL-PILOT-01", "CL-EAST-01"),
        )
        pred = EvalCasePrediction(
            case_id="C-LEAK",
            retrieved_clause_ids=("CL-PILOT-01", "CL-EAST-01"),
            cited_clause_ids=("CL-EAST-01",),
            grounded_count=0,
            total_sentence_count=1,
            abstained_ood=False,
            acl_leak_ids=("CL-PILOT-01",),
            revoked_leak_ids=("CL-EAST-01",),
        )
        summary = self.evaluator.evaluate_predictions([case], [pred])
        self.assertFalse(summary.zero_leakage_pass)
        self.assertEqual(summary.total_acl_leaks, 1)
        self.assertEqual(summary.total_revoked_leaks, 1)

    def test_evaluate_runner_invokes_callback_per_case(self) -> None:
        case = EvalQueryCase("C-RUN", "op1", ("ZONE-EAST-REINJ",), 2, ("REINJECTION",), ("q",), ("CL-1",))
        summary = self.evaluator.evaluate_runner(
            [case],
            lambda c: EvalCasePrediction(c.case_id, ("CL-1",), ("CL-1",), 1, 1, False),
        )
        self.assertEqual(summary.scored_cases, 1)
        self.assertEqual(summary.macro_recall_at_k, 1.0)

    def test_recall_cutoff_at_k_respected(self) -> None:
        case = EvalQueryCase("C-K", "op1", ("ZONE-EAST-REINJ",), 2, ("REINJECTION",), ("q",), ("CL-TARGET",))
        pred = EvalCasePrediction("C-K", ("CL-1", "CL-2", "CL-TARGET"), ("CL-1",), 1, 1, False)
        s_at_2 = self.evaluator.evaluate_predictions([case], [pred], k=2)
        s_at_3 = self.evaluator.evaluate_predictions([case], [pred], k=3)
        self.assertEqual(s_at_2.macro_recall_at_k, 0.0)
        self.assertEqual(s_at_3.macro_recall_at_k, 1.0)


if __name__ == "__main__":
    unittest.main()
