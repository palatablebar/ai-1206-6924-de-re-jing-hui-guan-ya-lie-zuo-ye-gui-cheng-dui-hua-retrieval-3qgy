"""Pre-retrieval well-zone ACL filtering and strict half-open UTC window verification."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Sequence

from geothermal_well_rag.wellzone_acl_pruner.contracts import (
    AclPruneOutcome,
    ClauseAclRecord,
    IntervalOverlapConflict,
    OperatorPrincipal,
    PruneReasonCode,
    PrunedClauseDecision,
)


def parse_utc_timestamp(ts_str: str) -> datetime:
    """Parse ISO-8601 timestamp (Z, +HH:MM, or naive UTC) into timezone-aware UTC datetime."""
    normalized = ts_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def detect_window_overlaps(records: Sequence[ClauseAclRecord]) -> tuple[IntervalOverlapConflict, ...]:
    """Find overlapping half-open UTC intervals [start, end) within the same (sop_family, well_zone, slot)."""
    grouped: dict[tuple[str, str, str], list[tuple[ClauseAclRecord, datetime, datetime]]] = {}
    for rec in records:
        if rec.status in {"REVOKED", "DEPRECATED"}:
            continue
        start_dt = parse_utc_timestamp(rec.effective_start_utc)
        end_dt = parse_utc_timestamp(rec.effective_end_utc)
        if end_dt <= start_dt:
            continue
        key = (rec.sop_family, rec.well_zone, rec.clause_slot)
        grouped.setdefault(key, []).append((rec, start_dt, end_dt))

    conflicts: list[IntervalOverlapConflict] = []
    for (sop_family, well_zone, clause_slot), items in sorted(grouped.items()):
        ordered = sorted(items, key=lambda x: (x[1], x[2], x[0].clause_id))
        for i in range(len(ordered)):
            rec_a, s_a, e_a = ordered[i]
            for j in range(i + 1, len(ordered)):
                rec_b, s_b, e_b = ordered[j]
                if s_b < e_a:
                    ov_start = max(s_a, s_b).isoformat().replace("+00:00", "Z")
                    ov_end = min(e_a, e_b).isoformat().replace("+00:00", "Z")
                    conflicts.append(
                        IntervalOverlapConflict(
                            sop_family=sop_family,
                            well_zone=well_zone,
                            clause_slot=clause_slot,
                            clause_a=rec_a.clause_id,
                            clause_b=rec_b.clause_id,
                            overlap_start_utc=ov_start,
                            overlap_end_utc=ov_end,
                        )
                    )
                else:
                    break
    return tuple(conflicts)


class WellzoneAclPrunerService:
    """Filters SOP clauses by operator well-zone ACL and strict [start, end) UTC windows."""

    def __init__(self, reject_on_overlap: bool = False, initial_config_hash: str = "init") -> None:
        self.reject_on_overlap = reject_on_overlap
        self.active_config_hash = initial_config_hash
        self._cache: dict[str, AclPruneOutcome] = {}
        self.invalidation_count = 0

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Drop stale ACL pruning cache entries when edition config_hash changes."""
        cleared = len(self._cache)
        self._cache.clear()
        self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self.active_config_hash,
            "cached_entries": len(self._cache),
            "invalidation_count": self.invalidation_count,
        }

    def _build_cache_key(
        self,
        principal: OperatorPrincipal,
        records: Sequence[ClauseAclRecord],
        query_utc: datetime,
        requested_ops: Sequence[str],
        requested_zones: Sequence[str],
    ) -> str:
        payload = {
            "config_hash": self.active_config_hash,
            "operator": principal.to_dict(),
            "query_utc": query_utc.isoformat(),
            "requested_ops": sorted(set(requested_ops)),
            "requested_zones": sorted(set(requested_zones)),
            "clause_ids": [r.clause_id for r in records],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def prune_clauses(
        self,
        principal: OperatorPrincipal,
        records: Sequence[ClauseAclRecord],
        query_utc: str | datetime,
        requested_ops: Sequence[str] = (),
        requested_zones: Sequence[str] = (),
        config_hash: str | None = None,
    ) -> AclPruneOutcome:
        """Evaluate every clause against operator ACL and strict [start, end) UTC window."""
        if config_hash is not None and config_hash != self.active_config_hash:
            self.invalidate_cache(config_hash)

        query_dt = query_utc if isinstance(query_utc, datetime) else parse_utc_timestamp(query_utc)
        if query_dt.tzinfo is None:
            query_dt = query_dt.replace(tzinfo=timezone.utc)
        query_dt = query_dt.astimezone(timezone.utc)
        query_iso = query_dt.isoformat().replace("+00:00", "Z")

        cache_key = self._build_cache_key(principal, records, query_dt, requested_ops, requested_zones)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return AclPruneOutcome(
                config_hash=cached.config_hash,
                query_utc=cached.query_utc,
                operator_id=cached.operator_id,
                permitted_clause_ids=cached.permitted_clause_ids,
                denied_decisions=cached.denied_decisions,
                overlap_conflicts=cached.overlap_conflicts,
                cache_hit=True,
            )

        overlaps = detect_window_overlaps(records)
        overlapping_ids = {c.clause_a for c in overlaps} | {c.clause_b for c in overlaps}

        permitted: list[str] = []
        denied: list[PrunedClauseDecision] = []
        allowed_zone_set = set(principal.allowed_zones)
        certified_op_set = set(principal.certified_ops)
        req_zone_set = set(requested_zones)
        req_op_set = set(requested_ops)

        for rec in records:
            if rec.well_zone not in allowed_zone_set:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.ACL_ZONE_DENIED,
                        detail=f"Operator {principal.operator_id} lacks access to {rec.well_zone}",
                    )
                )
                continue

            if principal.clearance_level < rec.required_clearance:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.ACL_CLEARANCE_INSUFFICIENT,
                        detail=f"Clearance {principal.clearance_level} < required {rec.required_clearance}",
                    )
                )
                continue

            clause_ops = set(rec.allowed_ops)
            if clause_ops and not (clause_ops & certified_op_set):
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.ACL_OP_NOT_CERTIFIED,
                        detail=f"Operator {principal.operator_id} lacks operation cert for {sorted(clause_ops)}",
                    )
                )
                continue

            if req_zone_set and rec.well_zone not in req_zone_set:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.ACL_ZONE_DENIED,
                        detail=f"Clause zone {rec.well_zone} outside requested well zones {sorted(req_zone_set)}",
                    )
                )
                continue

            if req_op_set and clause_ops and not (clause_ops & req_op_set):
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.ACL_OP_NOT_CERTIFIED,
                        detail=f"Clause ops {sorted(clause_ops)} do not match requested ops {sorted(req_op_set)}",
                    )
                )
                continue

            start_dt = parse_utc_timestamp(rec.effective_start_utc)
            end_dt = parse_utc_timestamp(rec.effective_end_utc)
            if end_dt <= start_dt:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.WINDOW_INVALID_RANGE,
                        detail=f"Invalid UTC interval [{rec.effective_start_utc}, {rec.effective_end_utc})",
                    )
                )
                continue

            if query_dt < start_dt:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.WINDOW_NOT_YET_EFFECTIVE,
                        detail=f"Query {query_iso} < start {rec.effective_start_utc}",
                    )
                )
                continue

            if query_dt >= end_dt:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.WINDOW_EXPIRED_BOUNDARY,
                        detail=f"Query {query_iso} >= half-open end {rec.effective_end_utc}",
                    )
                )
                continue

            if self.reject_on_overlap and rec.clause_id in overlapping_ids:
                denied.append(
                    PrunedClauseDecision(
                        clause_id=rec.clause_id,
                        well_zone=rec.well_zone,
                        permitted=False,
                        reason=PruneReasonCode.WINDOW_OVERLAP_CONFLICT,
                        detail=f"Overlapping effective window detected for slot {rec.clause_slot}",
                    )
                )
                continue

            permitted.append(rec.clause_id)

        outcome = AclPruneOutcome(
            config_hash=self.active_config_hash,
            query_utc=query_iso,
            operator_id=principal.operator_id,
            permitted_clause_ids=tuple(permitted),
            denied_decisions=tuple(denied),
            overlap_conflicts=overlaps,
            cache_hit=False,
        )
        self._cache[cache_key] = outcome
        return outcome
