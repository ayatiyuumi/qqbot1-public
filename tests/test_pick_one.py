# -*- coding: utf-8 -*-
"""抽人：解析参数、排除机器人、格式化；不访问 QQ。"""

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

from src.plugins.pick_one import pick


class PickOneTests(unittest.TestCase):
    def test_parse_request(self) -> None:
        self.assertEqual(pick.parse_request(""), {"mode": "member"})
        self.assertEqual(pick.parse_request("  "), {"mode": "member"})
        self.assertEqual(pick.parse_request("100"), {"mode": "number", "high": 100})
        self.assertEqual(pick.parse_request("1"), {"mode": "usage"})
        self.assertEqual(pick.parse_request("吃饭"), {"mode": "usage"})
        self.assertEqual(
            pick.parse_request("吃饭 睡觉 打游戏"),
            {"mode": "choice", "choices": ["吃饭", "睡觉", "打游戏"]},
        )

    def test_invalid_or_too_many_choices_do_not_produce_a_biased_result(self) -> None:
        for raw in ("²", "9" * 5000, "0", "10001",
                    " ".join(str(i) for i in range(pick.MAX_CHOICES + 1))):
            with self.subTest(text=raw[:25]):
                self.assertEqual(pick.parse_request(raw), {"mode": "usage"})
        self.assertEqual(pick.parse_request("１２"), {"mode": "number", "high": 12})

    def test_invalid_ids_are_not_rounded_or_mentioned(self):
        values = [True, 1.9, float("inf"), "9" * 5000, "1e6", 2**53, "2", "２", "3"]
        group = [{"user_id": uid} for uid in values]
        drawn = pick.eligible_members(group, self_id=3)
        self.assertEqual([str(item["user_id"]) for item in drawn], ["2"])

    def test_pick_member_skips_bot_and_prefers_card(self) -> None:
        members = [
            {"user_id": 1, "nickname": "机器人", "card": ""},
            {"user_id": 2, "nickname": "真名", "card": "花名"},
            {"user_id": 2, "nickname": "重复"},
            {"user_id": 3, "nickname": "乙"},
        ]
        rng = random.Random(0)
        chosen = pick.pick_member(members, self_id=1, rng=rng)
        self.assertIsNotNone(chosen)
        self.assertIn(int(chosen["user_id"]), {2, 3})
        self.assertEqual(pick.member_label({"user_id": 2, "nickname": "真名", "card": "花名"}), "花名")
        self.assertIsNone(pick.pick_member([{"user_id": 1}], self_id=1))
        self.assertIn("花名", pick.format_member({"user_id": 2, "card": "花名"}))

    def test_choice_and_number(self) -> None:
        rng = random.Random(1)
        self.assertIn(pick.pick_choice(["甲", "乙"], rng=rng), {"甲", "乙"})
        rolled = pick.roll_number(6, rng=random.Random(2))
        self.assertGreaterEqual(rolled, 1)
        self.assertLessEqual(rolled, 6)
        self.assertEqual(pick.format_choice("睡觉"), "抽到了：睡觉")
        self.assertEqual(pick.format_number(7, 100), "从 1 到 100 抽到了 7")
        self.assertIn("/抽人", pick.usage_text())
