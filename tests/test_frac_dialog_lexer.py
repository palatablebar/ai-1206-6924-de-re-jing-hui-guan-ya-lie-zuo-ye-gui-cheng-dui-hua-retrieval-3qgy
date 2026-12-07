"""Unit tests for frac_dialog_lexer subpackage."""

import unittest

from geothermal_well_rag.frac_dialog_lexer import DialogTurn, FracDialogLexerService


class TestFracDialogLexer(unittest.TestCase):
    def setUp(self) -> None:
        self.lexer = FracDialogLexerService(carry_decay=0.85, max_history_turns=6)

    def test_nfkc_zero_width_and_emoji_offset_alignment(self) -> None:
        raw = "\ufeffＲＢ－０４井\u200b东区回灌压裂，井底１２８℃、泵压３８５ｂａｒ🔥 re\u0301inject"
        res = self.lexer.lex_turn(raw)
        raw_utf8 = raw.encode("utf-8")

        for tok in res.tokens:
            char_slice = raw[tok.span.char_start : tok.span.char_end]
            byte_slice = raw_utf8[tok.span.byte_start : tok.span.byte_end].decode("utf-8")
            self.assertEqual(char_slice, byte_slice)
            self.assertEqual(char_slice, tok.span.raw_slice)

        for qty in res.quantities:
            char_slice = raw[qty.span.char_start : qty.span.char_end]
            byte_slice = raw_utf8[qty.span.byte_start : qty.span.byte_end].decode("utf-8")
            self.assertEqual(char_slice, byte_slice)
            self.assertEqual(char_slice, qty.span.raw_slice)

        self.assertIn("RB-04", res.well_ids)
        self.assertIn("ZONE-EAST-REINJ", res.inferred_zones)
        self.assertIn("REINJECTION", res.inferred_ops)
        self.assertTrue(any(t.text == "reinject" and t.span.raw_slice == "re\u0301inject" for t in res.tokens))

    def test_pressure_unit_conversions_to_mpa(self) -> None:
        res = self.lexer.lex_turn("井口压力 355 bar，峰值 5000 psi 与 35000 kPa")
        pressures = [q for q in res.quantities if q.dimension == "pressure"]
        self.assertEqual(len(pressures), 3)
        self.assertAlmostEqual(pressures[0].standard_value, 35.5, places=4)
        self.assertAlmostEqual(pressures[1].standard_value, 5000 * 0.00689476, places=4)
        self.assertAlmostEqual(pressures[2].standard_value, 35.0, places=4)

    def test_temperature_unit_conversions_to_degc(self) -> None:
        res = self.lexer.lex_turn("地层温度 275 ℉，预冷液 350 K，目标 135 ℃")
        temps = [q for q in res.quantities if q.dimension == "temperature"]
        self.assertEqual(len(temps), 3)
        self.assertAlmostEqual(temps[0].standard_value, (275.0 - 32.0) * 5.0 / 9.0, places=3)
        self.assertAlmostEqual(temps[1].standard_value, 350.0 - 273.15, places=3)
        self.assertAlmostEqual(temps[2].standard_value, 135.0, places=3)

    def test_flow_rate_unit_conversions_to_m3h(self) -> None:
        res = self.lexer.lex_turn("排量 1800 L/min、30 L/s、10 bpm 与 115 m3/h")
        flows = [q for q in res.quantities if q.dimension == "flow_rate"]
        self.assertEqual(len(flows), 4)
        self.assertAlmostEqual(flows[0].standard_value, 108.0, places=3)
        self.assertAlmostEqual(flows[1].standard_value, 108.0, places=3)
        self.assertAlmostEqual(flows[2].standard_value, 95.392, places=3)
        self.assertAlmostEqual(flows[3].standard_value, 115.0, places=3)

    def test_multiturn_coreference_carryover_and_decay(self) -> None:
        turns = [
            DialogTurn("t1", "GR-07 井北区干热岩压裂"),
            DialogTurn("t2", "若排量提至 220 m3/h，泵压上限多少？"),
        ]
        res = self.lexer.lex_conversation(turns)
        self.assertEqual(res.well_ids, ("GR-07",))
        self.assertEqual(res.inferred_zones, ("ZONE-NORTH-HDR",))
        self.assertIn("HYDRAULIC_FRAC", res.inferred_ops)
        self.assertTrue(any(h.field_name == "well_id" and h.source_turn_id == "t1" for h in res.coref_hints))

    def test_empty_and_punctuation_only_input_safe(self) -> None:
        res_empty = self.lexer.lex_conversation([])
        self.assertEqual(res_empty.normalized_text, "")
        self.assertEqual(res_empty.tokens, ())
        res_zw = self.lexer.lex_turn("\ufeff\u200b\u200d🔥🔥")
        self.assertEqual(res_zw.quantities, ())
        self.assertEqual(res_zw.well_ids, ())


if __name__ == "__main__":
    unittest.main()
