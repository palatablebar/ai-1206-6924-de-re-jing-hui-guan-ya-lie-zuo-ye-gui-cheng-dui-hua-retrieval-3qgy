"""Sentence-level citation grounding and Helmholtz free energy OOD rejection."""

from geothermal_well_rag.thermal_ground_check.contracts import (
    ChecklistSentence,
    GroundedChecklistResult,
    GroundingConfig,
    GroundingVerdict,
    OodAssessment,
    SourceClauseEvidence,
)
from geothermal_well_rag.thermal_ground_check.service import (
    ThermalGroundCheckService,
    helmholtz_free_energy,
    stable_logsumexp,
    temperature_scaled_softmax,
)

__all__ = [
    "ChecklistSentence",
    "GroundedChecklistResult",
    "GroundingConfig",
    "GroundingVerdict",
    "OodAssessment",
    "SourceClauseEvidence",
    "ThermalGroundCheckService",
    "helmholtz_free_energy",
    "stable_logsumexp",
    "temperature_scaled_softmax",
]
