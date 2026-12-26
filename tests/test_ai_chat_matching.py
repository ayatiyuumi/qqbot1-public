"""合成语气、梗词和注释。无需读取本地词库或模型配置。"""

import unittest
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import qq_faces, slang_match, sticker_annotation


def entry(meaning, *terms):
    return slang_match.SlangEntry(terms, meaning, "sample", tuple(sorted(terms, key=len, reverse=True)))


class ChatMatchingTests(unittest.TestCase):
    def test_strong_tones_precede_single_and_paired_matches(self):
        for user, reply, name in (
            ("辣眼睛", "普通回复", None),
            ("地狱", "裂开", "spicy"),
            ("地狱", "头疼，笑死", "brainache"),
            ("谢谢", "不客气，吃瓜", "watch"),
            ("谢谢", "客气了", None),
            ("谢谢", "收到", "love"),
            ("x" * 161, "笑死", None),
        ):
            with self.subTest(user=user, reply=reply):
                self.assertEqual(qq_faces.fallback_reaction(user, reply), qq_faces.FACE_IDS.get(name))

    def test_slang_primary_precedes_context_and_deduplicates_meanings_and_aliases(self):
        first = entry("同意", "没问题", "好呀")
        second = entry("拒绝", "不好")
        entries = [second, first, entry("同 意", "是的"), entry("同义", "好呀")]
        with patch.object(slang_match, "_load_entries", return_value=entries), \
                patch.object(slang_match, "_pinyin_windows", return_value=set()):
            self.assertEqual(slang_match.match_slang("没问题 好呀 是的", context="不好"), [first, second])
            self.assertEqual(slang_match.match_slang("没问题", context="不好", max_hits=0), [first])

    def test_legacy_and_json_tags_keep_separate_character_limits(self):
        scene, tags, caption, ocr = sticker_annotation._parse_annotation(
            '{"场景":"想睡觉","标签":["困"],"画面":"橘猫，午睡","文字":"好 困"}'
        )
        self.assertEqual((scene, caption, ocr), ("想睡觉", "橘猫，午睡", "好 困"))
        self.assertEqual(tags, ["困", "橘猫", "午睡", "好"])
        self.assertEqual(sticker_annotation._parse_annotation("点头|同意,开心"), ("点头", ["同意", "开心"], "", ""))
