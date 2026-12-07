"""Shifted LogSumExp, Helmholtz free energy OOD gate, and sentence citation verifier."""

from __future__ import annotations

import math
import re
from typing import Sequence

from geothermal_well_rag.thermal_ground_check.contracts import (
    ChecklistSentence,
    GroundedChecklistResult,
    GroundingConfig,
    GroundingVerdict,
    OodAssessment,
    SourceClauseEvidence,
)


_GROUND_TOK_RE = re.compile(r"[a-z0-9.]+|[\u4e00-\u9fff]")


def stable_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x))) shifted by max(x) to avoid overflow/underflow."""
    if not logits:
        return -math.inf
    m = max(logits)
    if math.isinf(m):
        return m
    acc = sum(math.exp(x - m) for x in logits)
    return m + math.log(acc)


def temperature_scaled_softmax(logits: Sequence[float], temperature: float = 1.0) -> tuple[float, ...]:
    """Compute numerically stable temperature-scaled softmax probabilities."""
    if not logits:
        return ()
    temp = max(temperature, 1e-6)
    scaled = [x / temp for x in logits]
    m = max(scaled)
    exps = [math.exp(v - m) for v in scaled]
    total = sum(exps)
    if total <= 0.0 or math.isnan(total):
        uniform = 1.0 / len(logits)
        return tuple(uniform for _ in logits)
    return tuple(e / total for e in exps)


def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
    """Compute Helmholtz free energy E(z) = -T * logsumexp(z / T)."""
    if not logits:
        return math.inf
    temp = max(temperature, 1e-6)
    scaled = [x / temp for x in logits]
    return -temp * stable_logsumexp(scaled)


def _char_ngrams(text: str) -> set[str]:
    parts = _GROUND_TOK_RE.findall(text.lower())
    grams: set[str] = set()
    cjk_seq: list[str] = []
    for p in parts:
        if len(p) == 1 and "\u4e00" <= p <= "\u9fff":
            cjk_seq.append(p)
        else:
            if cjk_seq:
                grams.update(cjk_seq)
                grams.update(cjk_seq[i] + cjk_seq[i + 1] for i in range(len(cjk_seq) - 1))
                cjk_seq.clear()
            grams.add(p)
    if cjk_seq:
        grams.update(cjk_seq)
        grams.update(cjk_seq[i] + cjk_seq[i + 1] for i in range(len(cjk_seq) - 1))
    return grams


class ThermalGroundCheckService:
    """Validates OOD boundaries with Helmholtz energy and verifies every cited parameter."""

    def __init__(self, config: GroundingConfig | None = None) -> None:
        self.config = config or GroundingConfig()

    def assess_ood(
        self,
        logits: Sequence[float],
        evidence_list: Sequence[SourceClauseEvidence] = (),
        query_text: str = "",
    ) -> OodAssessment:
        """Evaluate whether candidate logits and lexical support fall inside the geothermal SOP domain."""
        if not logits or not evidence_list:
            return OodAssessment(
                helmholtz_energy=999.0,
                max_probability=0.0,
                probabilities=(),
                is_ood=True,
                reason_code="EMPTY_EVIDENCE_OOD",
            )

        probs = temperature_scaled_softmax(logits, self.config.temperature)
        max_p = max(probs)
        energy = helmholtz_free_energy(logits, self.config.temperature)

        # Check lexical grounding between query and top candidates when query_text is provided
        max_overlap = 1.0
        if query_text.strip():
            q_grams = _char_ngrams(query_text)
            if q_grams:
                overlaps = []
                for ev in evidence_list:
                    ev_grams = _char_ngrams(f"{ev.title} {ev.body} {ev.well_zone}")
                    if ev_grams:
                        overlaps.append(len(q_grams & ev_grams) / max(len(q_grams), 1))
                    else:
                        overlaps.append(0.0)
                max_overlap = max(overlaps) if overlaps else 0.0

        # If logits are flat/uniform with high entropy and no lexical support, treat as OOD
        is_flat = (len(probs) >= 2 and (max_p - min(probs)) < 0.05 and energy > -2.5)
        if energy > self.config.ood_energy_threshold:
            return OodAssessment(
                helmholtz_energy=energy,
                max_probability=max_p,
                probabilities=probs,
                is_ood=True,
                reason_code="HIGH_HELMHOLTZ_FREE_ENERGY",
            )
        if max_p < self.config.min_confidence or is_flat or max_overlap < self.config.min_token_overlap:
            return OodAssessment(
                helmholtz_energy=energy,
                max_probability=max_p,
                probabilities=probs,
                is_ood=True,
                reason_code="LOW_CALIBRATED_SUPPORT_OOD",
            )
        return OodAssessment(
            helmholtz_energy=energy,
            max_probability=max_p,
            probabilities=probs,
            is_ood=False,
            reason_code="IN_DOMAIN",
        )

    def verify_sentence(
        self,
        sentence: ChecklistSentence,
        source_by_id: dict[str, SourceClauseEvidence],
        blocked_clause_ids: set[str] | frozenset[str] = frozenset(),
    ) -> ChecklistSentence:
        """Verify a single checklist sentence against its cited non-revoked source clause."""
        cid = sentence.cited_clause_id
        if cid in blocked_clause_ids:
            return ChecklistSentence(
                sentence_id=sentence.sentence_id,
                text=sentence.text,
                cited_clause_id=cid,
                well_zone=sentence.well_zone,
                pressure_limit_mpa=sentence.pressure_limit_mpa,
                temp_limit_degc=sentence.temp_limit_degc,
                flow_limit_m3h=sentence.flow_limit_m3h,
                verdict=GroundingVerdict.REVOKED_CITE_BLOCKED,
                overlap_ratio=0.0,
            )

        ev = source_by_id.get(cid)
        if ev is None or ev.status in {"REVOKED", "DEPRECATED", "SUPERSEDED"}:
            verdict = (
                GroundingVerdict.REVOKED_CITE_BLOCKED
                if (ev is not None and ev.status in {"REVOKED", "DEPRECATED", "SUPERSEDED"})
                else GroundingVerdict.UNSUPPORTED_CLAIM
            )
            return ChecklistSentence(
                sentence_id=sentence.sentence_id,
                text=sentence.text,
                cited_clause_id=cid,
                well_zone=sentence.well_zone,
                pressure_limit_mpa=sentence.pressure_limit_mpa,
                temp_limit_degc=sentence.temp_limit_degc,
                flow_limit_m3h=sentence.flow_limit_m3h,
                verdict=verdict,
                overlap_ratio=0.0,
            )

        p_err = abs(sentence.pressure_limit_mpa - ev.pressure_limit_mpa)
        t_err = abs(sentence.temp_limit_degc - ev.temp_limit_degc)
        q_err = abs(sentence.flow_limit_m3h - ev.flow_limit_m3h)
        if (
            p_err > self.config.pressure_tol_mpa
            or t_err > self.config.temp_tol_degc
            or q_err > self.config.flow_tol_m3h
        ):
            return ChecklistSentence(
                sentence_id=sentence.sentence_id,
                text=sentence.text,
                cited_clause_id=cid,
                well_zone=sentence.well_zone,
                pressure_limit_mpa=sentence.pressure_limit_mpa,
                temp_limit_degc=sentence.temp_limit_degc,
                flow_limit_m3h=sentence.flow_limit_m3h,
                verdict=GroundingVerdict.NUMERIC_MISMATCH,
                overlap_ratio=0.0,
            )

        s_grams = _char_ngrams(sentence.text)
        e_grams = _char_ngrams(f"{ev.title} {ev.body} {ev.well_zone}")
        overlap = len(s_grams & e_grams) / max(len(s_grams), 1)
        if overlap < self.config.min_token_overlap:
            return ChecklistSentence(
                sentence_id=sentence.sentence_id,
                text=sentence.text,
                cited_clause_id=cid,
                well_zone=sentence.well_zone,
                pressure_limit_mpa=sentence.pressure_limit_mpa,
                temp_limit_degc=sentence.temp_limit_degc,
                flow_limit_m3h=sentence.flow_limit_m3h,
                verdict=GroundingVerdict.UNSUPPORTED_CLAIM,
                overlap_ratio=overlap,
            )

        return ChecklistSentence(
            sentence_id=sentence.sentence_id,
            text=sentence.text,
            cited_clause_id=cid,
            well_zone=ev.well_zone,
            pressure_limit_mpa=ev.pressure_limit_mpa,
            temp_limit_degc=ev.temp_limit_degc,
            flow_limit_m3h=ev.flow_limit_m3h,
            verdict=GroundingVerdict.GROUNDED,
            overlap_ratio=overlap,
        )

    def build_and_verify_checklist(
        self,
        query_text: str,
        evidence_list: Sequence[SourceClauseEvidence],
        blocked_clause_ids: set[str] | frozenset[str] = frozenset(),
        requested_pressure_mpa: float | None = None,
        requested_temp_degc: float | None = None,
        requested_flow_m3h: float | None = None,
        max_items: int = 3,
        historical_inquiry: bool = False,
        working_condition: dict | None = None,
    ) -> GroundedChecklistResult:
        """Check Helmholtz OOD gate and produce sentence-verified fracturing checklist."""
        logits = [ev.calibrated_logit for ev in evidence_list]
        ood = self.assess_ood(logits, evidence_list, query_text=query_text)
        condition_payload = dict(working_condition or {})
        if ood.is_ood:
            return GroundedChecklistResult(
                decision="ABSTAIN_OOD",
                ood_assessment=ood,
                checklist_items=(),
                rejected_items=(),
                cited_clause_ids=(),
                revoked_citation_count=0,
                parameter_warnings=("QUERY_ABSTAINED_OOD_OR_NO_AUTHORIZED_SOP",),
                working_condition=condition_payload,
            )

        source_by_id = {ev.clause_id: ev for ev in evidence_list}
        verified: list[ChecklistSentence] = []
        rejected: list[ChecklistSentence] = []
        warnings: list[str] = []

        requested_values = (requested_pressure_mpa, requested_temp_degc, requested_flow_m3h)
        if historical_inquiry and any(v is not None for v in requested_values):
            # Quoted abolished values are citations of history, not operating requests:
            # they must not raise exceed-limit alarms against the active clause limits.
            warnings.append(
                "HISTORICAL_REVOKED_LIMIT_INQUIRY: quoted abolished values are historical "
                "citations; exceed-limit alarms suppressed for this inquiry"
            )

        for idx, ev in enumerate(evidence_list[:max_items], start=1):
            draft = ChecklistSentence(
                sentence_id=f"CHK-{idx:02d}",
                text=(
                    f"[{ev.well_zone}] {ev.title}：井口泵压上限 {ev.pressure_limit_mpa:.1f} MPa，"
                    f"排量上限 {ev.flow_limit_m3h:.1f} m3/h，储层温度上限 {ev.temp_limit_degc:.1f} degC"
                ),
                cited_clause_id=ev.clause_id,
                well_zone=ev.well_zone,
                pressure_limit_mpa=ev.pressure_limit_mpa,
                temp_limit_degc=ev.temp_limit_degc,
                flow_limit_m3h=ev.flow_limit_m3h,
                verdict=GroundingVerdict.GROUNDED,
                overlap_ratio=1.0,
            )
            checked = self.verify_sentence(draft, source_by_id, blocked_clause_ids=blocked_clause_ids)
            if checked.verdict == GroundingVerdict.GROUNDED:
                verified.append(checked)
                if not historical_inquiry:
                    if requested_pressure_mpa is not None and requested_pressure_mpa > ev.pressure_limit_mpa:
                        warnings.append(
                            f"PRESSURE_EXCEEDS_LIMIT({ev.clause_id}): requested {requested_pressure_mpa:.2f} MPa > {ev.pressure_limit_mpa:.2f} MPa"
                        )
                    if requested_temp_degc is not None and requested_temp_degc > ev.temp_limit_degc:
                        warnings.append(
                            f"TEMP_EXCEEDS_LIMIT({ev.clause_id}): requested {requested_temp_degc:.2f} degC > {ev.temp_limit_degc:.2f} degC"
                        )
                    if requested_flow_m3h is not None and requested_flow_m3h > ev.flow_limit_m3h:
                        warnings.append(
                            f"FLOW_EXCEEDS_LIMIT({ev.clause_id}): requested {requested_flow_m3h:.2f} m3/h > {ev.flow_limit_m3h:.2f} m3/h"
                        )
            else:
                rejected.append(checked)

        revoked_hits = sum(1 for r in rejected if r.verdict == GroundingVerdict.REVOKED_CITE_BLOCKED)
        decision = "CHECKLIST_ISSUED" if verified else "ABSTAIN_UNGROUNDED"
        cited = tuple(item.cited_clause_id for item in verified)
        return GroundedChecklistResult(
            decision=decision,
            ood_assessment=ood,
            checklist_items=tuple(verified),
            rejected_items=tuple(rejected),
            cited_clause_ids=cited,
            revoked_citation_count=revoked_hits,
            parameter_warnings=tuple(warnings),
            working_condition=condition_payload,
        )
