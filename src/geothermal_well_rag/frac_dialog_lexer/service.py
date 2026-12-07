"""Geothermal dialog normalization, unit conversion, and offset-preserving lexer."""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

from geothermal_well_rag.frac_dialog_lexer.contracts import (
    FLOW_TO_M3H,
    OPERATION_KEYWORDS,
    PRESSURE_TO_MPA,
    WELL_ZONE_ALIASES,
    ZERO_WIDTH_CHARS,
    CharByteSpan,
    CorefHint,
    DialogTurn,
    LexerResult,
    LexerToken,
    NormalizedQuantity,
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

        merged_wells = list(current_res.well_ids)
        merged_zones = list(current_res.inferred_zones)
        merged_ops = list(current_res.inferred_ops)
        coref_hints: list[CorefHint] = []
        weighted = dict(current_res.weighted_terms)

        for depth, (prev_turn, prev_res) in enumerate(reversed(per_turn[:-1]), start=1):
            decay = self.carry_decay ** depth
            if not current_res.well_ids:
                for wid in prev_res.well_ids:
                    if wid not in merged_wells:
                        merged_wells.append(wid)
                        coref_hints.append(CorefHint("well_id", wid, prev_turn.turn_id, round(decay, 4)))
            if not current_res.inferred_zones:
                for zone in prev_res.inferred_zones:
                    if zone not in merged_zones:
                        merged_zones.append(zone)
                        coref_hints.append(CorefHint("well_zone", zone, prev_turn.turn_id, round(decay, 4)))
            if not current_res.inferred_ops:
                for op in prev_res.inferred_ops:
                    if op not in merged_ops:
                        merged_ops.append(op)
                        coref_hints.append(CorefHint("operation", op, prev_turn.turn_id, round(decay, 4)))
            for term, w in prev_res.weighted_terms.items():
                weighted[term] = max(weighted.get(term, 0.0), round(w * decay, 4))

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
        )
