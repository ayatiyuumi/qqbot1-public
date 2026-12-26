"""不加载社区插件或浏览器，检查只有明确的下棋命令才补发提示。"""

from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock


_commands = runpy.run_path(str(Path(__file__).resolve().parents[1] / "src/bot_core/boardgame_commands.py"))
unmatched_command = _commands["unmatched_command"]
usage = _commands["usage"]


class BoardgameCommands(unittest.TestCase):
    def test_match_explicit_requests_only(self):
        for text in ("查看棋盘", "落子 A1", "五子棋", "五子棋真有意思", "/查看棋盘图片", "/查 看棋盘"):
            with self.subTest(text=text):
                self.assertEqual(unmatched_command(text, {"/"}, to_me=False), "")
        for text in ("五子棋后手", "围棋", "黑白棋执白"):
            self.assertEqual(unmatched_command(text, {"/"}, to_me=True), "start")
        for text in (" /显示棋局", "/查看棋盘", "/悔棋", "/落子 A1", "/结束游戏", "/跳过回合"):
            self.assertEqual(unmatched_command(text, {"/"}, to_me=False), "playing")
        self.assertEqual(unmatched_command("!重载围棋棋局", {"!"}, to_me=False), "reload")

    def test_missing_preconditions_and_private_usage(self):
        self.assertIn("群里", usage("playing", private=True, running=False))
        self.assertIn("@机器人", usage("playing", private=False, running=False))
        self.assertIn("/落子 A1", usage("playing", private=False, running=True))
        self.assertIn("已有", usage("start", private=False, running=True))
        self.assertIn("重载", usage("reload", private=False, running=False))

    def test_shortcuts_reuse_game_rules_and_command_prefix(self):
        upstream = Mock()
        _commands["install_shortcuts"](upstream, {"!"})
        self.assertEqual(upstream.boardgame.shortcut.call_count, 4)
        for call in upstream.boardgame.shortcut.call_args_list:
            self.assertEqual(call.kwargs["command"], "!boardgame")
            self.assertFalse(call.kwargs["fuzzy"])
            self.assertFalse(call.kwargs["compact"])
        self.assertEqual(upstream.boardgame_position.shortcut.call_args.kwargs["command"], "!落子")
        self.assertEqual(upstream.boardgame_reload.shortcut.call_args.kwargs["command"], "!重载棋局")
        upstream.reset_mock()
        _commands["install_shortcuts"](upstream, {"", "/"})
        upstream.boardgame.shortcut.assert_not_called()
