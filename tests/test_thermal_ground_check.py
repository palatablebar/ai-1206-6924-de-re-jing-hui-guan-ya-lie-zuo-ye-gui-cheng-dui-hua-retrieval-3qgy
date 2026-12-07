"""Unit tests for thermal_ground_check subpackage."""

import math
import unittest
from decimal import Decimal, getcontext

from geothermal_well_rag.thermal_ground_check import (
    ChecklistSentence,
    GroundingConfig,
    GroundingVerdict,
    SourceClauseEvidence,
    ThermalGroundCheckService,
    helmholtz_free_energy,
    stable_logsumexp,
    temperature_scaled_softmax,
)


class TestThermalGroundCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.grounder = ThermalGroundCheckService(GroundingConfig())
        self.ev_east = SourceClauseEvidence(
            clause_id="CL-EAST-REINJ-02",
            sop_id="SOP-EAST",
            well_zone="ZONE-EAST-REINJ",
            title="东区砂岩回灌井稳态压裂泵压与排量规范",
            body="东区砂岩回灌井 RB-04 井口泵压严禁超过 35.5 MPa，稳态排量上限 115.0 m3/h，井底监测温度阈值 135.0 degC。",
            pressure_limit_mpa=35.5,
            temp_limit_degc=135.0,
            flow_limit_m3h=115.0,
            calibrated_logit=5.2,
        )

    def test_helmholtz_ood_rejection_and_extreme_logits(self) -> None:
        # 1. Extreme ±500 logits stability vs Decimal reference
        logits = [500.0, 498.0, -500.0]
        lse = stable_logsumexp(logits)
        self.assertFalse(math.isnan(lse) or math.isinf(lse))

        getcontext().prec = 50
        d_m = Decimal("500")
        d_ref = d_m + sum((Decimal(str(x)) - d_m).exp() for x in logits).ln()
        self.assertLess(abs(lse - float(d_ref)), 1e-6)

        probs = temperature_scaled_softmax(logits, temperature=1.15)
        self.assertAlmostEqual(sum(probs), 1.0, places=6)

        # 2. Out-of-domain query rejected by Helmholtz free energy / low lexical support
        weak_ev = [
            SourceClauseEvidence(
                clause_id="CL-EAST-REINJ-02",
                sop_id="SOP-EAST",
                well_zone="ZONE-EAST-REINJ",
                title="东区砂岩回灌井规范",
                body="泵压 35.5 MPa",
                pressure_limit_mpa=35.5,
                temp_limit_degc=135.0,
                flow_limit_m3h=115.0,
                calibrated_logit=-0.4,
            ),
            SourceClauseEvidence(
                clause_id="CL-NORTH-HDR-02",
                sop_id="SOP-NORTH",
                well_zone="ZONE-NORTH-HDR",
                title="北区干热岩压裂",
                body="泵压 62.5 MPa",
                pressure_limit_mpa=62.5,
                temp_limit_degc=215.0,
                flow_limit_m3h=240.0,
                calibrated_logit=-0.5,
            ),
        ]
        res = self.grounder.build_and_verify_checklist(
            query_text="周末露营烧烤菜单和便携咖啡机参数",
            evidence_list=weak_ev,
        )
        self.assertEqual(res.decision, "ABSTAIN_OOD")
        self.assertTrue(res.ood_assessment.is_ood)
        self.assertEqual(res.checklist_items, ())

    def test_in_domain_checklist_grounded_with_exceed_warning(self) -> None:
        res = self.grounder.build_and_verify_checklist(
            query_text="东区砂岩回灌井 RB-04 泵压 38.5 MPa",
            evidence_list=[self.ev_east],
            requested_pressure_mpa=38.5,
            requested_temp_degc=128.0,
            requested_flow_m3h=108.0,
        )
        self.assertEqual(res.decision, "CHECKLIST_ISSUED")
        self.assertEqual(len(res.checklist_items), 1)
        self.assertEqual(res.revoked_citation_count, 0)
        self.assertTrue(any("PRESSURE_EXCEEDS_LIMIT" in w for w in res.parameter_warnings))

    def test_numeric_mismatch_rejected_sentence_level(self) -> None:
        bad_sentence = ChecklistSentence(
            sentence_id="CHK-X",
            text="东区砂岩回灌井泵压 42.0 MPa",
            cited_clause_id="CL-EAST-REINJ-02",
            well_zone="ZONE-EAST-REINJ",
            pressure_limit_mpa=42.0,
            temp_limit_degc=135.0,
            flow_limit_m3h=115.0,
            verdict=GroundingVerdict.GROUNDED,
            overlap_ratio=1.0,
        )
        checked = self.grounder.verify_sentence(bad_sentence, {"CL-EAST-REINJ-02": self.ev_east})
        self.assertEqual(checked.verdict, GroundingVerdict.NUMERIC_MISMATCH)

    def test_revoked_clause_citation_blocked(self) -> None:
        rev_sentence = ChecklistSentence(
            sentence_id="CHK-R",
            text="东区砂岩回灌井旧版 42.0 MPa",
            cited_clause_id="CL-EAST-REINJ-01",
            well_zone="ZONE-EAST-REINJ",
            pressure_limit_mpa=42.0,
            temp_limit_degc=140.0,
            flow_limit_m3h=140.0,
            verdict=GroundingVerdict.GROUNDED,
            overlap_ratio=1.0,
        )
        checked = self.grounder.verify_sentence(
            rev_sentence,
            {"CL-EAST-REINJ-02": self.ev_east},
            blocked_clause_ids={"CL-EAST-REINJ-01"},
        )
        self.assertEqual(checked.verdict, GroundingVerdict.REVOKED_CITE_BLOCKED)

    def test_unsupported_claim_detected_when_no_lexical_overlap(self) -> None:
        unrelated = ChecklistSentence(
            sentence_id="CHK-U",
            text="城市地铁混凝土盾构管片",
            cited_clause_id="CL-EAST-REINJ-02",
            well_zone="ZONE-EAST-REINJ",
            pressure_limit_mpa=35.5,
            temp_limit_degc=135.0,
            flow_limit_m3h=115.0,
            verdict=GroundingVerdict.GROUNDED,
            overlap_ratio=1.0,
        )
        checked = self.grounder.verify_sentence(unrelated, {"CL-EAST-REINJ-02": self.ev_east})
        self.assertEqual(checked.verdict, GroundingVerdict.UNSUPPORTED_CLAIM)

    def test_helmholtz_free_energy_monotone_with_logit_confidence(self) -> None:
        e_confident = helmholtz_free_energy([5.0, 0.2], temperature=1.15)
        e_uncertain = helmholtz_free_energy([-0.5, -0.6], temperature=1.15)
        self.assertLess(e_confident, e_uncertain)


if __name__ == "__main__":
    unittest.main()
