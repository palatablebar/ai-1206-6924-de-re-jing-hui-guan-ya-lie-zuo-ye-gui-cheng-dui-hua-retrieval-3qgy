"""BM25 lexical and geothermal regime vector scale-invariant RRF clause fuser."""

from geothermal_well_rag.well_clause_fuser.contracts import (
    ClauseCorpusItem,
    FusedClauseHit,
    FusionConfig,
    FusionReport,
)
from geothermal_well_rag.well_clause_fuser.service import WellClauseFuserService

__all__ = [
    "ClauseCorpusItem",
    "FusedClauseHit",
    "FusionConfig",
    "FusionReport",
    "WellClauseFuserService",
]
