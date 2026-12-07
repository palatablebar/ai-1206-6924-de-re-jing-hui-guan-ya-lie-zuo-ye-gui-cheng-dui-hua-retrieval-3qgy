"""Data contracts for SHA-256 hash-chained checklist receipts and atomic JSON export."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class ChecklistLedgerEntry:
    """Single immutable audit entry in the geothermal fracturing checklist ledger."""

    seq_no: int
    entry_id: str
    timestamp_utc: str
    operator_id: str
    well_zone: str
    config_hash: str
    query_digest: str
    cited_clause_ids: tuple[str, ...]
    revoked_blocked_ids: tuple[str, ...]
    verdict: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq_no": self.seq_no,
            "entry_id": self.entry_id,
            "timestamp_utc": self.timestamp_utc,
            "operator_id": self.operator_id,
            "well_zone": self.well_zone,
            "config_hash": self.config_hash,
            "query_digest": self.query_digest,
            "cited_clause_ids": list(self.cited_clause_ids),
            "revoked_blocked_ids": list(self.revoked_blocked_ids),
            "verdict": self.verdict,
            "payload": dict(self.payload),
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


@dataclass(frozen=True)
class LedgerVerificationResult:
    """Hash-chain audit check result over all persisted ledger entries."""

    valid: bool
    checked_count: int
    broken_seq_no: int | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LedgerExportReceipt:
    """Metadata describing an atomic os.replace JSON ledger export."""

    output_path: str
    entry_count: int
    config_hash: str
    export_digest: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
