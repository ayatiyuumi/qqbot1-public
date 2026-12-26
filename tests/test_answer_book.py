# -*- coding: utf-8 -*-
"""答案之书：裁剪问题、抽答、格式化；不访问外网。"""

from __future__ import annotations

import random
import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.answer_book import book, handlers


class AnswerBookTests(unittest.TestCase):
    def test_clip_question(self) -> None:
        self.assertEqual(book.clip_question(""), "")
        self.assertEqual(book.clip_question("  今晚开黑吗  "), "今晚开黑吗")
        self.assertEqual(len(book.clip_question("哈" * 80)), book.MAX_QUESTION)
        self.assertEqual(book.clip_question("帮助"), "")

    def test_pick_and_format(self) -> None:
        rng = random.Random(0)
        answer = book.pick_answer(rng=rng)
        self.assertIn(answer, book.ANSWERS)
        card = book.format_card(answer, "今晚开黑吗")
        self.assertTrue(card.startswith("【答案之书】"))
        self.assertIn("问：今晚开黑吗", card)
        self.assertIn(f"答：{answer}", card)
        bare = book.format_card("可以。")
        self.assertNotIn("问：", bare)
        self.assertIn("答：可以。", bare)
        self.assertIn("/答案之书", handlers.usage_text())
        self.assertGreaterEqual(len(book.ANSWERS), 24)
        self.assertEqual(len(set(book.ANSWERS)), len(book.ANSWERS))
