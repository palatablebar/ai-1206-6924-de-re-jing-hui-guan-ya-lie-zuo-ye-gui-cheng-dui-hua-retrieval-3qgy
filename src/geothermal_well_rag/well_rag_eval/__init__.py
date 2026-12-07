"""Offline RAG evaluator for Recall@K, citation grounding, and zero-leakage metrics."""

from geothermal_well_rag.well_rag_eval.contracts import (
    CaseEvalMetrics,
    EvalCasePrediction,
    EvalQueryCase,
    EvalStatusCode,
    EvalSuiteSummary,
)
from geothermal_well_rag.well_rag_eval.service import WellRagEvalService

__all__ = [
    "CaseEvalMetrics",
    "EvalCasePrediction",
    "EvalQueryCase",
    "EvalStatusCode",
    "EvalSuiteSummary",
    "WellRagEvalService",
]
