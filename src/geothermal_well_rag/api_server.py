"""Standard-library ThreadingHTTPServer JSON API for geothermal_well_rag."""

from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from geothermal_well_rag.geo_edition_vault import (
    EditionNotFoundError,
    OptimisticLockConflictError,
)
from geothermal_well_rag.rag_orchestrator import GeothermalRagOrchestrator


ROUTES_MANIFEST = [
    {"method": "GET", "path": "/healthz", "summary": "Service liveness & active config_hash"},
    {"method": "GET", "path": "/routes", "summary": "Available JSON API routes"},
    {"method": "GET", "path": "/api/editions/current", "summary": "Get active SOP edition"},
    {"method": "POST", "path": "/api/editions/publish", "summary": "Publish SOP edition (optimistic lock)"},
    {"method": "POST", "path": "/api/editions/revoke", "summary": "Revoke clause & broadcast invalidation"},
    {"method": "POST", "path": "/api/editions/rollback", "summary": "Rollback to target SOP version"},
    {"method": "POST", "path": "/api/rag/query", "summary": "Run multi-turn geothermal SOP RAG query"},
    {"method": "POST", "path": "/api/acl/check", "summary": "Pre-check well-zone ACL & UTC window"},
    {"method": "GET", "path": "/api/ledger/receipts", "summary": "List SHA-256 checklist receipts"},
    {"method": "POST", "path": "/api/ledger/verify", "summary": "Verify ledger SHA-256 hash chain"},
    {"method": "POST", "path": "/api/ledger/export", "summary": "Atomic os.replace JSON export"},
    {"method": "POST", "path": "/api/eval/run", "summary": "Run offline Recall@K & zero-leak eval"},
]


class GeothermalHttpHandler(BaseHTTPRequestHandler):
    """HTTP JSON request handler backed by GeothermalRagOrchestrator."""

    orchestrator: GeothermalRagOrchestrator

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/healthz":
            edition = self.orchestrator.vault.get_active_edition()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "service": "geothermal_well_rag",
                    "active_version": edition.version_num,
                    "edition_id": edition.edition_id,
                    "config_hash": edition.config_hash,
                },
            )
            return

        if path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": ROUTES_MANIFEST})
            return

        if path == "/api/editions/current":
            edition = self.orchestrator.vault.get_active_edition()
            include_clauses = qs.get("include_clauses", ["0"])[0] in {"1", "true", "yes"}
            self._send_json(HTTPStatus.OK, {"edition": edition.to_dict(include_clauses=include_clauses)})
            return

        if path == "/api/ledger/receipts":
            limit = int(qs.get("limit", ["20"])[0])
            receipts = self.orchestrator.ledger.list_receipts(limit=limit)
            self._send_json(
                HTTPStatus.OK,
                {
                    "count": len(receipts),
                    "config_hash": self.orchestrator.ledger.active_config_hash,
                    "receipts": [r.to_dict() for r in receipts],
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()
            if path == "/api/rag/query":
                result = self.orchestrator.ask_checklist(
                    operator_dict=body["operator"],
                    turns=body["turns"],
                    query_utc=str(body.get("query_utc", "2026-06-15T08:00:00Z")),
                    record_ledger=bool(body.get("record_ledger", True)),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/acl/check":
                result = self.orchestrator.check_acl(
                    operator_dict=body["operator"],
                    query_utc=str(body.get("query_utc", "2026-06-15T08:00:00Z")),
                    requested_zones=body.get("requested_zones", ()),
                    requested_ops=body.get("requested_ops", ()),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/editions/publish":
                mut = self.orchestrator.publish_edition(
                    expected_version=int(body["expected_version"]),
                    edition_id=str(body["edition_id"]),
                    clauses=body["clauses"],
                    effective_start_utc=str(body["effective_start_utc"]),
                    effective_end_utc=str(body["effective_end_utc"]),
                    author=str(body.get("author", "api_operator")),
                    note=str(body.get("note", "")),
                )
                self._send_json(HTTPStatus.OK, mut.to_dict())
                return

            if path == "/api/editions/revoke":
                mut = self.orchestrator.revoke_clause(
                    expected_version=int(body["expected_version"]),
                    clause_id=str(body["clause_id"]),
                    author=str(body.get("author", "api_operator")),
                    reason=str(body.get("reason", "Revoked via API")),
                )
                self._send_json(HTTPStatus.OK, mut.to_dict())
                return

            if path == "/api/editions/rollback":
                mut = self.orchestrator.rollback_edition(
                    expected_version=int(body["expected_version"]),
                    target_version=int(body["target_version"]),
                    author=str(body.get("author", "api_operator")),
                    note=str(body.get("note", "")),
                )
                self._send_json(HTTPStatus.OK, mut.to_dict())
                return

            if path == "/api/ledger/verify":
                ver = self.orchestrator.ledger.verify_chain()
                self._send_json(HTTPStatus.OK, ver.to_dict())
                return

            if path == "/api/ledger/export":
                out_path = str(body.get("output_path", self.orchestrator.project_root / "data" / "ledger_export.json"))
                exp = self.orchestrator.ledger.export_ledger_atomic(out_path)
                self._send_json(HTTPStatus.OK, exp.to_dict())
                return

            if path == "/api/eval/run":
                summary = self.orchestrator.evaluate_suite(body["cases"])
                self._send_json(HTTPStatus.OK, summary.to_dict())
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path})
        except OptimisticLockConflictError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": "OPTIMISTIC_LOCK_CONFLICT",
                    "expected_version": exc.expected_version,
                    "current_version": exc.current_version,
                    "detail": str(exc),
                },
            )
        except EditionNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "EDITION_NOT_FOUND", "detail": str(exc)})
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "BAD_REQUEST", "detail": str(exc)})


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    orchestrator: GeothermalRagOrchestrator | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to the given orchestrator."""
    orch = orchestrator or GeothermalRagOrchestrator()

    class BoundHandler(GeothermalHttpHandler):
        pass

    BoundHandler.orchestrator = orch
    return ThreadingHTTPServer((host, port), BoundHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start geothermal_well_rag HTTP API server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    orch = GeothermalRagOrchestrator(db_path=args.db_path)
    server = create_http_server(host=args.host, port=args.port, orchestrator=orch)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
