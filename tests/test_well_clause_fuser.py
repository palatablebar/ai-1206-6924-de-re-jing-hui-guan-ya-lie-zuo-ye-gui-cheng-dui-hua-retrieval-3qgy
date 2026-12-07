"""Unit tests for well_clause_fuser subpackage."""

import unittest

from geothermal_well_rag.well_clause_fuser import (
    ClauseCorpusItem,
    FusionConfig,
    WellClauseFuserService,
)


class TestWellClauseFuser(unittest.TestCase):
    def setUp(self) -> None:
        self.corpus = [
            ClauseCorpusItem(
                clause_id="CL-EAST-REINJ-02",
                sop_id="SOP-EAST",
                well_zone="ZONE-EAST-REINJ",
                allowed_ops=("REINJECTION", "HYDRAULIC_FRAC"),
                title="东区砂岩回灌井稳态压裂泵压与排量规范",
                body="东区砂岩回灌井 RB-04 井口泵压严禁超过 35.5 MPa，稳态排量 115.0 m3/h，温度 135.0 degC。",
                pressure_limit_mpa=35.5,
                temp_limit_degc=135.0,
                flow_limit_m3h=115.0,
                exposure_rank=1,
            ),
            ClauseCorpusItem(
                clause_id="CL-NORTH-HDR-02",
                sop_id="SOP-NORTH",
                well_zone="ZONE-NORTH-HDR",
                allowed_ops=("HYDRAULIC_FRAC",),
                title="北区干热岩花岗岩多簇压裂泵压上限",
                body="北区干热岩花岗岩井区 GR-07 井口泵压限值 62.5 MPa，排量 240.0 m3/h，耐温 215.0 degC。",
                pressure_limit_mpa=62.5,
                temp_limit_degc=215.0,
                flow_limit_m3h=240.0,
                exposure_rank=2,
            ),
            ClauseCorpusItem(
                clause_id="CL-SOUTH-FAULT-01",
                sop_id="SOP-SOUTH",
                well_zone="ZONE-SOUTH-FAULT",
                allowed_ops=("REINJECTION",),
                title="南区断裂带注水限压规范",
                body="南区断裂带注水最大泵压 26.5 MPa，排量 90.0 m3/h，温度 118.0 degC。",
                pressure_limit_mpa=26.5,
                temp_limit_degc=118.0,
                flow_limit_m3h=90.0,
                exposure_rank=4,
            ),
        ]

    def test_rrf_scale_invariance_against_monopoly(self) -> None:
        base_fuser = WellClauseFuserService(FusionConfig(bm25_scale_multiplier=1.0, vector_scale_multiplier=1.0))
        scaled_fuser = WellClauseFuserService(FusionConfig(bm25_scale_multiplier=1000.0, vector_scale_multiplier=0.01))

        rep_base = base_fuser.fuse_candidates(
            query_text="rb-04 东区回灌压裂 35.5 MPa",
            corpus=self.corpus,
            query_pressure_mpa=35.5,
            query_temp_degc=130.0,
            query_flow_m3h=108.0,
            query_zones=("ZONE-EAST-REINJ",),
            query_ops=("REINJECTION",),
        )
        rep_scaled = scaled_fuser.fuse_candidates(
            query_text="rb-04 东区回灌压裂 35.5 MPa",
            corpus=self.corpus,
            query_pressure_mpa=35.5,
            query_temp_degc=130.0,
            query_flow_m3h=108.0,
            query_zones=("ZONE-EAST-REINJ",),
            query_ops=("REINJECTION",),
        )
        self.assertEqual([h.clause_id for h in rep_base.hits], [h.clause_id for h in rep_scaled.hits])
        self.assertEqual(rep_base.hits[0].clause_id, "CL-EAST-REINJ-02")

    def test_empty_corpus_returns_safe_status(self) -> None:
        fuser = WellClauseFuserService()
        rep = fuser.fuse_candidates("东区回灌", [])
        self.assertTrue(rep.empty_pool)
        self.assertEqual(rep.hits, ())
        self.assertEqual(rep.status_code, "EMPTY_AUTHORIZED_POOL")

    def test_ips_weight_increases_for_lower_exposed_positions(self) -> None:
        fuser = WellClauseFuserService(FusionConfig(ips_decay=0.8))
        rep = fuser.fuse_candidates("回灌 压裂", self.corpus)
        by_id = {h.clause_id: h for h in rep.hits}
        self.assertGreater(by_id["CL-SOUTH-FAULT-01"].ips_weight, by_id["CL-EAST-REINJ-02"].ips_weight)

    def test_regime_vector_targets_north_hdr_on_high_pt(self) -> None:
        fuser = WellClauseFuserService()
        rep = fuser.fuse_candidates(
            query_text="干热岩花岗岩压裂",
            corpus=self.corpus,
            query_pressure_mpa=62.0,
            query_temp_degc=215.0,
            query_flow_m3h=240.0,
            query_zones=("ZONE-NORTH-HDR",),
            query_ops=("HYDRAULIC_FRAC",),
        )
        self.assertEqual(rep.hits[0].clause_id, "CL-NORTH-HDR-02")

    def test_top_k_limits_output_count(self) -> None:
        fuser = WellClauseFuserService(FusionConfig(top_k=2))
        rep = fuser.fuse_candidates("压裂", self.corpus)
        self.assertEqual(len(rep.hits), 2)

    def test_matched_terms_extracted_deterministically(self) -> None:
        fuser = WellClauseFuserService()
        rep = fuser.fuse_candidates("南区断裂带注水", self.corpus)
        top = rep.hits[0]
        self.assertEqual(top.clause_id, "CL-SOUTH-FAULT-01")
        self.assertIn("南区", top.matched_terms)


if __name__ == "__main__":
    unittest.main()
