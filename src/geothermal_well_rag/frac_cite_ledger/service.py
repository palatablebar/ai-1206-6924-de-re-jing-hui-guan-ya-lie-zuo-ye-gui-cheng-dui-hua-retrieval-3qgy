"""SHA-256 hash-chained citation ledger with config-bound cache and atomic os.replace export."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from geothermal_well_rag.frac_cite_ledger.contracts import (
    GENESIS_HASH,
    ChecklistLedgerEntry,
    LedgerExportReceipt,
    LedgerVerificationResult,
)
from geothermal_well_rag.sqlite_store import SQLiteWalStore, canonical_json, sha256_digest


class FracCiteLedgerService:
    """Persists tamper-evident fracturing checklist receipts and exports atomically."""

    def __init__(self, store: SQLiteWalStore, initial_config_hash: str = "init") -> None:
        self.store = store
        self.active_config_hash = initial_config_hash
        self._summary_cache: dict[str, list[ChecklistLedgerEntry]] = {}
        self.invalidation_count = 0

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Invalidate cached receipt summaries when edition config_hash changes."""
        cleared = len(self._summary_cache)
        self._summary_cache.clear()
        self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self.active_config_hash,
            "cached_entries": len(self._summary_cache),
            "invalidation_count": self.invalidation_count,
        }

    @staticmethod
    def _compute_entry_hash(
        prev_hash: str,
        entry_id: str,
        timestamp_utc: str,
        operator_id: str,
        well_zone: str,
        config_hash: str,
        query_digest: str,
        cited_clause_ids: Sequence[str],
        revoked_blocked_ids: Sequence[str],
        verdict: str,
        payload: dict[str, Any],
    ) -> str:
        envelope = {
            "prev_hash": prev_hash,
            "entry_id": entry_id,
            "timestamp_utc": timestamp_utc,
            "operator_id": operator_id,
            "well_zone": well_zone,
            "config_hash": config_hash,
            "query_digest": query_digest,
            "cited_clause_ids": list(cited_clause_ids),
            "revoked_blocked_ids": list(revoked_blocked_ids),
            "verdict": verdict,
            "payload": payload,
        }
        return sha256_digest(envelope)

    def append_receipt(
        self,
        operator_id: str,
        well_zone: str,
        config_hash: str,
        query_text: str,
        cited_clause_ids: Sequence[str],
        revoked_blocked_ids: Sequence[str],
        verdict: str,
        payload: dict[str, Any],
    ) -> ChecklistLedgerEntry:
        """Append a hash-chained operational checklist receipt inside BEGIN IMMEDIATE."""
        if config_hash != self.active_config_hash:
            self.invalidate_cache(config_hash)

        entry_id = f"CHK-{uuid.uuid4().hex[:12].upper()}"
        timestamp_utc = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        query_digest = sha256_digest(query_text)
        cited = tuple(str(c) for c in cited_clause_ids)
        revoked = tuple(str(r) for r in revoked_blocked_ids)

        with self.store.immediate_tx() as conn:
            last = conn.execute(
                "SELECT entry_hash FROM cite_ledger ORDER BY seq_no DESC LIMIT 1"
            ).fetchone()
            prev_hash = str(last["entry_hash"]) if last is not None else GENESIS_HASH
            entry_hash = self._compute_entry_hash(
                prev_hash=prev_hash,
                entry_id=entry_id,
                timestamp_utc=timestamp_utc,
                operator_id=operator_id,
                well_zone=well_zone,
                config_hash=config_hash,
                query_digest=query_digest,
                cited_clause_ids=cited,
                revoked_blocked_ids=revoked,
                verdict=verdict,
                payload=payload,
            )
            cur = conn.execute(
                """
                INSERT INTO cite_ledger (
                    entry_id, timestamp_utc, operator_id, well_zone, config_hash,
                    query_digest, cited_clause_ids_json, revoked_blocked_ids_json,
                    verdict, payload_json, prev_hash, entry_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    timestamp_utc,
                    operator_id,
                    well_zone,
                    config_hash,
                    query_digest,
                    json.dumps(list(cited), ensure_ascii=False),
                    json.dumps(list(revoked), ensure_ascii=False),
                    verdict,
                    canonical_json(payload),
                    prev_hash,
                    entry_hash,
                ),
            )
            seq_no = int(cur.lastrowid)

        self._summary_cache.clear()
        return ChecklistLedgerEntry(
            seq_no=seq_no,
            entry_id=entry_id,
            timestamp_utc=timestamp_utc,
            operator_id=operator_id,
            well_zone=well_zone,
            config_hash=config_hash,
            query_digest=query_digest,
            cited_clause_ids=cited,
            revoked_blocked_ids=revoked,
            verdict=verdict,
            payload=dict(payload),
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )

    def list_receipts(self, limit: int = 50, config_hash: str | None = None) -> list[ChecklistLedgerEntry]:
        """List ledger receipts, using config_hash-bound cache when querying current config."""
        target_hash = config_hash or self.active_config_hash
        cache_key = f"{target_hash}:{limit}"
        if cache_key in self._summary_cache:
            return list(self._summary_cache[cache_key])

        with self.store.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM cite_ledger ORDER BY seq_no DESC LIMIT ?",
                (limit,),
            ).fetchall()

        entries = [
            ChecklistLedgerEntry(
                seq_no=int(r["seq_no"]),
                entry_id=str(r["entry_id"]),
                timestamp_utc=str(r["timestamp_utc"]),
                operator_id=str(r["operator_id"]),
                well_zone=str(r["well_zone"]),
                config_hash=str(r["config_hash"]),
                query_digest=str(r["query_digest"]),
                cited_clause_ids=tuple(json.loads(str(r["cited_clause_ids_json"]))),
                revoked_blocked_ids=tuple(json.loads(str(r["revoked_blocked_ids_json"]))),
                verdict=str(r["verdict"]),
                payload=json.loads(str(r["payload_json"])),
                prev_hash=str(r["prev_hash"]),
                entry_hash=str(r["entry_hash"]),
            )
            for r in rows
        ]
        self._summary_cache[cache_key] = entries
        return list(entries)

    def verify_chain(self) -> LedgerVerificationResult:
        """Recompute SHA-256 chain from genesis to detect any tampered or missing receipt."""
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM cite_ledger ORDER BY seq_no ASC").fetchall()

        expected_prev = GENESIS_HASH
        for r in rows:
            seq_no = int(r["seq_no"])
            if str(r["prev_hash"]) != expected_prev:
                return LedgerVerificationResult(
                    valid=False,
                    checked_count=seq_no,
                    broken_seq_no=seq_no,
                    reason=f"prev_hash mismatch at seq_no={seq_no}",
                )
            recomputed = self._compute_entry_hash(
                prev_hash=str(r["prev_hash"]),
                entry_id=str(r["entry_id"]),
                timestamp_utc=str(r["timestamp_utc"]),
                operator_id=str(r["operator_id"]),
                well_zone=str(r["well_zone"]),
                config_hash=str(r["config_hash"]),
                query_digest=str(r["query_digest"]),
                cited_clause_ids=json.loads(str(r["cited_clause_ids_json"])),
                revoked_blocked_ids=json.loads(str(r["revoked_blocked_ids_json"])),
                verdict=str(r["verdict"]),
                payload=json.loads(str(r["payload_json"])),
            )
            if recomputed != str(r["entry_hash"]):
                return LedgerVerificationResult(
                    valid=False,
                    checked_count=seq_no,
                    broken_seq_no=seq_no,
                    reason=f"entry_hash mismatch at seq_no={seq_no}",
                )
            expected_prev = recomputed

        return LedgerVerificationResult(
            valid=True,
            checked_count=len(rows),
            broken_seq_no=None,
            reason="HASH_CHAIN_INTACT" if rows else "EMPTY_LEDGER_VALID",
        )

    def export_ledger_atomic(self, output_path: str | Path) -> LedgerExportReceipt:
        """Write full ledger JSON to temp file, fsync, and atomically swap via os.replace."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        entries = list(reversed(self.list_receipts(limit=10000)))
        verification = self.verify_chain()
        doc = {
            "config_hash": self.active_config_hash,
            "verification": verification.to_dict(),
            "entries": [e.to_dict() for e in entries],
        }
        raw_bytes = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        export_digest = sha256_digest(doc)

        fd, tmp_name = tempfile.mkstemp(prefix=".ledger_export_", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

        return LedgerExportReceipt(
            output_path=str(target),
            entry_count=len(entries),
            config_hash=self.active_config_hash,
            export_digest=export_digest,
        )
