"""SQLite WAL BEGIN IMMEDIATE edition vault with optimistic locking and config_hash broadcast."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Sequence

from geothermal_well_rag.geo_edition_vault.contracts import (
    CacheInvalidationTarget,
    EditionMutationResult,
    EditionNotFoundError,
    InvalidationEvent,
    OptimisticLockConflictError,
    SopEditionRecord,
)
from geothermal_well_rag.sqlite_store import SQLiteWalStore, sha256_digest


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class GeoEditionVaultService:
    """Manages SOP edition lifecycle with optimistic concurrency and cross-module invalidation."""

    def __init__(
        self,
        store: SQLiteWalStore,
        policy_digest: str = "default-policy",
        invalidation_targets: dict[str, CacheInvalidationTarget] | None = None,
    ) -> None:
        self.store = store
        self.policy_digest = policy_digest
        self._targets: dict[str, CacheInvalidationTarget] = dict(invalidation_targets or {})
        self.invalidation_history: list[InvalidationEvent] = []

    def register_invalidation_target(self, module_name: str, target: CacheInvalidationTarget) -> None:
        """Register a downstream service to receive config_hash invalidation broadcasts."""
        self._targets[module_name] = target

    def _compute_config_hash(self, version_num: int, edition_id: str, payload_digest: str) -> str:
        return sha256_digest(
            {
                "version_num": version_num,
                "edition_id": edition_id,
                "payload_digest": payload_digest,
                "policy_digest": self.policy_digest,
            }
        )

    def _broadcast_invalidation(
        self,
        old_hash: str,
        new_hash: str,
        version_num: int,
        action: str,
    ) -> InvalidationEvent:
        cleared: dict[str, int] = {}
        for name in sorted(self._targets):
            cleared[name] = self._targets[name].invalidate_cache(new_hash)
        event = InvalidationEvent(
            old_config_hash=old_hash,
            new_config_hash=new_hash,
            version_num=version_num,
            action=action,
            cleared_by_module=cleared,
        )
        self.invalidation_history.append(event)
        return event

    def _row_to_edition(self, row: Any) -> SopEditionRecord:
        clauses = tuple(json.loads(str(row["clauses_json"])))
        return SopEditionRecord(
            version_num=int(row["version_num"]),
            edition_id=str(row["edition_id"]),
            status=str(row["status"]),
            config_hash=str(row["config_hash"]),
            payload_digest=str(row["payload_digest"]),
            effective_start_utc=str(row["effective_start_utc"]),
            effective_end_utc=str(row["effective_end_utc"]),
            author=str(row["author"]),
            note=str(row["note"]),
            created_utc=str(row["created_utc"]),
            clauses=clauses,
        )

    def _insert_edition_rows(
        self,
        conn: Any,
        edition: SopEditionRecord,
    ) -> None:
        conn.execute(
            """
            INSERT INTO sop_editions (
                version_num, edition_id, status, config_hash, payload_digest,
                effective_start_utc, effective_end_utc, author, note, clauses_json, created_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edition.version_num,
                edition.edition_id,
                edition.status,
                edition.config_hash,
                edition.payload_digest,
                edition.effective_start_utc,
                edition.effective_end_utc,
                edition.author,
                edition.note,
                json.dumps(list(edition.clauses), ensure_ascii=False),
                edition.created_utc,
            ),
        )
        for c in edition.clauses:
            conn.execute(
                """
                INSERT INTO sop_clauses (
                    clause_id, version_num, sop_id, sop_family, clause_slot,
                    well_zone, required_clearance, allowed_ops_json, status,
                    supersedes_json, effective_start_utc, effective_end_utc,
                    pressure_limit_mpa, temp_limit_degc, flow_limit_m3h,
                    exposure_rank, title, body
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(c["clause_id"]),
                    edition.version_num,
                    str(c.get("sop_id", "")),
                    str(c.get("sop_family", "DEFAULT_FAMILY")),
                    str(c.get("clause_slot", c["clause_id"])),
                    str(c["well_zone"]),
                    int(c.get("required_clearance", 1)),
                    json.dumps(list(c.get("allowed_ops", ())), ensure_ascii=False),
                    str(c.get("status", "ACTIVE")).upper(),
                    json.dumps(list(c.get("supersedes_ids", ())), ensure_ascii=False),
                    str(c.get("effective_start_utc", edition.effective_start_utc)),
                    str(c.get("effective_end_utc", edition.effective_end_utc)),
                    float(c.get("pressure_limit_mpa", 0.0)),
                    float(c.get("temp_limit_degc", 0.0)),
                    float(c.get("flow_limit_m3h", 0.0)),
                    int(c.get("exposure_rank", 1)),
                    str(c.get("title", "")),
                    str(c.get("body", "")),
                ),
            )

    def ensure_seeded(self, seed_payload: dict[str, Any]) -> SopEditionRecord:
        """Seed initial edition v1 if vault has no active edition yet."""
        with self.store.immediate_tx() as conn:
            active_meta = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'active_version'"
            ).fetchone()
            if active_meta is not None:
                ver = int(active_meta["value"])
                row = conn.execute(
                    "SELECT * FROM sop_editions WHERE version_num = ?", (ver,)
                ).fetchone()
                if row is not None:
                    return self._row_to_edition(row)

            clauses = tuple(dict(c) for c in seed_payload.get("clauses", ()))
            payload_digest = sha256_digest(list(clauses))
            ver = int(seed_payload.get("version_num", 1))
            edition_id = str(seed_payload.get("edition_id", f"ED-{ver:04d}"))
            config_hash = self._compute_config_hash(ver, edition_id, payload_digest)
            edition = SopEditionRecord(
                version_num=ver,
                edition_id=edition_id,
                status="ACTIVE",
                config_hash=config_hash,
                payload_digest=payload_digest,
                effective_start_utc=str(seed_payload.get("effective_start_utc", "2026-01-01T00:00:00Z")),
                effective_end_utc=str(seed_payload.get("effective_end_utc", "2027-01-01T00:00:00Z")),
                author=str(seed_payload.get("author", "system")),
                note=str(seed_payload.get("note", "Initial seed")),
                created_utc=_utc_now_iso(),
                clauses=clauses,
            )
            self._insert_edition_rows(conn, edition)
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('active_version', ?)",
                (str(ver),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('config_hash', ?)",
                (config_hash,),
            )
        self._broadcast_invalidation("init", edition.config_hash, edition.version_num, "SEED_INIT")
        return edition

    def get_active_edition(self) -> SopEditionRecord:
        """Return currently active SOP edition snapshot."""
        with self.store.connect() as conn:
            row = conn.execute(
                """
                SELECT e.* FROM sop_editions e
                JOIN vault_meta m ON m.key = 'active_version' AND CAST(m.value AS INTEGER) = e.version_num
                """
            ).fetchone()
            if row is None:
                raise EditionNotFoundError("No active SOP edition found in vault")
            return self._row_to_edition(row)

    def publish_edition(
        self,
        expected_version: int,
        edition_id: str,
        clauses: Sequence[dict[str, Any]],
        effective_start_utc: str,
        effective_end_utc: str,
        author: str,
        note: str = "",
    ) -> EditionMutationResult:
        """Atomically publish a new SOP edition under BEGIN IMMEDIATE optimistic lock."""
        with self.store.immediate_tx() as conn:
            active_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'active_version'"
            ).fetchone()
            current_ver = int(active_row["value"]) if active_row is not None else 0
            if expected_version != current_ver:
                raise OptimisticLockConflictError(expected_version, current_ver)

            old_hash_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'config_hash'"
            ).fetchone()
            old_hash = str(old_hash_row["value"]) if old_hash_row is not None else "init"

            max_row = conn.execute("SELECT COALESCE(MAX(version_num), 0) AS mx FROM sop_editions").fetchone()
            next_ver = int(max_row["mx"]) + 1
            if current_ver > 0:
                conn.execute(
                    "UPDATE sop_editions SET status = 'HISTORICAL' WHERE version_num = ?",
                    (current_ver,),
                )

            norm_clauses = tuple(dict(c) for c in clauses)
            payload_digest = sha256_digest(list(norm_clauses))
            new_hash = self._compute_config_hash(next_ver, edition_id, payload_digest)
            edition = SopEditionRecord(
                version_num=next_ver,
                edition_id=edition_id,
                status="ACTIVE",
                config_hash=new_hash,
                payload_digest=payload_digest,
                effective_start_utc=effective_start_utc,
                effective_end_utc=effective_end_utc,
                author=author,
                note=note,
                created_utc=_utc_now_iso(),
                clauses=norm_clauses,
            )
            self._insert_edition_rows(conn, edition)
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('active_version', ?)",
                (str(next_ver),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('config_hash', ?)",
                (new_hash,),
            )

        event = self._broadcast_invalidation(old_hash, edition.config_hash, edition.version_num, "PUBLISH")
        return EditionMutationResult(action="PUBLISH", edition=edition, invalidation_event=event)

    def revoke_clause(
        self,
        expected_version: int,
        clause_id: str,
        author: str,
        reason: str = "Revoked due to wellbore integrity policy",
    ) -> EditionMutationResult:
        """Create a new edition marking clause_id REVOKED under optimistic lock."""
        with self.store.immediate_tx() as conn:
            active_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'active_version'"
            ).fetchone()
            current_ver = int(active_row["value"]) if active_row is not None else 0
            if expected_version != current_ver:
                raise OptimisticLockConflictError(expected_version, current_ver)

            cur_edition_row = conn.execute(
                "SELECT * FROM sop_editions WHERE version_num = ?", (current_ver,)
            ).fetchone()
            if cur_edition_row is None:
                raise EditionNotFoundError(f"Active edition {current_ver} missing")
            cur_ed = self._row_to_edition(cur_edition_row)

            found = False
            updated_clauses: list[dict[str, Any]] = []
            for item in cur_ed.clauses:
                copy_item = dict(item)
                if copy_item.get("clause_id") == clause_id:
                    copy_item["status"] = "REVOKED"
                    found = True
                updated_clauses.append(copy_item)
            if not found:
                raise EditionNotFoundError(f"Clause {clause_id} not found in version {current_ver}")

            max_row = conn.execute("SELECT COALESCE(MAX(version_num), 0) AS mx FROM sop_editions").fetchone()
            next_ver = int(max_row["mx"]) + 1
            conn.execute(
                "UPDATE sop_editions SET status = 'HISTORICAL' WHERE version_num = ?",
                (current_ver,),
            )
            payload_digest = sha256_digest(updated_clauses)
            new_id = f"{cur_ed.edition_id}-R{next_ver}"
            new_hash = self._compute_config_hash(next_ver, new_id, payload_digest)
            new_ed = SopEditionRecord(
                version_num=next_ver,
                edition_id=new_id,
                status="ACTIVE",
                config_hash=new_hash,
                payload_digest=payload_digest,
                effective_start_utc=cur_ed.effective_start_utc,
                effective_end_utc=cur_ed.effective_end_utc,
                author=author,
                note=f"Revoked {clause_id}: {reason}",
                created_utc=_utc_now_iso(),
                clauses=tuple(updated_clauses),
            )
            self._insert_edition_rows(conn, new_ed)
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('active_version', ?)",
                (str(next_ver),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('config_hash', ?)",
                (new_hash,),
            )

        event = self._broadcast_invalidation(cur_ed.config_hash, new_ed.config_hash, new_ed.version_num, "REVOKE")
        return EditionMutationResult(action="REVOKE", edition=new_ed, invalidation_event=event)

    def rollback_to_version(
        self,
        expected_version: int,
        target_version: int,
        author: str,
        note: str = "",
    ) -> EditionMutationResult:
        """Roll back active SOP pointer by creating a new monotonic version from target snapshot."""
        with self.store.immediate_tx() as conn:
            active_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'active_version'"
            ).fetchone()
            current_ver = int(active_row["value"]) if active_row is not None else 0
            if expected_version != current_ver:
                raise OptimisticLockConflictError(expected_version, current_ver)

            target_row = conn.execute(
                "SELECT * FROM sop_editions WHERE version_num = ?", (target_version,)
            ).fetchone()
            if target_row is None:
                raise EditionNotFoundError(f"Target version {target_version} does not exist")
            target_ed = self._row_to_edition(target_row)

            old_hash_row = conn.execute(
                "SELECT value FROM vault_meta WHERE key = 'config_hash'"
            ).fetchone()
            old_hash = str(old_hash_row["value"]) if old_hash_row is not None else "init"

            max_row = conn.execute("SELECT COALESCE(MAX(version_num), 0) AS mx FROM sop_editions").fetchone()
            next_ver = int(max_row["mx"]) + 1
            conn.execute(
                "UPDATE sop_editions SET status = 'ROLLED_BACK' WHERE version_num = ?",
                (current_ver,),
            )
            rb_id = f"{target_ed.edition_id}-RB{next_ver}"
            new_hash = self._compute_config_hash(next_ver, rb_id, target_ed.payload_digest)
            new_ed = SopEditionRecord(
                version_num=next_ver,
                edition_id=rb_id,
                status="ACTIVE",
                config_hash=new_hash,
                payload_digest=target_ed.payload_digest,
                effective_start_utc=target_ed.effective_start_utc,
                effective_end_utc=target_ed.effective_end_utc,
                author=author,
                note=note or f"Rollback from v{current_ver} to v{target_version}",
                created_utc=_utc_now_iso(),
                clauses=target_ed.clauses,
            )
            self._insert_edition_rows(conn, new_ed)
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('active_version', ?)",
                (str(next_ver),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO vault_meta (key, value) VALUES ('config_hash', ?)",
                (new_hash,),
            )

        event = self._broadcast_invalidation(old_hash, new_ed.config_hash, new_ed.version_num, "ROLLBACK")
        return EditionMutationResult(action="ROLLBACK", edition=new_ed, invalidation_event=event)
