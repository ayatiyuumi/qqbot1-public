"""同一句已经由原插件回复时，不再交给自然聊天。不连 DeepSeek，不连 QQ。"""
import re
import unittest

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"}, log_level="ERROR")
    nonebot.get_driver().register_adapter(Adapter)

import src.plugins.fabing  # noqa: E402,F401
import src.plugins.fortune  # noqa: E402,F401
import src.plugins.multincm  # noqa: E402,F401
import src.plugins.what2eat  # noqa: E402,F401
from nonebot import get_plugin  # noqa: E402
from nonebot.matcher import matchers  # noqa: E402
from nonebot.rule import RegexRule, TrieRule  # noqa: E402
from nonebot_plugin_fortune import general_divine, limit_setting, specific_divine  # noqa: E402
from nonebot_plugin_multincm.data_source.song import SongSearcher  # noqa: E402
from nonebot_plugin_random_stereotypes.__main__ import cmd_stereotypes
from nonebot_plugin_random_stereotypes.config import config as fabing_config  # noqa: E402
from nonebot_plugin_what2eat import what2drink, what2eat  # noqa: E402


def _command_heads(matcher) -> set[str]:
    heads: set[str] = set()
    for checker in matcher.rule.checkers:
        cmds = getattr(getattr(checker, "call", None), "cmds", None)
        if not cmds:
            continue
        heads.update(cmd[0] for cmd in cmds if cmd)
    return heads


def _song_matcher():
    plugin = get_plugin("nonebot_plugin_multincm")
    names = set(SongSearcher.commands)
    for matcher in plugin.matcher:
        if _command_heads(matcher) & names:
            return matcher
    return None


class SingleReplyTests(unittest.TestCase):
    def test_eat_and_fortune_block_later_chat(self):
        self.assertTrue(what2eat.block)
        self.assertTrue(what2drink.block)
        self.assertLess(what2eat.priority, 20)
        self.assertLess(what2drink.priority, 20)
        self.assertGreater(what2eat.priority, 1)
        for matcher in (general_divine, specific_divine, limit_setting):
            self.assertTrue(matcher.block)
            self.assertLess(matcher.priority, 20)
            self.assertGreater(matcher.priority, 1)

    def test_song_search_blocks_without_sharing_observer_slot(self):
        matcher = _song_matcher()
        self.assertIsNotNone(matcher)
        self.assertTrue(matcher.block)
        self.assertEqual(matcher.priority, 15)
        self.assertIn(matcher, matchers[15])
        self.assertNotIn(matcher, matchers.get(1) or [])

    def test_fabing_uses_original_plugin_before_chat(self):
        self.assertTrue(cmd_stereotypes.block)
        self.assertEqual(cmd_stereotypes.priority, 15)
        self.assertIn(cmd_stereotypes, matchers[15])
        heads = _command_heads(cmd_stereotypes)
        for word in ("发病", "发电", "发癫"):
            self.assertIn(word, heads)
            self.assertEqual(TrieRule.prefix[word].command, (word,))
        self.assertFalse(TrieRule.prefix.longest_prefix("帮我发病"))
        self.assertEqual(TrieRule.prefix.longest_prefix("发病 小明").key, "发病")
        self.assertEqual(TrieRule.prefix.longest_prefix("发电").key, "发电")


    def _regex(self, matcher) -> str:
        for checker in matcher.rule.checkers:
            rule = getattr(checker, "call", None)
            if isinstance(rule, RegexRule):
                return rule.regex
        raise AssertionError("no regex")

    def test_eat_matches_plain_text_only(self):
        for matcher, verb in ((what2eat, "吃"), (what2drink, "喝")):
            pat = self._regex(matcher)
            plain = f"今天{verb}什么"
            self.assertIsNotNone(re.search(pat, plain), plain)
            self.assertIsNone(re.search(pat, f"[CQ:at,qq=10002] {plain}"))
            self.assertIsNone(re.search(pat, f"[CQ:at,qq=10002,name=TestBot] {plain}"))
            self.assertIsNone(re.search(pat, f"[CQ:reply,id=123][CQ:at,qq=1] {plain}"))
            self.assertIsNone(re.search(pat, f"{plain}呀"))
            self.assertIsNone(re.search(pat, f"帮我{plain}"))

    def test_fabing_hides_trigger_user_prefix(self):
        self.assertFalse(fabing_config.stereotypes_show_trigger_user_name)
