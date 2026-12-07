"""Data contracts for sentence grounding verification and Helmholtz OOD rejection."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class GroundingVerdict(str, Enum):
    """Per-sentence and checklist-level grounding verification outcomes."""

    GROUNDED = "GROUNDED"
    UNSUPPORTED_CLAIM = "UNSUPPORTED_CLAIM"
    NUMERIC_MISMATCH = "NUMERIC_MISMATCH"
    REVOKED_CITE_BLOCKED = "REVOKED_CITE_BLOCKED"
    OOD_REJECTED = "OOD_REJECTED"


@dataclass(frozen=True)
class GroundingConfig:
    """Thresholds for temperature-scaled Helmholtz free energy OOD and numeric checks."""

    temperature: float = 1.15
    ood_energy_threshold: float = -1.35
    min_confidence: float = 0.24
    min_token_overlap: float = 0.12
    pressure_tol_mpa: float = 0.05
    temp_tol_degc: float = 0.5
    flow_tol_m3h: float = 0.5

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GroundingConfig":
        return cls(
            temperature=float(data.get("temperature", 1.15)),
            ood_energy_threshold=float(data.get("ood_energy_threshold", -1.35)),
            min_confidence=float(data.get("min_confidence", 0.24)),
            min_token_overlap=float(data.get("min_token_overlap", 0.12)),
            pressure_tol_mpa=float(data.get("pressure_tol_mpa", 0.05)),
            temp_tol_degc=float(data.get("temp_tol_degc", 0.5)),
            flow_tol_m3h=float(data.get("flow_tol_m3h", 0.5)),
        )


@dataclass(frozen=True)
class SourceClauseEvidence:
    """Authorized, non-revoked SOP clause supplied to the grounding verifier."""

    clause_id: str
    sop_id: str
    well_zone: str
    title: str
    body: str
    pressure_limit_mpa: float
    temp_limit_degc: float
    flow_limit_m3h: float
    calibrated_logit: float
    matched_terms: tuple[str, ...] = field(default_factory=tuple)
    status: str = "ACTIVE"


@dataclass(frozen=True)
class ChecklistSentence:
    """Single operational checklist item with verified citation and physical bounds."""

    sentence_id: str
    text: str
    cited_clause_id: str
    well_zone: str
    pressure_limit_mpa: float
    temp_limit_degc: float
    flow_limit_m3h: float
    verdict: GroundingVerdict
    overlap_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_id": self.sentence_id,
            "text": self.text,
            "cited_clause_id": self.cited_clause_id,
            "well_zone": self.well_zone,
            "pressure_limit_mpa": round(self.pressure_limit_mpa, 4),
            "temp_limit_degc": round(self.temp_limit_degc, 4),
            "flow_limit_m3h": round(self.flow_limit_m3h, 4),
            "verdict": self.verdict.value,
            "overlap_ratio": round(self.overlap_ratio, 4),
        }


@dataclass(frozen=True)
class OodAssessment:
    """Helmholtz free energy and temperature-scaled confidence summary."""

    helmholtz_energy: float
    max_probability: float
    probabilities: tuple[float, ...]
    is_ood: bool
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "helmholtz_energy": round(self.helmholtz_energy, 6),
            "max_probability": round(self.max_probability, 6),
            "probabilities": [round(p, 6) for p in self.probabilities],
            "is_ood": self.is_ood,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class GroundedChecklistResult:
    """Verified fracturing checklist or explicit OOD abstention response."""

    decision: str
    ood_assessment: OodAssessment
    checklist_items: tuple[ChecklistSentence, ...]
    rejected_items: tuple[ChecklistSentence, ...]
    cited_clause_ids: tuple[str, ...]
    revoked_citation_count: int
    parameter_warnings: tuple[str, ...] = field(default_factory=tuple)
    working_condition: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "ood_assessment": self.ood_assessment.to_dict(),
            "checklist_items": [i.to_dict() for i in self.checklist_items],
            "rejected_items": [r.to_dict() for r in self.rejected_items],
            "cited_clause_ids": list(self.cited_clause_ids),
            "revoked_citation_count": self.revoked_citation_count,
            "parameter_warnings": list(self.parameter_warnings),
            "working_condition": dict(self.working_condition),
        }
