"""Top-level pipeline orchestrator connecting all eight geothermal RAG subpackages."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any, Callable, Sequence

from geothermal_well_rag.frac_cite_ledger import FracCiteLedgerService
from geothermal_well_rag.frac_dialog_lexer import (
    INQUIRY_HISTORICAL_REVOKED,
    DialogTurn,
    FracDialogLexerService,
    LexerResult,
)
from geothermal_well_rag.geo_edition_vault import EditionMutationResult, GeoEditionVaultService
from geothermal_well_rag.injection_rev_resolver import InjectionRevResolverService, RevisionNode
from geothermal_well_rag.sqlite_store import SQLiteWalStore, sha256_digest
from geothermal_well_rag.thermal_ground_check import (
    GroundingConfig,
    SourceClauseEvidence,
    ThermalGroundCheckService,
)
from geothermal_well_rag.well_clause_fuser import (
    ClauseCorpusItem,
    FusionConfig,
    WellClauseFuserService,
)
from geothermal_well_rag.well_rag_eval import (
    EvalCasePrediction,
    EvalQueryCase,
    EvalSuiteSummary,
    WellRagEvalService,
)
from geothermal_well_rag.wellzone_acl_pruner import (
    ClauseAclRecord,
    OperatorPrincipal,
    WellzoneAclPrunerService,
)


def resolve_project_root() -> Path:
    """Locate project root directory from package file path or current working directory."""
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "configs").is_dir():
        return pkg_root
    return Path.cwd()


class GeothermalRagOrchestrator:
    """Coordinates dialog lexing, ACL pruning, DAG resolution, RRF fusion, grounding, and ledger."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        seed_path: str | Path | None = None,
    ) -> None:
        self.project_root = resolve_project_root()
        resolved_db = Path(
            db_path
            or os.environ.get("GEOTHERMAL_DB_PATH")
            or (self.project_root / "data" / "geothermal_well_rag.sqlite3")
        )
        resolved_policy = Path(
            policy_path
            or os.environ.get("GEOTHERMAL_POLICY_PATH")
            or (self.project_root / "configs" / "geothermal_rag_policy.json")
        )
        resolved_seed = Path(
            seed_path
            or os.environ.get("GEOTHERMAL_SEED_PATH")
            or (self.project_root / "configs" / "well_sops_seed.json")
        )

        self.policy_data = json.loads(resolved_policy.read_text(encoding="utf-8"))
        self.seed_data = json.loads(resolved_seed.read_text(encoding="utf-8"))
        self.policy_digest = sha256_digest(self.policy_data)

        self.store = SQLiteWalStore(resolved_db)

        dialog_cfg = self.policy_data.get("dialog", {})
        acl_cfg = self.policy_data.get("acl", {})
        rrf_cfg = FusionConfig.from_dict(self.policy_data.get("rrf", {}))
        ground_cfg = GroundingConfig.from_dict(self.policy_data.get("grounding", {}))

        self.lexer = FracDialogLexerService(
            carry_decay=float(dialog_cfg.get("carry_decay", 0.85)),
            max_history_turns=int(dialog_cfg.get("max_history_turns", 6)),
        )
        self.acl_pruner = WellzoneAclPrunerService(
            reject_on_overlap=bool(acl_cfg.get("reject_on_overlap", False)),
        )
        self.rev_resolver = InjectionRevResolverService()
        self.fuser = WellClauseFuserService(config=rrf_cfg)
        self.grounder = ThermalGroundCheckService(config=ground_cfg)
        self.ledger = FracCiteLedgerService(store=self.store)
        self.evaluator = WellRagEvalService()

        self.vault = GeoEditionVaultService(
            store=self.store,
            policy_digest=self.policy_digest,
            invalidation_targets={
                "wellzone_acl_pruner": self.acl_pruner,
                "injection_rev_resolver": self.rev_resolver,
                "frac_cite_ledger": self.ledger,
            },
        )
        active = self.vault.ensure_seeded(self.seed_data)
        self.acl_pruner.invalidate_cache(active.config_hash)
        self.rev_resolver.invalidate_cache(active.config_hash)
        self.ledger.invalidate_cache(active.config_hash)

    @staticmethod
    def _carried_value(lex_res: LexerResult, dim: str) -> float | None:
        """Effective working-condition quantity: explicit this turn or inherited with decay."""
        matched = [q.standard_value for q in lex_res.carried_quantities if q.dimension == dim]
        return matched[-1] if matched else None

    @staticmethod
    def _retrieval_term_weights(lex_res: LexerResult) -> dict[str, float]:
        """Decayed history terms for weighted BM25; physical-quantity keys stay out of text retrieval."""
        return {term: w for term, w in lex_res.history_term_weights.items() if ":" not in term}

    def check_acl(
        self,
        operator_dict: dict[str, Any],
        query_utc: str = "2026-06-15T08:00:00Z",
        requested_zones: Sequence[str] = (),
        requested_ops: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Run pre-retrieval well-zone ACL and UTC half-open window check against active edition."""
        edition = self.vault.get_active_edition()
        principal = OperatorPrincipal.from_dict(operator_dict)
        records = [ClauseAclRecord.from_dict(c) for c in edition.clauses]
        outcome = self.acl_pruner.prune_clauses(
            principal=principal,
            records=records,
            query_utc=query_utc,
            requested_ops=requested_ops,
            requested_zones=requested_zones,
            config_hash=edition.config_hash,
        )
        return outcome.to_dict()

    def ask_checklist(
        self,
        operator_dict: dict[str, Any],
        turns: Sequence[dict[str, Any] | str],
        query_utc: str = "2026-06-15T08:00:00Z",
        record_ledger: bool = True,
        pre_issuance_hook: Callable[[], None] | None = None,
        max_issuance_attempts: int = 3,
    ) -> dict[str, Any]:
        """Execute full conversational geothermal SOP retrieval and issue verified checklist.

        The recall is re-validated against the vault right before ledger issuance: if a
        concurrent publish/revoke/rollback mutated the active edition in between, the stale
        recall is discarded and recomputed on the fresh edition (bounded by
        ``max_issuance_attempts``). ``pre_issuance_hook`` is a concurrency test seam invoked
        between grounding and re-validation.
        """
        dialog_turns = [
            DialogTurn(
                turn_id=str(t.get("turn_id", f"turn_{idx + 1}")),
                raw_text=str(t.get("raw_text", "")),
            )
            if isinstance(t, dict)
            else DialogTurn(turn_id=f"turn_{idx + 1}", raw_text=str(t))
            for idx, t in enumerate(turns)
        ]
        lex_res = self.lexer.lex_conversation(dialog_turns)
        principal = OperatorPrincipal.from_dict(operator_dict)

        req_p = self._carried_value(lex_res, "pressure")
        req_t = self._carried_value(lex_res, "temperature")
        req_q = self._carried_value(lex_res, "flow_rate")
        term_weights = self._retrieval_term_weights(lex_res)
        historical_inquiry = lex_res.inquiry_mode == INQUIRY_HISTORICAL_REVOKED
        working_condition = lex_res.working_condition.to_dict()
        # Follow-up turns are elliptical by design: the OOD lexical-support gate must
        # judge the query together with the inherited (decayed) context terms.
        inherited_context = sorted(t for t, w in term_weights.items() if w >= 0.5)
        ood_query_text = (
            f"{lex_res.normalized_text} {' '.join(inherited_context)}"
            if inherited_context
            else lex_res.normalized_text
        )

        stale_recalls: list[dict[str, Any]] = []
        max_attempts = max(1, int(max_issuance_attempts))
        attempt = 0
        while True:
            attempt += 1
            edition = self.vault.get_active_edition()
            acl_records = [ClauseAclRecord.from_dict(c) for c in edition.clauses]
            acl_outcome = self.acl_pruner.prune_clauses(
                principal=principal,
                records=acl_records,
                query_utc=query_utc,
                requested_ops=lex_res.inferred_ops,
                requested_zones=lex_res.inferred_zones,
                config_hash=edition.config_hash,
            )

            rev_nodes = [
                RevisionNode.from_dict({**c, "edition_id": edition.edition_id})
                for c in edition.clauses
            ]
            rev_res = self.rev_resolver.resolve_lineage(
                rev_nodes,
                strict_acyclic=False,
                config_hash=edition.config_hash,
            )

            permitted_set = set(acl_outcome.permitted_clause_ids)
            active_set = set(rev_res.active_clause_ids)
            blocked_ids = {b.clause_id for b in rev_res.blocked_clauses}
            clause_by_id = {str(c["clause_id"]): c for c in edition.clauses}

            authorized_pool = [
                ClauseCorpusItem.from_dict(clause_by_id[cid])
                for cid in sorted(permitted_set & active_set)
                if cid in clause_by_id
            ]

            fusion_report = self.fuser.fuse_candidates(
                query_text=lex_res.normalized_text,
                corpus=authorized_pool,
                query_pressure_mpa=req_p,
                query_temp_degc=req_t,
                query_flow_m3h=req_q,
                query_zones=lex_res.inferred_zones,
                query_ops=lex_res.inferred_ops,
                query_term_weights=term_weights,
            )

            evidence_list = [
                SourceClauseEvidence(
                    clause_id=hit.clause_id,
                    sop_id=hit.sop_id,
                    well_zone=hit.well_zone,
                    title=str(clause_by_id[hit.clause_id].get("title", "")),
                    body=str(clause_by_id[hit.clause_id].get("body", "")),
                    pressure_limit_mpa=float(clause_by_id[hit.clause_id].get("pressure_limit_mpa", 0.0)),
                    temp_limit_degc=float(clause_by_id[hit.clause_id].get("temp_limit_degc", 0.0)),
                    flow_limit_m3h=float(clause_by_id[hit.clause_id].get("flow_limit_m3h", 0.0)),
                    calibrated_logit=hit.calibrated_logit,
                    matched_terms=hit.matched_terms,
                    status=str(clause_by_id[hit.clause_id].get("status", "ACTIVE")).upper(),
                )
                for hit in fusion_report.hits
            ]

            grounded = self.grounder.build_and_verify_checklist(
                query_text=ood_query_text,
                evidence_list=evidence_list,
                blocked_clause_ids=blocked_ids,
                requested_pressure_mpa=req_p,
                requested_temp_degc=req_t,
                requested_flow_m3h=req_q,
                historical_inquiry=historical_inquiry,
                working_condition=working_condition,
            )

            if pre_issuance_hook is not None:
                pre_issuance_hook()

            fresh = self.vault.get_active_edition()
            if fresh.config_hash == edition.config_hash:
                break

            # Concurrent edition mutation between recall and issuance: the old recall
            # results are invalid and must never reach the issued checklist.
            fresh_status = {
                str(c["clause_id"]): str(c.get("status", "ACTIVE")).upper() for c in fresh.clauses
            }
            stale_recalls.append(
                {
                    "attempt": attempt,
                    "recalled_edition_version": edition.version_num,
                    "recalled_config_hash": edition.config_hash,
                    "superseding_edition_version": fresh.version_num,
                    "discarded_cited_clause_ids": list(grounded.cited_clause_ids),
                    "invalidated_cited_clause_ids": [
                        cid for cid in grounded.cited_clause_ids if fresh_status.get(cid) != "ACTIVE"
                    ],
                }
            )
            if attempt >= max_attempts:
                grounded = dataclasses.replace(
                    grounded,
                    decision="ABSTAIN_EDITION_MUTATED",
                    checklist_items=(),
                    cited_clause_ids=(),
                    parameter_warnings=tuple(grounded.parameter_warnings)
                    + ("EDITION_MUTATED_BEFORE_ISSUANCE: recall invalidated by concurrent edition mutation",),
                )
                edition = fresh
                blocked_ids = {
                    str(c["clause_id"])
                    for c in fresh.clauses
                    if str(c.get("status", "ACTIVE")).upper() in {"REVOKED", "DEPRECATED", "SUPERSEDED"}
                }
                break

        zone_label = ",".join(lex_res.inferred_zones) if lex_res.inferred_zones else "MULTI_ZONE"
        receipt_dict: dict[str, Any] | None = None
        if record_ledger:
            receipt = self.ledger.append_receipt(
                operator_id=principal.operator_id,
                well_zone=zone_label,
                config_hash=edition.config_hash,
                query_text=lex_res.raw_text,
                cited_clause_ids=grounded.cited_clause_ids,
                revoked_blocked_ids=sorted(blocked_ids),
                verdict=grounded.decision,
                payload={
                    "edition_version": edition.version_num,
                    "working_condition": working_condition,
                    "inquiry_mode": lex_res.inquiry_mode,
                    "issuance_attempts": attempt,
                    "stale_recalls": list(stale_recalls),
                    "checklist_items": [i.to_dict() for i in grounded.checklist_items],
                    "warnings": list(grounded.parameter_warnings),
                },
            )
            receipt_dict = receipt.to_dict()

        return {
            "edition_version": edition.version_num,
            "edition_id": edition.edition_id,
            "config_hash": edition.config_hash,
            "working_condition": working_condition,
            "inquiry_mode": lex_res.inquiry_mode,
            "issuance_attempts": attempt,
            "stale_recalls": stale_recalls,
            "lexer": lex_res.to_dict(),
            "acl_prune": acl_outcome.to_dict(),
            "revision_dag": rev_res.to_dict(),
            "fusion": fusion_report.to_dict(),
            "grounding": grounded.to_dict(),
            "ledger_receipt": receipt_dict,
        }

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
        """Publish a new SOP edition and invalidate downstream caches."""
        return self.vault.publish_edition(
            expected_version=expected_version,
            edition_id=edition_id,
            clauses=clauses,
            effective_start_utc=effective_start_utc,
            effective_end_utc=effective_end_utc,
            author=author,
            note=note,
        )

    def revoke_clause(
        self,
        expected_version: int,
        clause_id: str,
        author: str,
        reason: str = "Revoked",
    ) -> EditionMutationResult:
        """Revoke an SOP clause and advance edition version."""
        return self.vault.revoke_clause(
            expected_version=expected_version,
            clause_id=clause_id,
            author=author,
            reason=reason,
        )

    def rollback_edition(
        self,
        expected_version: int,
        target_version: int,
        author: str,
        note: str = "",
    ) -> EditionMutationResult:
        """Roll back to target_version and invalidate downstream caches."""
        return self.vault.rollback_to_version(
            expected_version=expected_version,
            target_version=target_version,
            author=author,
            note=note,
        )

    def evaluate_suite(self, cases_data: Sequence[dict[str, Any]]) -> EvalSuiteSummary:
        """Run offline RAG evaluation over a list of serialized EvalQueryCase objects."""
        cases = [EvalQueryCase.from_dict(c) for c in cases_data]
        edition = self.vault.get_active_edition()
        clause_status = {str(c["clause_id"]): str(c.get("status", "ACTIVE")).upper() for c in edition.clauses}
        clause_zone = {str(c["clause_id"]): str(c.get("well_zone", "")) for c in edition.clauses}

        def runner(case: EvalQueryCase) -> EvalCasePrediction:
            op = {
                "operator_id": case.operator_id,
                "allowed_zones": list(case.allowed_zones),
                "clearance_level": case.clearance_level,
                "certified_ops": list(case.certified_ops),
            }
            res = self.ask_checklist(op, case.turns, query_utc=case.query_utc, record_ledger=False)
            retrieved = [h["clause_id"] for h in res["fusion"]["hits"]]
            cited = list(res["grounding"]["cited_clause_ids"])
            items = res["grounding"]["checklist_items"]
            grounded_cnt = sum(1 for i in items if i["verdict"] == "GROUNDED")
            abstained = res["grounding"]["decision"] == "ABSTAIN_OOD"

            allowed_zones = set(case.allowed_zones)
            all_out = set(retrieved) | set(cited)
            acl_leaks = tuple(sorted(cid for cid in all_out if clause_zone.get(cid, "") not in allowed_zones))
            rev_leaks = tuple(
                sorted(
                    cid
                    for cid in all_out
                    if clause_status.get(cid, "ACTIVE") in {"REVOKED", "DEPRECATED", "SUPERSEDED"}
                )
            )
            return EvalCasePrediction(
                case_id=case.case_id,
                retrieved_clause_ids=tuple(retrieved),
                cited_clause_ids=tuple(cited),
                grounded_count=grounded_cnt,
                total_sentence_count=len(items),
                abstained_ood=abstained,
                acl_leak_ids=acl_leaks,
                revoked_leak_ids=rev_leaks,
            )

        return self.evaluator.evaluate_runner(cases, runner)

    def run_demo(self) -> dict[str, Any]:
        """Run end-to-end healthy workflow: query, publish, cache invalidation, rollback, eval."""
        op_east = self.seed_data["principals"][0]
        q_res = self.ask_checklist(
            operator_dict=op_east,
            turns=[
                {"turn_id": "t1", "raw_text": "RB-04 井东区回灌压裂泵压上限是多少？"},
                {"turn_id": "t2", "raw_text": "若排量 108 m3/h，允许压力 34.0 MPa 吗？"},
            ],
            query_utc="2026-06-15T08:00:00Z",
        )
        cur_ed = self.vault.get_active_edition()
        pub = self.publish_edition(
            expected_version=cur_ed.version_num,
            edition_id=f"ED-DEMO-V{cur_ed.version_num + 1}",
            clauses=cur_ed.clauses,
            effective_start_utc=cur_ed.effective_start_utc,
            effective_end_utc=cur_ed.effective_end_utc,
            author="demo_admin",
            note="Demo publish invalidation broadcast",
        )
        rb = self.rollback_edition(
            expected_version=pub.edition.version_num,
            target_version=cur_ed.version_num,
            author="demo_admin",
            note="Demo rollback verification",
        )
        eval_file = self.project_root / "sample_data" / "eval_queries_mixed.json"
        eval_payload = json.loads(eval_file.read_text(encoding="utf-8"))
        eval_summary = self.evaluate_suite(eval_payload["cases"])
        chain_check = self.ledger.verify_chain()

        return {
            "mode": "demo",
            "checklist_decision": q_res["grounding"]["decision"],
            "cited_clauses": q_res["grounding"]["cited_clause_ids"],
            "publish_invalidation": pub.invalidation_event.to_dict(),
            "rollback_version": rb.edition.version_num,
            "eval_summary": eval_summary.to_dict(),
            "ledger_verification": chain_check.to_dict(),
        }

    def run_degraded(self) -> dict[str, Any]:
        """Run dirty/degraded scenarios from sample_data to demonstrate resilience."""
        dirty_dialogs = json.loads(
            (self.project_root / "sample_data" / "well_dialogs_dirty.json").read_text(encoding="utf-8")
        )
        dirty_sops = json.loads(
            (self.project_root / "sample_data" / "well_sops_dirty.json").read_text(encoding="utf-8")
        )
        scenario_outputs = []
        for sc in dirty_dialogs["scenarios"]:
            res = self.ask_checklist(
                operator_dict=sc["operator"],
                turns=sc["turns"],
                query_utc=sc["query_utc"],
            )
            scenario_outputs.append(
                {
                    "scenario_id": sc["scenario_id"],
                    "decision": res["grounding"]["decision"],
                    "cited_clauses": res["grounding"]["cited_clause_ids"],
                    "warnings": res["grounding"]["parameter_warnings"],
                    "ood_reason": res["grounding"]["ood_assessment"]["reason_code"],
                    "revoked_blocked": [b["clause_id"] for b in res["revision_dag"]["blocked_clauses"]],
                }
            )

        cycle_nodes = [RevisionNode.from_dict(n) for n in dirty_sops["cyclic_revision_graph"]]
        cycle_res = self.rev_resolver.resolve_lineage(cycle_nodes, strict_acyclic=False)
        overlap_records = [ClauseAclRecord.from_dict(c) for c in dirty_sops["overlapping_acl_windows"]]
        overlap_res = self.acl_pruner.prune_clauses(
            principal=OperatorPrincipal("op_south_field_02", ("ZONE-SOUTH-FAULT",), 2, ("REINJECTION",)),
            records=overlap_records,
            query_utc="2026-06-12T00:00:00Z",
        )
        return {
            "mode": "degraded",
            "scenarios": scenario_outputs,
            "cycle_paths": [list(p) for p in cycle_res.cycle_paths],
            "overlap_conflicts": [c.to_dict() for c in overlap_res.overlap_conflicts],
        }
