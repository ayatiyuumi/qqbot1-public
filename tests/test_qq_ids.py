"""消息编号出站形态：不连 QQ，也不初始化 NoneBot。"""

import json
import unittest

from src.bot_core.qq_ids import parse_qq_number, qq_api_id


class QqApiIdTests(unittest.TestCase):
    def test_input_number_is_exact_positive_and_bounded(self):
        for raw in ("0", "²", "-11", "+11", "①", "3.0", "9" * 5000, str(2**53)):
            with self.subTest(value=raw[:20]):
                self.assertIsNone(parse_qq_number(raw))
        self.assertEqual(parse_qq_number(" ００２３ "), 23)
        self.assertEqual(parse_qq_number(str(2**53 - 1)), 2**53 - 1)

    def test_large_int_stays_exact_inside_json_string(self):
        big = 2**53 + 1
        text = qq_api_id(big)
        self.assertEqual(text, "9007199254740993")
        self.assertIn('"9007199254740993"', json.dumps({"message_id": text}))

    def test_strips_text_and_rejects_empty_or_bool(self):
        self.assertEqual(qq_api_id("  42  "), "42")
        with self.assertRaises(ValueError):
            qq_api_id(None)
        with self.assertRaises(ValueError):
            qq_api_id(True)
        with self.assertRaises(ValueError):
            qq_api_id("  ")
