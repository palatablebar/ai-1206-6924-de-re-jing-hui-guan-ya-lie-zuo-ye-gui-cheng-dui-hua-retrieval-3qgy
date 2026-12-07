"""Unit tests for injection_rev_resolver subpackage."""

import unittest

from geothermal_well_rag.injection_rev_resolver import (
    InjectionRevResolverService,
    RevisionCycleError,
    RevisionNode,
)


class TestInjectionRevResolver(unittest.TestCase):
    def setUp(self) -> None:
        self.resolver = InjectionRevResolverService(initial_config_hash="cfg-v1")

    def _node(
        self,
        cid: str,
        status: str = "ACTIVE",
        supersedes: tuple[str, ...] = (),
        pressure: float = 35.0,
        pub: str = "2026-01-01T00:00:00Z",
    ) -> RevisionNode:
        return RevisionNode(
            clause_id=cid,
            edition_id="ED-1",
            sop_family="EAST",
            well_zone="ZONE-EAST-REINJ",
            supersedes_ids=supersedes,
            status=status,
            pressure_limit_mpa=pressure,
            temp_limit_degc=135.0,
            flow_limit_m3h=115.0,
            published_utc=pub,
        )

    def test_tarjan_scc_cycle_breaking_and_revoked_block(self) -> None:
        nodes = [
            self._node("CL-A", "ACTIVE", ("CL-C",), pub="2026-03-01T00:00:00Z"),
            self._node("CL-B", "ACTIVE", ("CL-A",), pub="2026-04-01T00:00:00Z"),
            self._node("CL-C", "SUPERSEDED", ("CL-B",), pub="2026-02-01T00:00:00Z"),
            self._node("CL-REV", "REVOKED", (), pressure=45.0),
        ]
        res = self.resolver.resolve_lineage(nodes, strict_acyclic=False)
        self.assertTrue(len(res.cycle_paths) >= 1)
        self.assertNotIn("CL-REV", res.active_clause_ids)
        self.assertNotIn("CL-C", res.active_clause_ids)
        self.assertEqual(len(res.active_clause_ids), 1)
        blocked_ids = {b.clause_id for b in res.blocked_clauses}
        self.assertIn("CL-REV", blocked_ids)
        self.assertIn("CL-C", blocked_ids)

    def test_strict_acyclic_mode_raises_with_cycle_path(self) -> None:
        nodes = [
            self._node("CL-1", "ACTIVE", ("CL-2",)),
            self._node("CL-2", "ACTIVE", ("CL-1",)),
        ]
        with self.assertRaises(RevisionCycleError) as ctx:
            self.resolver.resolve_lineage(nodes, strict_acyclic=True)
        self.assertEqual(ctx.exception.cycle_path[0], ctx.exception.cycle_path[-1])

    def test_self_loop_detected_and_collapsed(self) -> None:
        nodes = [self._node("CL-SELF", "ACTIVE", ("CL-SELF",))]
        with self.assertRaises(RevisionCycleError):
            self.resolver.resolve_lineage(nodes, strict_acyclic=True)
        collapsed = self.resolver.resolve_lineage(nodes, strict_acyclic=False)
        self.assertEqual(collapsed.cycle_paths, (("CL-SELF", "CL-SELF"),))
        self.assertEqual(collapsed.active_clause_ids, ("CL-SELF",))

    def test_newer_active_supersedes_older_active_clause(self) -> None:
        nodes = [
            self._node("CL-OLD", "ACTIVE", (), pressure=42.0, pub="2025-01-01T00:00:00Z"),
            self._node("CL-NEW", "ACTIVE", ("CL-OLD",), pressure=35.5, pub="2026-01-01T00:00:00Z"),
        ]
        res = self.resolver.resolve_lineage(nodes)
        self.assertEqual(res.active_clause_ids, ("CL-NEW",))
        self.assertEqual(res.blocked_clauses[0].clause_id, "CL-OLD")
        self.assertEqual(res.blocked_clauses[0].reason_code, "BLOCKED_SUPERSEDED_BY_NEWER")
        self.assertEqual(res.topo_order, ("CL-NEW", "CL-OLD"))

    def test_revoked_and_deprecated_always_blocked(self) -> None:
        nodes = [
            self._node("CL-R", "REVOKED"),
            self._node("CL-D", "DEPRECATED"),
            self._node("CL-OK", "ACTIVE"),
        ]
        res = self.resolver.resolve_lineage(nodes)
        self.assertEqual(res.active_clause_ids, ("CL-OK",))
        self.assertEqual({b.clause_id for b in res.blocked_clauses}, {"CL-R", "CL-D"})

    def test_cache_invalidation_on_config_hash_change(self) -> None:
        nodes = [self._node("CL-OK", "ACTIVE")]
        r1 = self.resolver.resolve_lineage(nodes)
        r2 = self.resolver.resolve_lineage(nodes)
        self.assertFalse(r1.cache_hit)
        self.assertTrue(r2.cache_hit)
        cleared = self.resolver.invalidate_cache("cfg-v2")
        self.assertEqual(cleared, 1)
        r3 = self.resolver.resolve_lineage(nodes)
        self.assertFalse(r3.cache_hit)
        self.assertEqual(r3.config_hash, "cfg-v2")


if __name__ == "__main__":
    unittest.main()
