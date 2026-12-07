"""Data contracts for scale-invariant hybrid BM25 + geothermal regime RRF fusion."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class FusionConfig:
    """Hyperparameters controlling BM25, RRF rank fusion, and IPS position debiasing."""

    rrf_k: float = 60.0
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    bm25_weight: float = 0.55
    vector_weight: float = 0.45
    ips_decay: float = 0.85
    bm25_scale_multiplier: float = 1.0
    vector_scale_multiplier: float = 1.0
    top_k: int = 5

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FusionConfig":
        return cls(
            rrf_k=float(data.get("rrf_k", 60.0)),
            bm25_k1=float(data.get("bm25_k1", 1.5)),
            bm25_b=float(data.get("bm25_b", 0.75)),
            bm25_weight=float(data.get("bm25_weight", 0.55)),
            vector_weight=float(data.get("vector_weight", 0.45)),
            ips_decay=float(data.get("ips_decay", 0.85)),
            bm25_scale_multiplier=float(data.get("bm25_scale_multiplier", 1.0)),
            vector_scale_multiplier=float(data.get("vector_scale_multiplier", 1.0)),
            top_k=int(data.get("top_k", 5)),
        )


@dataclass(frozen=True)
class ClauseCorpusItem:
    """Authorized, active SOP clause prepared for hybrid lexical + regime vector retrieval."""

    clause_id: str
    sop_id: str
    well_zone: str
    allowed_ops: tuple[str, ...]
    title: str
    body: str
    pressure_limit_mpa: float
    temp_limit_degc: float
    flow_limit_m3h: float
    exposure_rank: int = 1

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClauseCorpusItem":
        return cls(
            clause_id=str(data["clause_id"]),
            sop_id=str(data.get("sop_id", "")),
            well_zone=str(data.get("well_zone", "")),
            allowed_ops=tuple(str(op) for op in data.get("allowed_ops", ())),
            title=str(data.get("title", "")),
            body=str(data.get("body", "")),
            pressure_limit_mpa=float(data.get("pressure_limit_mpa", 0.0)),
            temp_limit_degc=float(data.get("temp_limit_degc", 0.0)),
            flow_limit_m3h=float(data.get("flow_limit_m3h", 0.0)),
            exposure_rank=int(data.get("exposure_rank", 1)),
        )


@dataclass(frozen=True)
class FusedClauseHit:
    """Single ranked SOP clause produced by scale-invariant RRF fusion."""

    clause_id: str
    sop_id: str
    well_zone: str
    bm25_raw: float
    cosine_raw: float
    rank_bm25: int
    rank_vec: int
    rrf_score: float
    ips_weight: float
    ips_adjusted_score: float
    calibrated_logit: float
    matched_terms: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "sop_id": self.sop_id,
            "well_zone": self.well_zone,
            "bm25_raw": round(self.bm25_raw, 6),
            "cosine_raw": round(self.cosine_raw, 6),
            "rank_bm25": self.rank_bm25,
            "rank_vec": self.rank_vec,
            "rrf_score": round(self.rrf_score, 8),
            "ips_weight": round(self.ips_weight, 6),
            "ips_adjusted_score": round(self.ips_adjusted_score, 8),
            "calibrated_logit": round(self.calibrated_logit, 6),
            "matched_terms": list(self.matched_terms),
        }


@dataclass(frozen=True)
class FusionReport:
    """Full hybrid retrieval output including diagnostic flags and ranked hits."""

    hits: tuple[FusedClauseHit, ...]
    candidate_pool_size: int
    empty_pool: bool
    status_code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "hits": [h.to_dict() for h in self.hits],
            "candidate_pool_size": self.candidate_pool_size,
            "empty_pool": self.empty_pool,
            "status_code": self.status_code,
        }
