"""Geothermal dialog normalization, unit conversion, and offset-preserving lexer."""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

from geothermal_well_rag.frac_dialog_lexer.contracts import (
    ABOLISH_INQUIRY_KEYWORDS,
    CONDITION_DIMENSIONS,
    FLOW_TO_M3H,
    INQUIRY_HISTORICAL_REVOKED,
    INQUIRY_NORMAL,
    OPERATING_REQUEST_KEYWORDS,
    OPERATION_KEYWORDS,
    PRESSURE_TO_MPA,
    PROCEDURE_SCOPED_DIMENSIONS,
    REGIME_INITIAL,
    REGIME_PROCEDURE_SWITCH,
    REGIME_SAME_CONTEXT,
    REGIME_WELL_SWITCH,
    WELL_ZONE_ALIASES,
    ZERO_WIDTH_CHARS,
    CarriedQuantity,
    CharByteSpan,
    ConditionField,
    CorefHint,
    DialogTurn,
    LexerResult,
    LexerToken,
    NormalizedQuantity,
    WorkingCondition,
)


_QUANTITY_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(mpa|kpa|bar|psi|°c|℃|°f|℉|m3/h|m\^3/h|l/s|l/min|bpm|(?<![a-z])[ck](?![a-z]))",
    re.IGNORECASE,
)
_WELL_ID_RE = re.compile(r"(?<![a-z0-9])(?:rb|gr|gw|gt)[-_]?\d{2,3}(?![a-z0-9])", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-/.^][a-z0-9]+)*|[\u4e00-\u9fff]{1,6}|[°℃℉]+")


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return 0x4E00 <= code <= 0x9FFF


def _normalize_cluster(cluster: str) -> str:
    """Normalize a single user-perceived cluster while folding Latin diacritics."""
    nfkc = unicodedata.normalize("NFKC", cluster)
    out_chars: list[str] = []
    for ch in nfkc:
        if ch in ZERO_WIDTH_CHARS:
            continue
        if _is_cjk(ch) or ch in {"°", "℃", "℉"}:
            out_chars.append(ch)
            continue
        decomposed = unicodedata.normalize("NFKD", ch)
        for sub in decomposed:
            if unicodedata.category(sub) == "Mn":
                continue
            out_chars.append(sub.lower())
    return "".join(out_chars)


def _split_clusters(raw_text: str) -> list[tuple[int, int, str]]:
    """Group base code points with trailing combining marks into alignment clusters."""
    clusters: list[tuple[int, int, str]] = []
    n = len(raw_text)
    idx = 0
    while idx < n:
        ch = raw_text[idx]
        if ch in ZERO_WIDTH_CHARS:
            idx += 1
            continue
        end = idx + 1
        while end < n:
            nxt = raw_text[end]
            if unicodedata.combining(nxt) != 0 or unicodedata.category(nxt) == "Mn":
                end += 1
            else:
                break
        clusters.append((idx, end, raw_text[idx:end]))
        idx = end
    return clusters


def build_alignment(raw_text: str) -> tuple[str, list[tuple[int, int]], list[int]]:
    """Build normalized text alongside per-char raw bounds and UTF-8 byte prefix sums."""
    byte_prefix: list[int] = [0]
    for ch in raw_text:
        byte_prefix.append(byte_prefix[-1] + len(ch.encode("utf-8")))

    norm_chars: list[str] = []
    char_spans: list[tuple[int, int]] = []
    for c_start, c_end, cluster in _split_clusters(raw_text):
        piece = _normalize_cluster(cluster)
        if not piece:
            continue
        for pch in piece:
            norm_chars.append(pch)
            char_spans.append((c_start, c_end))
    return "".join(norm_chars), char_spans, byte_prefix


def _project_span(
    raw_text: str,
    char_spans: list[tuple[int, int]],
    byte_prefix: list[int],
    norm_start: int,
    norm_end: int,
) -> CharByteSpan:
    """Project a normalized slice back onto exact raw char and UTF-8 byte offsets."""
    char_start = char_spans[norm_start][0]
    char_end = char_spans[norm_end - 1][1]
    byte_start = byte_prefix[char_start]
    byte_end = byte_prefix[char_end]
    return CharByteSpan(
        char_start=char_start,
        char_end=char_end,
        byte_start=byte_start,
        byte_end=byte_end,
        raw_slice=raw_text[char_start:char_end],
    )


def _convert_quantity(val: float, unit_raw: str) -> tuple[str, float, str] | None:
    unit = unit_raw.lower()
    if unit in PRESSURE_TO_MPA:
        return "pressure", val * PRESSURE_TO_MPA[unit], "MPa"
    if unit in FLOW_TO_M3H:
        return "flow_rate", val * FLOW_TO_M3H[unit], "m3/h"
    if unit in {"°c", "℃", "c"}:
        return "temperature", val, "degC"
    if unit in {"°f", "℉"}:
        return "temperature", (val - 32.0) * 5.0 / 9.0, "degC"
    if unit == "k":
        return "temperature", val - 273.15, "degC"
    return None


def _latest_quantity_of(quantities: Sequence[NormalizedQuantity], dim: str) -> NormalizedQuantity | None:
    """Return the most recently mentioned quantity of a dimension within one turn."""
    matched = [q for q in quantities if q.dimension == dim]
    return matched[-1] if matched else None


def _detect_inquiry_mode(norm_text: str) -> str:
    """Classify a turn as historical revoked-limit inquiry vs normal operating dialog."""
    if not any(kw in norm_text for kw in ABOLISH_INQUIRY_KEYWORDS):
        return INQUIRY_NORMAL
    if any(kw in norm_text for kw in OPERATING_REQUEST_KEYWORDS):
        return INQUIRY_NORMAL
    return INQUIRY_HISTORICAL_REVOKED


def _is_procedure_bound_term(term: str, effective_ops: Sequence[str]) -> bool:
    """Decide whether a history retrieval term belongs to the old procedure's regime."""
    lowered = term.lower()
    for dim in PROCEDURE_SCOPED_DIMENSIONS:
        if lowered.startswith(f"{dim}:"):
            return True
    for kw, op_name in OPERATION_KEYWORDS.items():
        if kw in lowered and op_name not in effective_ops:
            return True
    return False


class FracDialogLexerService:
    """Multi-turn geothermal well fracturing lexer preserving raw character and UTF-8 byte spans."""

    def __init__(self, carry_decay: float = 0.85, max_history_turns: int = 6) -> None:
        self.carry_decay = carry_decay
        self.max_history_turns = max_history_turns

    def lex_turn(self, raw_text: str) -> LexerResult:
        """Lex a single turn, extracting normalized tokens, units, well IDs, zones, and ops."""
        norm_text, char_spans, byte_prefix = build_alignment(raw_text)

        tokens: list[LexerToken] = []
        for match in _TOKEN_RE.finditer(norm_text):
            span = _project_span(raw_text, char_spans, byte_prefix, match.start(), match.end())
            tok_text = match.group(0)
            kind = "cjk_phrase" if _is_cjk(tok_text[0]) else "ascii_term"
            tokens.append(LexerToken(text=tok_text, kind=kind, span=span))

        quantities: list[NormalizedQuantity] = []
        for qm in _QUANTITY_RE.finditer(norm_text):
            raw_val = float(qm.group(1))
            raw_unit = qm.group(2)
            converted = _convert_quantity(raw_val, raw_unit)
            if converted is None:
                continue
            dim, std_val, std_unit = converted
            span = _project_span(raw_text, char_spans, byte_prefix, qm.start(), qm.end())
            quantities.append(
                NormalizedQuantity(
                    dimension=dim,
                    raw_value=raw_val,
                    raw_unit=raw_unit,
                    standard_value=std_val,
                    standard_unit=std_unit,
                    span=span,
                )
            )

        well_ids: list[str] = []
        for wm in _WELL_ID_RE.finditer(norm_text):
            wid = wm.group(0).upper().replace("_", "-")
            if "-" not in wid and len(wid) >= 4:
                wid = f"{wid[:2]}-{wid[2:]}"
            if wid not in well_ids:
                well_ids.append(wid)

        inferred_zones: list[str] = []
        for alias, zone in WELL_ZONE_ALIASES.items():
            if alias in norm_text and zone not in inferred_zones:
                inferred_zones.append(zone)

        inferred_ops: list[str] = []
        for kw, op_name in OPERATION_KEYWORDS.items():
            if kw in norm_text and op_name not in inferred_ops:
                inferred_ops.append(op_name)

        weighted: dict[str, float] = {}
        for tok in tokens:
            weighted[tok.text] = max(weighted.get(tok.text, 0.0), 1.0)
        for q in quantities:
            key = f"{q.dimension}:{round(q.standard_value, 1)}{q.standard_unit}"
            weighted[key] = 1.25

        carried = tuple(
            CarriedQuantity(
                dimension=q.dimension,
                standard_value=q.standard_value,
                standard_unit=q.standard_unit,
                source_turn_id="",
                decay_weight=1.0,
                inherited=False,
            )
            for q in quantities
        )
        condition_fields = [
            ConditionField("well_id", ",".join(well_ids), "explicit" if well_ids else "missing", "", 1.0 if well_ids else 0.0),
            ConditionField(
                "well_zone",
                ",".join(inferred_zones),
                "explicit" if inferred_zones else "missing",
                "",
                1.0 if inferred_zones else 0.0,
            ),
            ConditionField(
                "operation",
                ",".join(inferred_ops),
                "explicit" if inferred_ops else "missing",
                "",
                1.0 if inferred_ops else 0.0,
            ),
        ]
        for dim in CONDITION_DIMENSIONS:
            q = _latest_quantity_of(quantities, dim)
            condition_fields.append(
                ConditionField(
                    dim,
                    f"{round(q.standard_value, 6)} {q.standard_unit}" if q is not None else "",
                    "explicit" if q is not None else "missing",
                    "",
                    1.0 if q is not None else 0.0,
                )
            )

        return LexerResult(
            raw_text=raw_text,
            normalized_text=norm_text,
            tokens=tuple(tokens),
            quantities=tuple(quantities),
            well_ids=tuple(well_ids),
            inferred_zones=tuple(inferred_zones),
            inferred_ops=tuple(inferred_ops),
            coref_hints=(),
            weighted_terms=weighted,
            carried_quantities=carried,
            history_term_weights={},
            working_condition=WorkingCondition(regime=REGIME_INITIAL, fields=tuple(condition_fields)),
            inquiry_mode=_detect_inquiry_mode(norm_text),
        )

    def lex_conversation(self, turns: Sequence[DialogTurn | str]) -> LexerResult:
        """Analyze a multi-turn conversation and carry forward well/zone/op context."""
        dialog_turns = [
            t if isinstance(t, DialogTurn) else DialogTurn(turn_id=f"turn_{idx + 1}", raw_text=str(t))
            for idx, t in enumerate(turns)
        ]
        if not dialog_turns:
            return self.lex_turn("")

        window = dialog_turns[-self.max_history_turns :]
        per_turn = [(t, self.lex_turn(t.raw_text)) for t in window]
        current_turn, current_res = per_turn[-1]
        history = list(reversed(per_turn[:-1]))  # nearest previous turn first

        def nearest(attr: str) -> tuple[list[str], str, int]:
            for depth, (prev_turn, prev_res) in enumerate(history, start=1):
                vals = list(getattr(prev_res, attr))
                if vals:
                    return vals, prev_turn.turn_id, depth
            return [], "", 0

        hist_wells, hist_wells_turn, hist_wells_depth = nearest("well_ids")
        hist_zones, hist_zones_turn, hist_zones_depth = nearest("inferred_zones")
        hist_ops, hist_ops_turn, hist_ops_depth = nearest("inferred_ops")

        cur_wells = list(current_res.well_ids)
        cur_zones = list(current_res.inferred_zones)
        cur_ops = list(current_res.inferred_ops)

        well_switch = bool(cur_wells) and bool(hist_wells) and set(cur_wells).isdisjoint(hist_wells)
        proc_switch = (
            not well_switch
            and bool(cur_ops)
            and bool(hist_ops)
            and set(cur_ops).isdisjoint(hist_ops)
        )
        if not history:
            regime = REGIME_INITIAL
        elif well_switch:
            regime = REGIME_WELL_SWITCH
        elif proc_switch:
            regime = REGIME_PROCEDURE_SWITCH
        else:
            regime = REGIME_SAME_CONTEXT

        merged_wells = list(cur_wells)
        merged_zones = list(cur_zones)
        merged_ops = list(cur_ops)
        coref_hints: list[CorefHint] = []
        condition_fields: list[ConditionField] = []

        # Well identity: inherited from the nearest turn that named a well.
        if not cur_wells and hist_wells:
            decay = round(self.carry_decay**hist_wells_depth, 4)
            merged_wells = list(hist_wells)
            coref_hints.append(CorefHint("well_id", ",".join(hist_wells), hist_wells_turn, decay))
            condition_fields.append(ConditionField("well_id", ",".join(hist_wells), "inherited", hist_wells_turn, decay))
        elif cur_wells:
            condition_fields.append(ConditionField("well_id", ",".join(cur_wells), "explicit", current_turn.turn_id, 1.0))
        else:
            condition_fields.append(ConditionField("well_id", "", "missing", "", 0.0))

        # Well zone is well-scoped: never inherited across an explicit well switch.
        if not cur_zones and hist_zones and regime != REGIME_WELL_SWITCH:
            decay = round(self.carry_decay**hist_zones_depth, 4)
            merged_zones = list(hist_zones)
            coref_hints.append(CorefHint("well_zone", ",".join(hist_zones), hist_zones_turn, decay))
            condition_fields.append(ConditionField("well_zone", ",".join(hist_zones), "inherited", hist_zones_turn, decay))
        elif cur_zones:
            condition_fields.append(ConditionField("well_zone", ",".join(cur_zones), "explicit", current_turn.turn_id, 1.0))
        else:
            condition_fields.append(ConditionField("well_zone", "", "missing", "", 0.0))

        # Operation context is conversation-level and survives even a well switch.
        if not cur_ops and hist_ops:
            decay = round(self.carry_decay**hist_ops_depth, 4)
            merged_ops = list(hist_ops)
            coref_hints.append(CorefHint("operation", ",".join(hist_ops), hist_ops_turn, decay))
            condition_fields.append(ConditionField("operation", ",".join(hist_ops), "inherited", hist_ops_turn, decay))
        elif cur_ops:
            condition_fields.append(ConditionField("operation", ",".join(cur_ops), "explicit", current_turn.turn_id, 1.0))
        else:
            condition_fields.append(ConditionField("operation", "", "missing", "", 0.0))

        effective_ops = merged_ops

        # Physical quantities: explicit in current turn wins; otherwise inherit by scope.
        carried: list[CarriedQuantity] = []
        for dim in CONDITION_DIMENSIONS:
            cur_q = _latest_quantity_of(current_res.quantities, dim)
            if cur_q is not None:
                carried.append(
                    CarriedQuantity(dim, cur_q.standard_value, cur_q.standard_unit, current_turn.turn_id, 1.0, False)
                )
                condition_fields.append(
                    ConditionField(
                        dim,
                        f"{round(cur_q.standard_value, 6)} {cur_q.standard_unit}",
                        "explicit",
                        current_turn.turn_id,
                        1.0,
                    )
                )
                continue

            reset = regime == REGIME_WELL_SWITCH or (
                dim in PROCEDURE_SCOPED_DIMENSIONS and regime == REGIME_PROCEDURE_SWITCH
            )
            if reset:
                # Record the dropped stale value so the checklist shows the system's decision.
                dropped_val = ""
                dropped_turn = ""
                for prev_turn, prev_res in history:
                    q = _latest_quantity_of(prev_res.quantities, dim)
                    if q is not None:
                        dropped_val = f"{round(q.standard_value, 6)} {q.standard_unit}"
                        dropped_turn = prev_turn.turn_id
                        break
                if dropped_val:
                    condition_fields.append(ConditionField(dim, dropped_val, "reset", dropped_turn, 0.0))
                else:
                    condition_fields.append(ConditionField(dim, "", "missing", "", 0.0))
                continue

            inherited_q: CarriedQuantity | None = None
            for depth, (prev_turn, prev_res) in enumerate(history, start=1):
                q = _latest_quantity_of(prev_res.quantities, dim)
                if q is not None:
                    decay = round(self.carry_decay**depth, 4)
                    inherited_q = CarriedQuantity(dim, q.standard_value, q.standard_unit, prev_turn.turn_id, decay, True)
                    break
            if inherited_q is not None:
                carried.append(inherited_q)
                val_label = f"{round(inherited_q.standard_value, 6)} {inherited_q.standard_unit}"
                coref_hints.append(
                    CorefHint(dim, val_label, inherited_q.source_turn_id, inherited_q.decay_weight)
                )
                condition_fields.append(
                    ConditionField(dim, val_label, "inherited", inherited_q.source_turn_id, inherited_q.decay_weight)
                )
            else:
                condition_fields.append(ConditionField(dim, "", "missing", "", 0.0))

        # Decayed history retrieval terms; filtered by regime so a stale procedure's
        # vocabulary and operating coordinates cannot distort the recall ranking.
        history_weights: dict[str, float] = {}
        if regime != REGIME_WELL_SWITCH:
            for depth, (prev_turn, prev_res) in enumerate(history, start=1):
                decay = round(self.carry_decay**depth, 4)
                for term, w in prev_res.weighted_terms.items():
                    if regime == REGIME_PROCEDURE_SWITCH and _is_procedure_bound_term(term, effective_ops):
                        continue
                    history_weights[term] = max(history_weights.get(term, 0.0), round(w * decay, 4))

        weighted = dict(current_res.weighted_terms)
        for term, w in history_weights.items():
            weighted[term] = max(weighted.get(term, 0.0), w)

        # Historical revoked-limit inquiry mode: explicit on this turn, else inherited
        # from the nearest historical turn unless the current turn is an operating request.
        inquiry_mode = current_res.inquiry_mode
        if inquiry_mode == INQUIRY_NORMAL and regime != REGIME_WELL_SWITCH:
            cur_operating = any(kw in current_res.normalized_text for kw in OPERATING_REQUEST_KEYWORDS)
            if not cur_operating:
                for depth, (prev_turn, prev_res) in enumerate(history, start=1):
                    if prev_res.inquiry_mode == INQUIRY_HISTORICAL_REVOKED:
                        inquiry_mode = INQUIRY_HISTORICAL_REVOKED
                        coref_hints.append(
                            CorefHint(
                                "inquiry_mode",
                                INQUIRY_HISTORICAL_REVOKED,
                                prev_turn.turn_id,
                                round(self.carry_decay**depth, 4),
                            )
                        )
                        break

        return LexerResult(
            raw_text=current_res.raw_text,
            normalized_text=current_res.normalized_text,
            tokens=current_res.tokens,
            quantities=current_res.quantities,
            well_ids=tuple(merged_wells),
            inferred_zones=tuple(merged_zones),
            inferred_ops=tuple(merged_ops),
            coref_hints=tuple(coref_hints),
            weighted_terms=weighted,
            carried_quantities=tuple(carried),
            history_term_weights=history_weights,
            working_condition=WorkingCondition(regime=regime, fields=tuple(condition_fields)),
            inquiry_mode=inquiry_mode,
        )
