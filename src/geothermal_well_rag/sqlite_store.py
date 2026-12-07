"""SQLite WAL persistence driver for geothermal well SOP editions and audit ledger."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vault_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sop_editions (
    version_num INTEGER PRIMARY KEY,
    edition_id TEXT NOT NULL,
    status TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    effective_start_utc TEXT NOT NULL,
    effective_end_utc TEXT NOT NULL,
    author TEXT NOT NULL,
    note TEXT NOT NULL,
    clauses_json TEXT NOT NULL,
    created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sop_clauses (
    clause_id TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    sop_id TEXT NOT NULL,
    sop_family TEXT NOT NULL,
    clause_slot TEXT NOT NULL,
    well_zone TEXT NOT NULL,
    required_clearance INTEGER NOT NULL,
    allowed_ops_json TEXT NOT NULL,
    status TEXT NOT NULL,
    supersedes_json TEXT NOT NULL,
    effective_start_utc TEXT NOT NULL,
    effective_end_utc TEXT NOT NULL,
    pressure_limit_mpa REAL NOT NULL,
    temp_limit_degc REAL NOT NULL,
    flow_limit_m3h REAL NOT NULL,
    exposure_rank INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (version_num, clause_id)
);

CREATE TABLE IF NOT EXISTS cite_ledger (
    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id TEXT NOT NULL UNIQUE,
    timestamp_utc TEXT NOT NULL,
    operator_id TEXT NOT NULL,
    well_zone TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    query_digest TEXT NOT NULL,
    cited_clause_ids_json TEXT NOT NULL,
    revoked_blocked_ids_json TEXT NOT NULL,
    verdict TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
"""


def canonical_json(data: Any) -> str:
    """Serialize data deterministically for hashing and digest computation."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_digest(data: Any) -> str:
    """Compute SHA-256 hex digest over canonical JSON or string data."""
    raw = data if isinstance(data, str) else canonical_json(data)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SQLiteWalStore:
    """Thread-safe SQLite WAL store with BEGIN IMMEDIATE transaction support."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL journal mode."""
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def immediate_tx(self) -> Iterator[sqlite3.Connection]:
        """Execute a block inside SQLite BEGIN IMMEDIATE optimistic transaction."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """Read metadata value by key."""
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM vault_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row is not None else default
