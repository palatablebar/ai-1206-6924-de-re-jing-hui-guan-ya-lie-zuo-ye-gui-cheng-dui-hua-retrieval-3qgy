"""Unit tests for geo_edition_vault subpackage."""

import tempfile
import unittest
from pathlib import Path

from geothermal_well_rag.frac_cite_ledger import FracCiteLedgerService
from geothermal_well_rag.geo_edition_vault import (
    EditionNotFoundError,
    GeoEditionVaultService,
    OptimisticLockConflictError,
)
from geothermal_well_rag.injection_rev_resolver import InjectionRevResolverService, RevisionNode
from geothermal_well_rag.sqlite_store import SQLiteWalStore
from geothermal_well_rag.wellzone_acl_pruner import (
    ClauseAclRecord,
    OperatorPrincipal,
    WellzoneAclPrunerService,
)


def _sample_clauses() -> list[dict]:
    return [
        {
            "clause_id": "CL-EAST-01",
            "sop_id": "SOP-EAST",
            "sop_family": "EAST_PRESSURE",
            "clause_slot": "MAX_P",
            "well_zone": "ZONE-EAST-REINJ",
            "required_clearance": 2,
            "allowed_ops": ["REINJECTION"],
            "status": "ACTIVE",
            "supersedes_ids": [],
            "effective_start_utc": "2026-01-01T00:00:00Z",
            "effective_end_utc": "2027-01-01T00:00:00Z",
            "pressure_limit_mpa": 35.5,
            "temp_limit_degc": 135.0,
            "flow_limit_m3h": 115.0,
            "exposure_rank": 1,
            "title": "东区回灌限压",
            "body": "泵压上限 35.5 MPa",
        }
    ]


class TestGeoEditionVault(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "vault.sqlite3"
        self.store = SQLiteWalStore(self.db_path)
        self.acl = WellzoneAclPrunerService()
        self.rev = InjectionRevResolverService()
        self.ledger = FracCiteLedgerService(self.store)
        self.vault = GeoEditionVaultService(
            store=self.store,
            policy_digest="pol-1",
            invalidation_targets={
                "wellzone_acl_pruner": self.acl,
                "injection_rev_resolver": self.rev,
                "frac_cite_ledger": self.ledger,
            },
        )
        self.seed = {
            "edition_id": "ED-1",
            "version_num": 1,
            "effective_start_utc": "2026-01-01T00:00:00Z",
            "effective_end_utc": "2027-01-01T00:00:00Z",
            "author": "seed",
            "clauses": _sample_clauses(),
        }
        self.v1 = self.vault.ensure_seeded(self.seed)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_optimistic_lock_and_three_module_invalidation(self) -> None:
        # Warm caches in all 3 downstream modules
        op = OperatorPrincipal("op1", ("ZONE-EAST-REINJ",), 3, ("REINJECTION",))
        rec = ClauseAclRecord.from_dict(self.v1.clauses[0])
        self.acl.prune_clauses(op, [rec], "2026-06-15T08:00:00Z", config_hash=self.v1.config_hash)
        self.rev.resolve_lineage([RevisionNode.from_dict(self.v1.clauses[0])], config_hash=self.v1.config_hash)
        self.ledger.list_receipts(limit=10, config_hash=self.v1.config_hash)

        self.assertEqual(self.acl.cache_stats()["cached_entries"], 1)
        self.assertEqual(self.rev.cache_stats()["cached_entries"], 1)
        self.assertEqual(self.ledger.cache_stats()["cached_entries"], 1)

        # Publish v2 succeeds and clears all 3 caches
        mut = self.vault.publish_edition(
            expected_version=1,
            edition_id="ED-2",
            clauses=_sample_clauses(),
            effective_start_utc="2026-01-01T00:00:00Z",
            effective_end_utc="2027-01-01T00:00:00Z",
            author="chief",
            note="v2 update",
        )
        self.assertEqual(mut.edition.version_num, 2)
        self.assertNotEqual(mut.edition.config_hash, self.v1.config_hash)
        self.assertEqual(mut.invalidation_event.cleared_by_module["wellzone_acl_pruner"], 1)
        self.assertEqual(mut.invalidation_event.cleared_by_module["injection_rev_resolver"], 1)
        self.assertEqual(mut.invalidation_event.cleared_by_module["frac_cite_ledger"], 1)
        self.assertEqual(self.acl.active_config_hash, mut.edition.config_hash)
        self.assertEqual(self.rev.active_config_hash, mut.edition.config_hash)
        self.assertEqual(self.ledger.active_config_hash, mut.edition.config_hash)

        # Stale expected_version=1 must fail with OptimisticLockConflictError
        with self.assertRaises(OptimisticLockConflictError) as ctx:
            self.vault.publish_edition(
                expected_version=1,
                edition_id="ED-STALE",
                clauses=_sample_clauses(),
                effective_start_utc="2026-01-01T00:00:00Z",
                effective_end_utc="2027-01-01T00:00:00Z",
                author="stale_user",
            )
        self.assertEqual(ctx.exception.current_version, 2)

    def test_revoke_clause_creates_monotonic_version_and_marks_revoked(self) -> None:
        mut = self.vault.revoke_clause(expected_version=1, clause_id="CL-EAST-01", author="safety_lead")
        self.assertEqual(mut.edition.version_num, 2)
        self.assertEqual(mut.edition.clauses[0]["status"], "REVOKED")

    def test_revoke_stale_version_rejected(self) -> None:
        self.vault.revoke_clause(expected_version=1, clause_id="CL-EAST-01", author="safety_lead")
        with self.assertRaises(OptimisticLockConflictError):
            self.vault.revoke_clause(expected_version=1, clause_id="CL-EAST-01", author="stale")

    def test_rollback_restores_clauses_with_new_monotonic_version(self) -> None:
        v2 = self.vault.revoke_clause(expected_version=1, clause_id="CL-EAST-01", author="safety_lead")
        v3 = self.vault.rollback_to_version(expected_version=v2.edition.version_num, target_version=1, author="chief")
        self.assertEqual(v3.edition.version_num, 3)
        self.assertEqual(v3.edition.clauses[0]["status"], "ACTIVE")

    def test_rollback_missing_version_raises_not_found(self) -> None:
        with self.assertRaises(EditionNotFoundError):
            self.vault.rollback_to_version(expected_version=1, target_version=99, author="chief")

    def test_wal_journal_mode_enabled_on_sqlite_store(self) -> None:
        with self.store.connect() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        self.assertEqual(str(mode).lower(), "wal")


if __name__ == "__main__":
    unittest.main()
