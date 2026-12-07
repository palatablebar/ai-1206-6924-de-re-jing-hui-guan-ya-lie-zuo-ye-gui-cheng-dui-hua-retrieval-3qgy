"""Data contracts for pre-retrieval well-zone ACL and UTC validity pruning."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class PruneReasonCode(str, Enum):
    """Reason codes emitted by well-zone ACL and UTC window enforcement."""

    PERMITTED = "PERMITTED"
    ACL_ZONE_DENIED = "ACL_ZONE_DENIED"
    ACL_CLEARANCE_INSUFFICIENT = "ACL_CLEARANCE_INSUFFICIENT"
    ACL_OP_NOT_CERTIFIED = "ACL_OP_NOT_CERTIFIED"
    WINDOW_NOT_YET_EFFECTIVE = "WINDOW_NOT_YET_EFFECTIVE"
    WINDOW_EXPIRED_BOUNDARY = "WINDOW_EXPIRED_BOUNDARY"
    WINDOW_INVALID_RANGE = "WINDOW_INVALID_RANGE"
    WINDOW_OVERLAP_CONFLICT = "WINDOW_OVERLAP_CONFLICT"


@dataclass(frozen=True)
class OperatorPrincipal:
    """Authenticated geothermal fracturing engineer permissions."""

    operator_id: str
    allowed_zones: tuple[str, ...]
    clearance_level: int
    certified_ops: tuple[str, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OperatorPrincipal":
        return cls(
            operator_id=str(data["operator_id"]),
            allowed_zones=tuple(str(z) for z in data.get("allowed_zones", ())),
            clearance_level=int(data.get("clearance_level", 1)),
            certified_ops=tuple(str(o) for o in data.get("certified_ops", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ClauseAclRecord:
    """ACL metadata and UTC half-open validity interval for an SOP clause."""

    clause_id: str
    sop_id: str
    sop_family: str
    clause_slot: str
    well_zone: str
    required_clearance: int
    allowed_ops: tuple[str, ...]
    effective_start_utc: str
    effective_end_utc: str
    status: str = "ACTIVE"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClauseAclRecord":
        return cls(
            clause_id=str(data["clause_id"]),
            sop_id=str(data.get("sop_id", "")),
            sop_family=str(data.get("sop_family", "DEFAULT_FAMILY")),
            clause_slot=str(data.get("clause_slot", data["clause_id"])),
            well_zone=str(data["well_zone"]),
            required_clearance=int(data.get("required_clearance", 1)),
            allowed_ops=tuple(str(op) for op in data.get("allowed_ops", ())),
            effective_start_utc=str(data["effective_start_utc"]),
            effective_end_utc=str(data["effective_end_utc"]),
            status=str(data.get("status", "ACTIVE")),
        )


@dataclass(frozen=True)
class IntervalOverlapConflict:
    """Detected overlap between two active half-open UTC intervals in the same slot."""

    sop_family: str
    well_zone: str
    clause_slot: str
    clause_a: str
    clause_b: str
    overlap_start_utc: str
    overlap_end_utc: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PrunedClauseDecision:
    """Per-clause ACL & UTC window disposition."""

    clause_id: str
    well_zone: str
    permitted: bool
    reason: PruneReasonCode
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "well_zone": self.well_zone,
            "permitted": self.permitted,
            "reason": self.reason.value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class AclPruneOutcome:
    """Full pre-retrieval ACL pruning result including overlap audit and cache metadata."""

    config_hash: str
    query_utc: str
    operator_id: str
    permitted_clause_ids: tuple[str, ...]
    denied_decisions: tuple[PrunedClauseDecision, ...]
    overlap_conflicts: tuple[IntervalOverlapConflict, ...] = field(default_factory=tuple)
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "query_utc": self.query_utc,
            "operator_id": self.operator_id,
            "permitted_clause_ids": list(self.permitted_clause_ids),
            "denied_decisions": [d.to_dict() for d in self.denied_decisions],
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
            "cache_hit": self.cache_hit,
        }
