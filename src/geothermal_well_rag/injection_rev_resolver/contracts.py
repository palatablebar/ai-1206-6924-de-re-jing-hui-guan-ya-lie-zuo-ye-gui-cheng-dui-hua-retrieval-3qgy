"""Data contracts for geothermal SOP revision lineage DAG and revocation blocking."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


BLOCKED_STATUSES = frozenset({"REVOKED", "DEPRECATED", "SUPERSEDED"})


class RevisionCycleError(ValueError):
    """Raised in strict acyclic mode when a revision lineage cycle is detected."""

    def __init__(self, cycle_path: tuple[str, ...]) -> None:
        self.cycle_path = cycle_path
        super().__init__(f"Revision cycle detected: {' -> '.join(cycle_path)}")


@dataclass(frozen=True)
class RevisionNode:
    """Single SOP clause node in the revision lineage graph."""

    clause_id: str
    edition_id: str
    sop_family: str
    well_zone: str
    supersedes_ids: tuple[str, ...]
    status: str
    pressure_limit_mpa: float
    temp_limit_degc: float
    flow_limit_m3h: float
    published_utc: str
    title: str = ""
    body: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RevisionNode":
        return cls(
            clause_id=str(data["clause_id"]),
            edition_id=str(data.get("edition_id", "ED-0")),
            sop_family=str(data.get("sop_family", "DEFAULT_FAMILY")),
            well_zone=str(data.get("well_zone", "")),
            supersedes_ids=tuple(str(x) for x in data.get("supersedes_ids", ())),
            status=str(data.get("status", "ACTIVE")).upper(),
            pressure_limit_mpa=float(data.get("pressure_limit_mpa", 0.0)),
            temp_limit_degc=float(data.get("temp_limit_degc", 0.0)),
            flow_limit_m3h=float(data.get("flow_limit_m3h", 0.0)),
            published_utc=str(data.get("published_utc", data.get("effective_start_utc", ""))),
            title=str(data.get("title", "")),
            body=str(data.get("body", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SccCluster:
    """Strongly connected component discovered in the revision graph."""

    cluster_id: str
    members: tuple[str, ...]
    representative_id: str
    is_cycle: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BlockedClauseAudit:
    """Audit record explaining why a clause was blocked from retrieval."""

    clause_id: str
    status: str
    reason_code: str
    superseded_by: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RevisionResolutionResult:
    """Resolved revision DAG with active clauses, blocked clauses, and SCC diagnostics."""

    config_hash: str
    active_clause_ids: tuple[str, ...]
    blocked_clauses: tuple[BlockedClauseAudit, ...]
    topo_order: tuple[str, ...]
    scc_clusters: tuple[SccCluster, ...]
    cycle_paths: tuple[tuple[str, ...], ...]
    cache_hit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "config_hash": self.config_hash,
            "active_clause_ids": list(self.active_clause_ids),
            "blocked_clauses": [b.to_dict() for b in self.blocked_clauses],
            "topo_order": list(self.topo_order),
            "scc_clusters": [c.to_dict() for c in self.scc_clusters],
            "cycle_paths": [list(p) for p in self.cycle_paths],
            "cache_hit": self.cache_hit,
        }
