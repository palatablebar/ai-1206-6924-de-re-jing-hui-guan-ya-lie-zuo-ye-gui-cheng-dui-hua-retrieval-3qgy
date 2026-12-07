"""Data contracts for zero-division-safe geothermal RAG offline evaluation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class EvalStatusCode(str, Enum):
    """Explicit disposition codes avoiding 0/0 crashes on empty or negative buckets."""

    SCORED_OK = "SCORED_OK"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


@dataclass(frozen=True)
class EvalQueryCase:
    """Single offline evaluation query case with expected and forbidden clauses."""

    case_id: str
    operator_id: str
    allowed_zones: tuple[str, ...]
    clearance_level: int
    certified_ops: tuple[str, ...]
    turns: tuple[str, ...]
    expected_clause_ids: tuple[str, ...]
    forbidden_clause_ids: tuple[str, ...] = field(default_factory=tuple)
    is_ood_case: bool = False
    query_utc: str = "2026-06-15T08:00:00Z"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EvalQueryCase":
        return cls(
            case_id=str(data["case_id"]),
            operator_id=str(data.get("operator_id", "op_east_frac_01")),
            allowed_zones=tuple(str(z) for z in data.get("allowed_zones", ())),
            clearance_level=int(data.get("clearance_level", 2)),
            certified_ops=tuple(str(o) for o in data.get("certified_ops", ())),
            turns=tuple(str(t) for t in data.get("turns", ())),
            expected_clause_ids=tuple(str(c) for c in data.get("expected_clause_ids", ())),
            forbidden_clause_ids=tuple(str(f) for f in data.get("forbidden_clause_ids", ())),
            is_ood_case=bool(data.get("is_ood_case", False)),
            query_utc=str(data.get("query_utc", "2026-06-15T08:00:00Z")),
        )


@dataclass(frozen=True)
class EvalCasePrediction:
    """Predicted retrieval + grounding output captured for an evaluation case."""

    case_id: str
    retrieved_clause_ids: tuple[str, ...]
    cited_clause_ids: tuple[str, ...]
    grounded_count: int
    total_sentence_count: int
    abstained_ood: bool
    acl_leak_ids: tuple[str, ...] = field(default_factory=tuple)
    revoked_leak_ids: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CaseEvalMetrics:
    """Per-case offline metrics with explicit empty/negative bucket status."""

    case_id: str
    status_code: EvalStatusCode
    recall_at_k: float
    citation_precision: float
    grounded_rate: float
    acl_leak_count: int
    revoked_leak_count: int
    ood_correct: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "status_code": self.status_code.value,
            "recall_at_k": round(self.recall_at_k, 6),
            "citation_precision": round(self.citation_precision, 6),
            "grounded_rate": round(self.grounded_rate, 6),
            "acl_leak_count": self.acl_leak_count,
            "revoked_leak_count": self.revoked_leak_count,
            "ood_correct": self.ood_correct,
        }


@dataclass(frozen=True)
class EvalSuiteSummary:
    """Aggregated offline evaluation metrics across normal, empty, and OOD buckets."""

    total_cases: int
    scored_cases: int
    empty_relevant_count: int
    empty_prediction_count: int
    all_negative_bucket_count: int
    macro_recall_at_k: float
    macro_citation_precision: float
    citation_verification_rate: float
    total_acl_leaks: int
    total_revoked_leaks: int
    zero_leakage_pass: bool
    ood_rejection_accuracy: float
    case_metrics: tuple[CaseEvalMetrics, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_cases": self.total_cases,
            "scored_cases": self.scored_cases,
            "empty_relevant_count": self.empty_relevant_count,
            "empty_prediction_count": self.empty_prediction_count,
            "all_negative_bucket_count": self.all_negative_bucket_count,
            "macro_recall_at_k": round(self.macro_recall_at_k, 6),
            "macro_citation_precision": round(self.macro_citation_precision, 6),
            "citation_verification_rate": round(self.citation_verification_rate, 6),
            "total_acl_leaks": self.total_acl_leaks,
            "total_revoked_leaks": self.total_revoked_leaks,
            "zero_leakage_pass": self.zero_leakage_pass,
            "ood_rejection_accuracy": round(self.ood_rejection_accuracy, 6),
            "case_metrics": [c.to_dict() for c in self.case_metrics],
        }
