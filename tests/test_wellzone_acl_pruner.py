"""Unit tests for wellzone_acl_pruner subpackage."""

import unittest

from geothermal_well_rag.wellzone_acl_pruner import (
    ClauseAclRecord,
    OperatorPrincipal,
    PruneReasonCode,
    WellzoneAclPrunerService,
)


class TestWellzoneAclPruner(unittest.TestCase):
    def setUp(self) -> None:
        self.pruner = WellzoneAclPrunerService(reject_on_overlap=False, initial_config_hash="cfg-v1")
        self.op_east = OperatorPrincipal(
            operator_id="op_east_01",
            allowed_zones=("ZONE-EAST-REINJ",),
            clearance_level=2,
            certified_ops=("REINJECTION",),
        )

    def test_strict_half_open_utc_and_overlap_detection(self) -> None:
        rec_old = ClauseAclRecord(
            clause_id="CL-E1",
            sop_id="SOP-E",
            sop_family="EAST_PRESSURE",
            clause_slot="MAX_P",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=2,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-06-01T00:00:00Z",
            effective_end_utc="2026-06-15T12:00:00+08:00",  # 04:00:00Z
        )
        rec_next = ClauseAclRecord(
            clause_id="CL-E2",
            sop_id="SOP-E",
            sop_family="EAST_PRESSURE",
            clause_slot="MAX_P",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=2,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-06-15T04:00:00Z",
            effective_end_utc="2026-07-01T00:00:00Z",
        )
        # At exact boundary 2026-06-15T04:00:00Z: rec_old is expired, rec_next is active, zero overlap!
        out = self.pruner.prune_clauses(self.op_east, [rec_old, rec_next], query_utc="2026-06-15T04:00:00Z")
        self.assertEqual(out.permitted_clause_ids, ("CL-E2",))
        self.assertEqual(out.overlap_conflicts, ())
        self.assertEqual(out.denied_decisions[0].reason, PruneReasonCode.WINDOW_EXPIRED_BOUNDARY)

        # Overlapping window detection across mixed timezones
        rec_ov = ClauseAclRecord(
            clause_id="CL-E3",
            sop_id="SOP-E",
            sop_family="EAST_PRESSURE",
            clause_slot="MAX_P",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=2,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-06-15T03:00:00Z",
            effective_end_utc="2026-06-20T00:00:00Z",
        )
        out_ov = self.pruner.prune_clauses(self.op_east, [rec_old, rec_ov], query_utc="2026-06-15T03:30:00Z")
        self.assertEqual(len(out_ov.overlap_conflicts), 1)
        self.assertEqual(out_ov.overlap_conflicts[0].clause_a, "CL-E1")
        self.assertEqual(out_ov.overlap_conflicts[0].clause_b, "CL-E3")

    def test_zone_denial_blocks_unauthorized_well_zone(self) -> None:
        pilot = ClauseAclRecord(
            clause_id="CL-PILOT",
            sop_id="SOP-P",
            sop_family="PILOT",
            clause_slot="S1",
            well_zone="ZONE-PILOT-TEST",
            required_clearance=2,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-01-01T00:00:00Z",
            effective_end_utc="2027-01-01T00:00:00Z",
        )
        out = self.pruner.prune_clauses(self.op_east, [pilot], query_utc="2026-06-15T08:00:00Z")
        self.assertEqual(out.permitted_clause_ids, ())
        self.assertEqual(out.denied_decisions[0].reason, PruneReasonCode.ACL_ZONE_DENIED)

    def test_clearance_insufficient_rejected(self) -> None:
        high_sec = ClauseAclRecord(
            clause_id="CL-SEC",
            sop_id="SOP-E",
            sop_family="EAST",
            clause_slot="S2",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=4,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-01-01T00:00:00Z",
            effective_end_utc="2027-01-01T00:00:00Z",
        )
        out = self.pruner.prune_clauses(self.op_east, [high_sec], query_utc="2026-06-15T08:00:00Z")
        self.assertEqual(out.permitted_clause_ids, ())
        self.assertEqual(out.denied_decisions[0].reason, PruneReasonCode.ACL_CLEARANCE_INSUFFICIENT)

    def test_uncertified_operation_rejected(self) -> None:
        acid = ClauseAclRecord(
            clause_id="CL-ACID",
            sop_id="SOP-E",
            sop_family="EAST",
            clause_slot="S3",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=2,
            allowed_ops=("ACID_PREFLUSH",),
            effective_start_utc="2026-01-01T00:00:00Z",
            effective_end_utc="2027-01-01T00:00:00Z",
        )
        out = self.pruner.prune_clauses(self.op_east, [acid], query_utc="2026-06-15T08:00:00Z")
        self.assertEqual(out.denied_decisions[0].reason, PruneReasonCode.ACL_OP_NOT_CERTIFIED)

    def test_not_yet_effective_and_invalid_interval_rejected(self) -> None:
        future = ClauseAclRecord(
            clause_id="CL-FUT",
            sop_id="SOP-E",
            sop_family="EAST",
            clause_slot="S4",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=1,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-07-01T00:00:00Z",
            effective_end_utc="2026-08-01T00:00:00Z",
        )
        bad_range = ClauseAclRecord(
            clause_id="CL-BAD",
            sop_id="SOP-E",
            sop_family="EAST",
            clause_slot="S5",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=1,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-07-01T00:00:00Z",
            effective_end_utc="2026-07-01T00:00:00Z",
        )
        out = self.pruner.prune_clauses(self.op_east, [future, bad_range], query_utc="2026-06-15T08:00:00Z")
        reasons = {d.clause_id: d.reason for d in out.denied_decisions}
        self.assertEqual(reasons["CL-FUT"], PruneReasonCode.WINDOW_NOT_YET_EFFECTIVE)
        self.assertEqual(reasons["CL-BAD"], PruneReasonCode.WINDOW_INVALID_RANGE)

    def test_cache_hit_and_config_hash_invalidation(self) -> None:
        rec = ClauseAclRecord(
            clause_id="CL-OK",
            sop_id="SOP-E",
            sop_family="EAST",
            clause_slot="S6",
            well_zone="ZONE-EAST-REINJ",
            required_clearance=1,
            allowed_ops=("REINJECTION",),
            effective_start_utc="2026-01-01T00:00:00Z",
            effective_end_utc="2027-01-01T00:00:00Z",
        )
        first = self.pruner.prune_clauses(self.op_east, [rec], query_utc="2026-06-15T08:00:00Z")
        second = self.pruner.prune_clauses(self.op_east, [rec], query_utc="2026-06-15T08:00:00Z")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)
        cleared = self.pruner.invalidate_cache("cfg-v2")
        self.assertEqual(cleared, 1)
        third = self.pruner.prune_clauses(self.op_east, [rec], query_utc="2026-06-15T08:00:00Z")
        self.assertFalse(third.cache_hit)
        self.assertEqual(third.config_hash, "cfg-v2")


if __name__ == "__main__":
    unittest.main()
