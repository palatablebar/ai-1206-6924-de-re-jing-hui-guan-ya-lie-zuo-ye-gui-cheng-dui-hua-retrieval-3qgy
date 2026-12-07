"""Data contracts and protocols for SOP edition versioning and cache invalidation."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


class OptimisticLockConflictError(RuntimeError):
    """Raised when an edition mutation supplies a stale expected_version."""

    def __init__(self, expected_version: int, current_version: int) -> None:
        self.expected_version = expected_version
        self.current_version = current_version
        super().__init__(
            f"Optimistic lock conflict: expected version {expected_version}, active version is {current_version}"
        )


class EditionNotFoundError(LookupError):
    """Raised when rollback target version or clause ID does not exist."""


class CacheInvalidationTarget(Protocol):
    """Public cache invalidation protocol implemented by downstream modules."""

    def invalidate_cache(self, new_config_hash: str) -> int:
        ...


@dataclass(frozen=True)
class SopEditionRecord:
    """Immutable snapshot of a published SOP edition."""

    version_num: int
    edition_id: str
    status: str
    config_hash: str
    payload_digest: str
    effective_start_utc: str
    effective_end_utc: str
    author: str
    note: str
    created_utc: str
    clauses: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self, include_clauses: bool = False) -> dict[str, Any]:
        out = {
            "version_num": self.version_num,
            "edition_id": self.edition_id,
            "status": self.status,
            "config_hash": self.config_hash,
            "payload_digest": self.payload_digest,
            "effective_start_utc": self.effective_start_utc,
            "effective_end_utc": self.effective_end_utc,
            "author": self.author,
            "note": self.note,
            "created_utc": self.created_utc,
            "clause_count": len(self.clauses),
        }
        if include_clauses:
            out["clauses"] = [dict(c) for c in self.clauses]
        return out


@dataclass(frozen=True)
class InvalidationEvent:
    """Broadcast event dispatched when edition config_hash changes."""

    old_config_hash: str
    new_config_hash: str
    version_num: int
    action: str
    cleared_by_module: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EditionMutationResult:
    """Outcome of publish, revoke, or rollback edition transition."""

    action: str
    edition: SopEditionRecord
    invalidation_event: InvalidationEvent

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "edition": self.edition.to_dict(),
            "invalidation_event": self.invalidation_event.to_dict(),
        }
