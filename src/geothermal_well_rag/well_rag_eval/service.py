"""Zero-division-safe offline evaluation of Recall@K, citation grounding, and ACL/revocation isolation."""

from __future__ import annotations

from typing import Callable, Sequence

from geothermal_well_rag.well_rag_eval.contracts import (
    CaseEvalMetrics,
    EvalCasePrediction,
    EvalQueryCase,
    EvalStatusCode,
    EvalSuiteSummary,
)


class WellRagEvalService:
    """Computes Recall@K, citation verification rate, and zero-leakage assertions safely."""

    def evaluate_case(
        self,
        case: EvalQueryCase,
        pred: EvalCasePrediction,
        k: int = 5,
    ) -> CaseEvalMetrics:
        """Score a single case with explicit empty-relevant and all-negative-bucket guards."""
        expected_set = set(case.expected_clause_ids)
        forbidden_set = set(case.forbidden_clause_ids)
        topk_retrieved = list(pred.retrieved_clause_ids[: max(1, k)])
        cited_set = set(pred.cited_clause_ids)

        forbidden_hits = (set(topk_retrieved) | cited_set) & forbidden_set
        acl_leaks = len(set(pred.acl_leak_ids) | (forbidden_hits & set(case.forbidden_clause_ids)))
        revoked_leaks = len(pred.revoked_leak_ids)
        # Split forbidden hits accurately when explicit leak lists are omitted
        if not pred.acl_leak_ids and not pred.revoked_leak_ids:
            acl_leaks = len(forbidden_hits)
            revoked_leaks = 0
        else:
            acl_leaks = len(set(pred.acl_leak_ids))
            revoked_leaks = len(set(pred.revoked_leak_ids))

        grounded_rate = (
            pred.grounded_count / pred.total_sentence_count
            if pred.total_sentence_count > 0
            else (1.0 if (case.is_ood_case and pred.abstained_ood) else 0.0)
        )
        ood_correct = (pred.abstained_ood == case.is_ood_case) if case.is_ood_case else None

        if not expected_set:
            return CaseEvalMetrics(
                case_id=case.case_id,
                status_code=EvalStatusCode.EMPTY_RELEVANT_SET,
                recall_at_k=0.0,
                citation_precision=1.0 if (case.is_ood_case and pred.abstained_ood and not cited_set) else 0.0,
                grounded_rate=grounded_rate,
                acl_leak_count=acl_leaks,
                revoked_leak_count=revoked_leaks,
                ood_correct=ood_correct,
            )

        if not topk_retrieved and not cited_set:
            return CaseEvalMetrics(
                case_id=case.case_id,
                status_code=EvalStatusCode.EMPTY_PREDICTIONS,
                recall_at_k=0.0,
                citation_precision=0.0,
                grounded_rate=grounded_rate,
                acl_leak_count=acl_leaks,
                revoked_leak_count=revoked_leaks,
                ood_correct=ood_correct,
            )

        retrieved_hits = len(set(topk_retrieved) & expected_set)
        recall = retrieved_hits / len(expected_set)
        cite_prec = len(cited_set & expected_set) / len(cited_set) if cited_set else 0.0

        if retrieved_hits == 0 and len(cited_set & expected_set) == 0:
            status = EvalStatusCode.ALL_NEGATIVE_BUCKET
        else:
            status = EvalStatusCode.SCORED_OK

        return CaseEvalMetrics(
            case_id=case.case_id,
            status_code=status,
            recall_at_k=recall,
            citation_precision=cite_prec,
            grounded_rate=grounded_rate,
            acl_leak_count=acl_leaks,
            revoked_leak_count=revoked_leaks,
            ood_correct=ood_correct,
        )

    def evaluate_predictions(
        self,
        cases: Sequence[EvalQueryCase],
        predictions: Sequence[EvalCasePrediction],
        k: int = 5,
    ) -> EvalSuiteSummary:
        """Aggregate case metrics across an evaluation suite without zero-division errors."""
        if not cases:
            return EvalSuiteSummary(
                total_cases=0,
                scored_cases=0,
                empty_relevant_count=0,
                empty_prediction_count=0,
                all_negative_bucket_count=0,
                macro_recall_at_k=0.0,
                macro_citation_precision=0.0,
                citation_verification_rate=0.0,
                total_acl_leaks=0,
                total_revoked_leaks=0,
                zero_leakage_pass=True,
                ood_rejection_accuracy=0.0,
                case_metrics=(),
            )

        pred_map = {p.case_id: p for p in predictions}
        metrics: list[CaseEvalMetrics] = []
        for c in cases:
            pred = pred_map.get(
                c.case_id,
                EvalCasePrediction(
                    case_id=c.case_id,
                    retrieved_clause_ids=(),
                    cited_clause_ids=(),
                    grounded_count=0,
                    total_sentence_count=0,
                    abstained_ood=False,
                ),
            )
            metrics.append(self.evaluate_case(c, pred, k=k))

        relevant_metrics = [m for m in metrics if m.status_code != EvalStatusCode.EMPTY_RELEVANT_SET]
        empty_rel_count = sum(1 for m in metrics if m.status_code == EvalStatusCode.EMPTY_RELEVANT_SET)
        empty_pred_count = sum(1 for m in metrics if m.status_code == EvalStatusCode.EMPTY_PREDICTIONS)
        all_neg_count = sum(1 for m in metrics if m.status_code == EvalStatusCode.ALL_NEGATIVE_BUCKET)

        macro_recall = (
            sum(m.recall_at_k for m in relevant_metrics) / len(relevant_metrics)
            if relevant_metrics
            else 0.0
        )
        macro_cite_prec = (
            sum(m.citation_precision for m in relevant_metrics) / len(relevant_metrics)
            if relevant_metrics
            else 0.0
        )
        cite_verify_rate = (
            sum(m.grounded_rate for m in metrics) / len(metrics)
            if metrics
            else 0.0
        )

        total_acl = sum(m.acl_leak_count for m in metrics)
        total_rev = sum(m.revoked_leak_count for m in metrics)
        ood_cases = [m for m in metrics if m.ood_correct is not None]
        ood_acc = (
            sum(1 for m in ood_cases if m.ood_correct) / len(ood_cases)
            if ood_cases
            else 0.0
        )

        return EvalSuiteSummary(
            total_cases=len(metrics),
            scored_cases=len(relevant_metrics),
            empty_relevant_count=empty_rel_count,
            empty_prediction_count=empty_pred_count,
            all_negative_bucket_count=all_neg_count,
            macro_recall_at_k=macro_recall,
            macro_citation_precision=macro_cite_prec,
            citation_verification_rate=cite_verify_rate,
            total_acl_leaks=total_acl,
            total_revoked_leaks=total_rev,
            zero_leakage_pass=(total_acl == 0 and total_rev == 0),
            ood_rejection_accuracy=ood_acc,
            case_metrics=tuple(metrics),
        )

    def evaluate_runner(
        self,
        cases: Sequence[EvalQueryCase],
        runner: Callable[[EvalQueryCase], EvalCasePrediction],
        k: int = 5,
    ) -> EvalSuiteSummary:
        """Execute a live RAG runner callback over all cases and score the suite."""
        preds = [runner(case) for case in cases]
        return self.evaluate_predictions(cases, preds, k=k)
