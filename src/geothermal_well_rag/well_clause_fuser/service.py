"""Scale-invariant BM25 + geothermal regime vector RRF fusion with IPS debiasing."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Mapping, Sequence

from geothermal_well_rag.well_clause_fuser.contracts import (
    ClauseCorpusItem,
    FusedClauseHit,
    FusionConfig,
    FusionReport,
)


_TERM_RE = re.compile(r"[a-z0-9]+(?:[-/.][a-z0-9]+)*|[\u4e00-\u9fff]")

GEOTHERMAL_BIGRAMS = (
    "回灌", "压裂", "干热", "花岗", "砂岩", "断裂", "注水", "泵压",
    "排量", "井底", "微地", "酸化", "热刺", "先导", "停泵", "预冷",
    "东区", "北区", "南区", "套管", "温差", "限压",
)


def tokenize_geothermal(text: str) -> list[str]:
    """Tokenize Chinese bigrams, unigrams, well IDs, and technical ASCII words."""
    lowered = text.lower()
    raw_parts = _TERM_RE.findall(lowered)
    tokens: list[str] = []
    cjk_buffer: list[str] = []

    def flush_cjk() -> None:
        if not cjk_buffer:
            return
        for ch in cjk_buffer:
            tokens.append(ch)
        for i in range(len(cjk_buffer) - 1):
            tokens.append(cjk_buffer[i] + cjk_buffer[i + 1])
        cjk_buffer.clear()

    for part in raw_parts:
        if len(part) == 1 and "\u4e00" <= part <= "\u9fff":
            cjk_buffer.append(part)
        else:
            flush_cjk()
            tokens.append(part)
    flush_cjk()
    return tokens


def build_regime_vector(
    text: str,
    pressure_mpa: float | None = None,
    temp_degc: float | None = None,
    flow_m3h: float | None = None,
    zones: Sequence[str] = (),
    ops: Sequence[str] = (),
    dim: int = 36,
) -> list[float]:
    """Encode geothermal operating regime (P, T, Q, zone, op) + hashed text n-grams."""
    vec = [0.0] * dim
    # Slots 0..2: normalized physical operating coordinates
    if pressure_mpa is not None and pressure_mpa > 0:
        vec[0] = min(pressure_mpa / 80.0, 1.5)
    if temp_degc is not None and temp_degc > 0:
        vec[1] = min(temp_degc / 260.0, 1.5)
    if flow_m3h is not None and flow_m3h > 0:
        vec[2] = min(flow_m3h / 300.0, 1.5)

    # Slots 3..6: zone indicators
    zone_slots = {
        "ZONE-EAST-REINJ": 3,
        "ZONE-NORTH-HDR": 4,
        "ZONE-SOUTH-FAULT": 5,
        "ZONE-PILOT-TEST": 6,
    }
    for z in zones:
        if z in zone_slots:
            vec[zone_slots[z]] = 1.2

    # Slots 7..11: operation indicators
    op_slots = {
        "REINJECTION": 7,
        "HYDRAULIC_FRAC": 8,
        "THERMAL_STIMULATION": 9,
        "STEP_RATE_TEST": 10,
        "ACID_PREFLUSH": 11,
    }
    for op in ops:
        if op in op_slots:
            vec[op_slots[op]] = 1.1

    # Slots 12..35: deterministic trigram/bigram feature projection
    toks = tokenize_geothermal(text)
    for tok in toks:
        bucket = 12 + (int(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).hexdigest(), 16) % (dim - 12))
        weight = 1.4 if len(tok) >= 2 else 0.5
        vec[bucket] += weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Safe cosine similarity returning 0.0 on zero-norm vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


class WellClauseFuserService:
    """Ranks pre-filtered active SOP clauses via BM25 + regime vector RRF + IPS debiasing."""

    def __init__(self, config: FusionConfig | None = None) -> None:
        self.config = config or FusionConfig()

    def _compute_bm25_scores(
        self,
        weighted_query_tokens: Mapping[str, float],
        corpus: Sequence[ClauseCorpusItem],
    ) -> dict[str, tuple[float, tuple[str, ...]]]:
        n_docs = len(corpus)
        if n_docs == 0:
            return {}

        doc_tokens: dict[str, list[str]] = {}
        df: dict[str, int] = {}
        total_len = 0
        for item in corpus:
            full_text = f"{item.title} {item.body} {item.well_zone} {' '.join(item.allowed_ops)}"
            toks = tokenize_geothermal(full_text)
            doc_tokens[item.clause_id] = toks
            total_len += len(toks)
            for term in set(toks):
                df[term] = df.get(term, 0) + 1

        avg_dl = max(total_len / n_docs, 1.0)
        q_terms = sorted(weighted_query_tokens)
        scores: dict[str, tuple[float, tuple[str, ...]]] = {}

        k1 = self.config.bm25_k1
        b = self.config.bm25_b
        for item in corpus:
            toks = doc_tokens[item.clause_id]
            dl = len(toks)
            tf_map: dict[str, int] = {}
            for t in toks:
                tf_map[t] = tf_map.get(t, 0) + 1

            raw_score = 0.0
            matched: list[str] = []
            for qt in q_terms:
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                weight = weighted_query_tokens[qt]
                if weight >= 0.5:
                    matched.append(qt)
                doc_freq = df.get(qt, 0)
                idf = math.log((n_docs - doc_freq + 0.5) / (doc_freq + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
                raw_score += weight * idf * ((tf * (k1 + 1.0)) / max(denom, 1e-12))
            scores[item.clause_id] = (raw_score * self.config.bm25_scale_multiplier, tuple(matched))
        return scores

    @staticmethod
    def _build_weighted_query_tokens(
        query_text: str,
        query_term_weights: Mapping[str, float] | None,
    ) -> dict[str, float]:
        """Merge current-turn tokens (weight 1.0) with decayed inherited history terms."""
        weighted: dict[str, float] = {}
        for tok in tokenize_geothermal(query_text):
            weighted[tok] = 1.0
        for term, raw_w in (query_term_weights or {}).items():
            weight = min(max(float(raw_w), 0.0), 1.0)
            if weight <= 0.0:
                continue
            for tok in tokenize_geothermal(term):
                weighted[tok] = max(weighted.get(tok, 0.0), weight)
        return weighted

    def fuse_candidates(
        self,
        query_text: str,
        corpus: Sequence[ClauseCorpusItem],
        query_pressure_mpa: float | None = None,
        query_temp_degc: float | None = None,
        query_flow_m3h: float | None = None,
        query_zones: Sequence[str] = (),
        query_ops: Sequence[str] = (),
        top_k: int | None = None,
        query_term_weights: Mapping[str, float] | None = None,
    ) -> FusionReport:
        """Fuse BM25 and regime cosine rankings using scale-invariant RRF and IPS weights."""
        if not corpus:
            return FusionReport(hits=(), candidate_pool_size=0, empty_pool=True, status_code="EMPTY_AUTHORIZED_POOL")

        weighted_query_tokens = self._build_weighted_query_tokens(query_text, query_term_weights)
        bm25_map = self._compute_bm25_scores(weighted_query_tokens, corpus)

        q_vec = build_regime_vector(
            query_text,
            pressure_mpa=query_pressure_mpa,
            temp_degc=query_temp_degc,
            flow_m3h=query_flow_m3h,
            zones=query_zones,
            ops=query_ops,
        )
        cos_map: dict[str, float] = {}
        for item in corpus:
            d_vec = build_regime_vector(
                f"{item.title} {item.body}",
                pressure_mpa=item.pressure_limit_mpa,
                temp_degc=item.temp_limit_degc,
                flow_m3h=item.flow_limit_m3h,
                zones=(item.well_zone,),
                ops=item.allowed_ops,
            )
            cos_map[item.clause_id] = cosine_similarity(q_vec, d_vec) * self.config.vector_scale_multiplier

        # Strict rank ordering (tie-break by clause_id for deterministic scale invariance)
        bm25_ranked = sorted(
            corpus,
            key=lambda it: (-bm25_map[it.clause_id][0], it.clause_id),
        )
        vec_ranked = sorted(
            corpus,
            key=lambda it: (-cos_map[it.clause_id], it.clause_id),
        )
        rank_bm25 = {it.clause_id: idx + 1 for idx, it in enumerate(bm25_ranked)}
        rank_vec = {it.clause_id: idx + 1 for idx, it in enumerate(vec_ranked)}

        rrf_k = self.config.rrf_k
        w_bm25 = self.config.bm25_weight
        w_vec = self.config.vector_weight

        hits: list[FusedClauseHit] = []
        for item in corpus:
            cid = item.clause_id
            rb = rank_bm25[cid]
            rv = rank_vec[cid]
            rrf = (w_bm25 / (rrf_k + rb)) + (w_vec / (rrf_k + rv))

            # IPS propensity: lower-exposed valid clauses receive bounded inverse propensity boost
            pos = max(1, item.exposure_rank)
            propensity = self.config.ips_decay ** (pos - 1)
            ips_weight = min(1.0 / max(propensity, 0.25), 2.5)
            ips_adj = rrf * (0.85 + 0.15 * ips_weight)

            # Calibrated logit combining rank-derived RRF signal and lexical/regime match strength
            bm25_raw, matched = bm25_map[cid]
            cos_raw = cos_map[cid]
            has_evidence = (len(matched) > 0) or (cos_raw > 0.25)
            logit = (rrf * 120.0) + (2.2 if has_evidence else -2.5) + (0.6 * min(len(matched), 4))

            hits.append(
                FusedClauseHit(
                    clause_id=cid,
                    sop_id=item.sop_id,
                    well_zone=item.well_zone,
                    bm25_raw=bm25_raw,
                    cosine_raw=cos_raw,
                    rank_bm25=rb,
                    rank_vec=rv,
                    rrf_score=rrf,
                    ips_weight=ips_weight,
                    ips_adjusted_score=ips_adj,
                    calibrated_logit=logit,
                    matched_terms=matched,
                )
            )

        hits.sort(key=lambda h: (-h.rrf_score, -h.ips_adjusted_score, h.clause_id))
        limit = self.config.top_k if top_k is None else max(1, top_k)
        return FusionReport(
            hits=tuple(hits[:limit]),
            candidate_pool_size=len(corpus),
            empty_pool=False,
            status_code="FUSION_OK",
        )
