"""MOJi 搜索结果解析和聊天回复的回归测试。"""

import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.moji_dict import format_reply
from src.plugins.moji_dict.client import Word, parse_words, search_url
from src.plugins.moji_dict.words import COMMON_WORDS


class MojiDictTests(unittest.TestCase):
    def test_parse_official_search_result(self) -> None:
        payload = {
            "word": {
                "list": [
                    {"targetId": "198919845", "targetType": 102,
                     "title": "猫 | ねこ ① | N2·N5", "excerpt": "[名] 猫；猫咪"},
                    {"targetId": "198994147", "targetType": 102,
                     "title": "猫に小判 | ねこにこばん ①", "excerpt": "[惯用] 对牛弹琴"},
                ]
            }
        }
        words = parse_words(payload)
        self.assertEqual(len(words), 2)
        self.assertEqual(words[0].meaning, "[名] 猫；猫咪")
        self.assertEqual(words[0].detail_url, "https://www.mojidict.com/details/198919845")

    def test_invalid_result_and_empty_result(self) -> None:
        self.assertEqual(parse_words({"word": {"list": []}}), [])
        self.assertEqual(parse_words({"word": {"list": [{"targetId": "../bad"}]}}), [])
        self.assertEqual(parse_words(None), [])

    def test_reply_shows_three_results_or_one_random_result(self) -> None:
        words = [Word(f"词{i}", f"解释{i}", f"https://www.mojidict.com/details/{i}") for i in range(4)]
        searched = format_reply("猫", words, random_word=False)
        random_result = format_reply("猫", words, random_word=True)
        self.assertIn("词2", searched)
        self.assertNotIn("词3", searched)
        self.assertIn("词0", random_result)
        self.assertNotIn("词1", random_result)
        self.assertIn("MOJi 随机学词", random_result)

    def test_search_url_and_wordbank(self) -> None:
        self.assertEqual(search_url("猫"), "https://www.mojidict.com/searchText/%E7%8C%AB")
        self.assertEqual(len(COMMON_WORDS), len(set(COMMON_WORDS)))
        self.assertGreaterEqual(len(COMMON_WORDS), 80)


if __name__ == "__main__":
    unittest.main()
