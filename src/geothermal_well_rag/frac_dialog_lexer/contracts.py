"""Data contracts and geothermal physical unit tables for frac_dialog_lexer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


ZERO_WIDTH_CHARS = frozenset({"\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad"})

WELL_ZONE_ALIASES: dict[str, str] = {
    "东区": "ZONE-EAST-REINJ",
    "东区砂岩": "ZONE-EAST-REINJ",
    "zone-east-reinj": "ZONE-EAST-REINJ",
    "rb-04": "ZONE-EAST-REINJ",
    "北区": "ZONE-NORTH-HDR",
    "干热岩": "ZONE-NORTH-HDR",
    "花岗岩": "ZONE-NORTH-HDR",
    "zone-north-hdr": "ZONE-NORTH-HDR",
    "gr-07": "ZONE-NORTH-HDR",
    "南区": "ZONE-SOUTH-FAULT",
    "断裂带": "ZONE-SOUTH-FAULT",
    "zone-south-fault": "ZONE-SOUTH-FAULT",
    "先导": "ZONE-PILOT-TEST",
    "试验井区": "ZONE-PILOT-TEST",
    "zone-pilot-test": "ZONE-PILOT-TEST",
}

OPERATION_KEYWORDS: dict[str, str] = {
    "回灌": "REINJECTION",
    "注水": "REINJECTION",
    "reinject": "REINJECTION",
    "reinjection": "REINJECTION",
    "压裂": "HYDRAULIC_FRAC",
    "frac": "HYDRAULIC_FRAC",
    "fracturing": "HYDRAULIC_FRAC",
    "热刺激": "THERMAL_STIMULATION",
    "酸化": "ACID_PREFLUSH",
    "阶梯排量": "STEP_RATE_TEST",
}

PRESSURE_TO_MPA: dict[str, float] = {
    "mpa": 1.0,
    "kpa": 0.001,
    "bar": 0.1,
    "psi": 0.00689476,
}

FLOW_TO_M3H: dict[str, float] = {
    "m3/h": 1.0,
    "m^3/h": 1.0,
    "l/s": 3.6,
    "l/min": 0.06,
    "bpm": 9.5392,
}


@dataclass(frozen=True)
class DialogTurn:
    """Single engineer turn in a multi-turn fracturing conversation."""

    turn_id: str
    raw_text: str


@dataclass(frozen=True)
class CharByteSpan:
    """Exact original character and UTF-8 byte half-open slice bounds."""

    char_start: int
    char_end: int
    byte_start: int
    byte_end: int
    raw_slice: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LexerToken:
    """Normalized token linked back to exact raw character and UTF-8 byte offsets."""

    text: str
    kind: str
    span: CharByteSpan

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "kind": self.kind,
            "span": self.span.to_dict(),
        }


@dataclass(frozen=True)
class NormalizedQuantity:
    """Physical quantity extracted and converted to standard SI field units."""

    dimension: str
    raw_value: float
    raw_unit: str
    standard_value: float
    standard_unit: str
    span: CharByteSpan

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "raw_value": self.raw_value,
            "raw_unit": self.raw_unit,
            "standard_value": round(self.standard_value, 6),
            "standard_unit": self.standard_unit,
            "span": self.span.to_dict(),
        }


@dataclass(frozen=True)
class CorefHint:
    """Context entity inherited from an earlier conversation turn."""

    field_name: str
    value: str
    source_turn_id: str
    decay_weight: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LexerResult:
    """Structured output of multi-turn geothermal dialog lexical analysis."""

    raw_text: str
    normalized_text: str
    tokens: tuple[LexerToken, ...]
    quantities: tuple[NormalizedQuantity, ...]
    well_ids: tuple[str, ...]
    inferred_zones: tuple[str, ...]
    inferred_ops: tuple[str, ...]
    coref_hints: tuple[CorefHint, ...] = field(default_factory=tuple)
    weighted_terms: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_text": self.raw_text,
            "normalized_text": self.normalized_text,
            "tokens": [t.to_dict() for t in self.tokens],
            "quantities": [q.to_dict() for q in self.quantities],
            "well_ids": list(self.well_ids),
            "inferred_zones": list(self.inferred_zones),
            "inferred_ops": list(self.inferred_ops),
            "coref_hints": [h.to_dict() for h in self.coref_hints],
            "weighted_terms": dict(self.weighted_terms),
        }
