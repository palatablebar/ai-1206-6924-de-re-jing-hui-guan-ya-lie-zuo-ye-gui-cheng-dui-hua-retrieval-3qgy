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

# Inquiry-mode keyword tables (matched against normalized text).
# A turn asking *about* an abolished limit quotes historical numbers; those
# quoted values must not be treated as operating requests.
ABOLISH_INQUIRY_KEYWORDS: tuple[str, ...] = (
    "废止",
    "作废",
    "撤下",
    "撤销",
    "停用",
    "失效",
    "废除",
    "旧版",
    "被替代",
    "已撤",
    "历史版本",
)

# Operating-request phrases: when any of these co-occurs with abolish
# keywords, the turn is still an operating request and limit alarms apply.
OPERATING_REQUEST_KEYWORDS: tuple[str, ...] = (
    "能按",
    "能否",
    "可否",
    "可以吗",
    "行吗",
    "行不行",
    "能不能",
    "能用",
    "还能用",
    "可用",
    "可以打",
    "能打",
    "准备",
    "打算",
    "改用",
    "打到",
    "执行",
    "按此",
    "照此",
)

# Working-condition regimes resolved across a conversation.
REGIME_INITIAL = "INITIAL"
REGIME_SAME_CONTEXT = "SAME_CONTEXT"
REGIME_PROCEDURE_SWITCH = "PROCEDURE_SWITCH"
REGIME_WELL_SWITCH = "WELL_SWITCH"

# Inquiry modes.
INQUIRY_NORMAL = "NORMAL"
INQUIRY_HISTORICAL_REVOKED = "HISTORICAL_REVOKED"

# Well-scoped condition fields survive a procedure switch on the same well;
# procedure-scoped fields (pressure / flow_rate) are reset on a switch.
WELL_SCOPED_DIMENSIONS = frozenset({"temperature"})
PROCEDURE_SCOPED_DIMENSIONS = frozenset({"pressure", "flow_rate"})
CONDITION_DIMENSIONS = ("pressure", "temperature", "flow_rate")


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
class CarriedQuantity:
    """Effective physical quantity for retrieval, explicit or inherited with decay."""

    dimension: str
    standard_value: float
    standard_unit: str
    source_turn_id: str
    decay_weight: float
    inherited: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ConditionField:
    """One resolved working-condition (工况) field with provenance for the checklist."""

    field_name: str
    value: str
    source: str  # "explicit" | "inherited" | "reset" | "missing"
    source_turn_id: str
    decay_weight: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WorkingCondition:
    """Working condition (工况) applied to this turn: regime plus per-field provenance."""

    regime: str
    fields: tuple[ConditionField, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "fields": [f.to_dict() for f in self.fields],
        }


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
    carried_quantities: tuple[CarriedQuantity, ...] = field(default_factory=tuple)
    history_term_weights: dict[str, float] = field(default_factory=dict)
    working_condition: WorkingCondition = field(
        default_factory=lambda: WorkingCondition(regime=REGIME_INITIAL)
    )
    inquiry_mode: str = INQUIRY_NORMAL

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
            "carried_quantities": [q.to_dict() for q in self.carried_quantities],
            "history_term_weights": dict(self.history_term_weights),
            "working_condition": self.working_condition.to_dict(),
            "inquiry_mode": self.inquiry_mode,
        }
