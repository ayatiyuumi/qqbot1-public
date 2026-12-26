"""主人口气样本：只收指定 QQ 的短句，纸鸢以外不注入。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import owner_voice


class OwnerVoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="owner-voice-")
        self.addCleanup(self.temporary.cleanup)
        self.plugin_dir = Path(self.temporary.name)
        folder = self.plugin_dir / "personas"
        folder.mkdir()
        (folder / "zy.txt").write_text("# 名称：纸鸢\n你是纸鸢\n", encoding="utf-8")
        (folder / "chika.txt").write_text("# 名称：藤原千花\n你是千花\n", encoding="utf-8")
        owner_voice._path_override = Path(self.temporary.name) / "owner_voice.json"
        owner_voice._owner_override = {"10001"}
        self.addCleanup(self._clear_override)

    def _clear_override(self) -> None:
        owner_voice._path_override = None
        owner_voice._owner_override = None

    def test_observe_keeps_owner_lines_only(self) -> None:
        self.assertTrue(owner_voice.observe("10001", "又熬夜了是吧"))
        self.assertFalse(owner_voice.observe("20002", "别人的话"))
        self.assertFalse(owner_voice.observe("10001", "/人设"))
        self.assertFalse(owner_voice.observe("10001", "电话 13800000000"))
        lines = owner_voice._load()
        self.assertEqual(lines, ["又熬夜了是吧"])

    def test_prompt_only_for_zy_after_enough_lines(self) -> None:
        from src.bot_core import persona as persona_store

        persona_store.set_global_persona(self.plugin_dir, "zy")
        for index in range(5):
            owner_voice.observe("10001", f"短句{index}啊")
        self.assertEqual(owner_voice.prompt_block(self.plugin_dir), "")
        owner_voice.observe("10001", "这配色在打架")
        block = owner_voice.prompt_block(self.plugin_dir)
        self.assertIn("这配色在打架", block)
        self.assertNotIn("10001", block)
        persona_store.set_global_persona(self.plugin_dir, "chika")
        self.assertEqual(owner_voice.prompt_block(self.plugin_dir), "")


if __name__ == "__main__":
    unittest.main()
