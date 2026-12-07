"""Command-line interface for geothermal_well_rag operations, demo, and degraded runs."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from geothermal_well_rag.api_server import create_http_server
from geothermal_well_rag.rag_orchestrator import GeothermalRagOrchestrator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geothermal-well-rag",
        description="Geothermal well reinjection & fracturing SOP conversational RAG CLI",
    )
    parser.add_argument("--db-path", default=None, help="Path to SQLite WAL database")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run standard end-to-end demo in isolated temp DB")
    sub.add_parser("degraded", help="Run dirty/degraded scenarios from sample_data")

    serve_p = sub.add_parser("serve", help="Start standard-library HTTP API server")
    serve_p.add_argument("--host", default="0.0.0.0")
    serve_p.add_argument("--port", type=int, default=8000)

    q_p = sub.add_parser("query", help="Ask multi-turn fracturing SOP query")
    q_p.add_argument("--operator-id", default="op_east_frac_01")
    q_p.add_argument("--zones", nargs="+", default=["ZONE-EAST-REINJ", "ZONE-NORTH-HDR"])
    q_p.add_argument("--clearance", type=int, default=3)
    q_p.add_argument("--ops", nargs="+", default=["REINJECTION", "HYDRAULIC_FRAC"])
    q_p.add_argument("--query-utc", default="2026-06-15T08:00:00Z")
    q_p.add_argument("--turn", action="append", required=True, help="Conversation turn text (repeatable)")

    ed_p = sub.add_parser("edition", help="Manage SOP editions (status / revoke / rollback)")
    ed_sub = ed_p.add_subparsers(dest="edition_action", required=True)
    ed_sub.add_parser("status", help="Show active edition status")

    rev_p = ed_sub.add_parser("revoke", help="Revoke a clause under optimistic lock")
    rev_p.add_argument("--expected-version", type=int, required=True)
    rev_p.add_argument("--clause-id", required=True)
    rev_p.add_argument("--author", default="cli_operator")
    rev_p.add_argument("--reason", default="CLI revocation")

    rb_p = ed_sub.add_parser("rollback", help="Rollback to a historical edition version")
    rb_p.add_argument("--expected-version", type=int, required=True)
    rb_p.add_argument("--target-version", type=int, required=True)
    rb_p.add_argument("--author", default="cli_operator")

    eval_p = sub.add_parser("eval", help="Run offline mixed evaluation suite")
    eval_p.add_argument("--dataset", default=None, help="Path to evaluation JSON suite")

    led_p = sub.add_parser("ledger", help="Verify or export SHA-256 citation ledger")
    led_sub = led_p.add_subparsers(dest="ledger_action", required=True)
    led_sub.add_parser("verify", help="Verify SHA-256 hash chain")
    exp_p = led_sub.add_parser("export", help="Atomically export ledger JSON")
    exp_p.add_argument("--output", required=True)

    return parser


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in {"demo", "degraded"} and args.db_path is None:
        with tempfile.TemporaryDirectory(prefix="geo_well_cli_") as tmpdir:
            orch = GeothermalRagOrchestrator(db_path=Path(tmpdir) / "cli_run.sqlite3")
            out = orch.run_demo() if args.command == "demo" else orch.run_degraded()
            _print_json(out)
        return 0

    orch = GeothermalRagOrchestrator(db_path=args.db_path)

    if args.command == "demo":
        _print_json(orch.run_demo())
        return 0

    if args.command == "degraded":
        _print_json(orch.run_degraded())
        return 0

    if args.command == "serve":
        srv = create_http_server(host=args.host, port=args.port, orchestrator=orch)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
        return 0

    if args.command == "query":
        op = {
            "operator_id": args.operator_id,
            "allowed_zones": args.zones,
            "clearance_level": args.clearance,
            "certified_ops": args.ops,
        }
        _print_json(orch.ask_checklist(op, args.turn, query_utc=args.query_utc))
        return 0

    if args.command == "edition":
        if args.edition_action == "status":
            _print_json(orch.vault.get_active_edition().to_dict())
            return 0
        if args.edition_action == "revoke":
            res = orch.revoke_clause(args.expected_version, args.clause_id, args.author, args.reason)
            _print_json(res.to_dict())
            return 0
        if args.edition_action == "rollback":
            res = orch.rollback_edition(args.expected_version, args.target_version, args.author)
            _print_json(res.to_dict())
            return 0

    if args.command == "eval":
        ds_path = Path(args.dataset) if args.dataset else (orch.project_root / "sample_data" / "eval_queries_mixed.json")
        payload = json.loads(ds_path.read_text(encoding="utf-8"))
        _print_json(orch.evaluate_suite(payload["cases"]).to_dict())
        return 0

    if args.command == "ledger":
        if args.ledger_action == "verify":
            _print_json(orch.ledger.verify_chain().to_dict())
            return 0
        if args.ledger_action == "export":
            _print_json(orch.ledger.export_ledger_atomic(args.output).to_dict())
            return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
