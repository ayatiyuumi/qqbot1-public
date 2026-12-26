# 两层记忆（话题摘要 + 个人档案）的离线回归测试，不写真实 data 文件、不请求模型。
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import handlers, topic_memory as tm


class TopicMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = patch.object(tm, "DATA_FILE", Path(self.dir.name) / "m.json")
        self.p.start()
        self.pdb = patch.object(tm, "DB_FILE", Path(self.dir.name) / "ai_chat.db")
        self.pdb.start()
        tm.reset()
        self.prompts = []

        async def fake(prompt):
            self.prompts.append(prompt)
            return "- 周六开黑：小明（QQ：1）约的，还没定时间" if "话题记忆" in prompt else "叫他明哥；喜欢原神"

        self.f = patch.object(tm, "summarize_fn", fake)
        self.f.start()
        self.env = patch.dict("os.environ", {"AI_CHAT_TOPIC_EVERY": "3", "AI_CHAT_USER_EVERY": "2"})
        self.env.start()

    def tearDown(self):
        self.env.stop(); self.f.stop(); self.pdb.stop(); self.p.stop()
        from src.plugins.ai_chat import db
        db.close_all()
        self.dir.cleanup()
        tm.reset()

    async def _drain(self):
        for _ in range(5):
            await asyncio.sleep(0)
        if tm._tasks:
            await asyncio.gather(*list(tm._tasks))

    async def test_group_topic_shared_and_user_profile(self):
        key = tm.topic_key(group_id=10)
        tm.note_message(key=key, user_id=1, name="小明", text="周六开黑吗", now=1000)
        tm.note_message(key=key, user_id=1, name="小明", text="叫我明哥", now=1001)
        tm.note_message(key=key, user_id=2, name="小红", text="几点", now=1002)
        await self._drain()
        # 另一个人（QQ 3）来问，也能拿到群话题
        inj = tm.build_injection(key=key, user_id=3, now=1010)
        self.assertIn("周六开黑", inj)
        self.assertNotIn("明哥", inj)
        self.assertIn("明哥", tm.build_injection(key=key, user_id=1, now=1010))
        self.assertTrue(tm.DB_FILE.exists())
        self.assertIn("小明（QQ：1）", self.prompts[-2] + self.prompts[-1] + "".join(self.prompts))

    async def test_expiry_and_cap(self):
        key = tm.topic_key(user_id=5)
        for i in range(3):
            tm.note_message(key=key, user_id=5, name="a", text=f"m{i}", now=0)
        await self._drain()
        self.assertTrue(tm.topic_summary(key, now=10))
        self.assertEqual(tm.topic_summary(key, now=73 * 3600), "")
        self.assertLessEqual(len(tm._data["topics"][key]["summary"]), tm.topic_max_chars())

    async def test_failed_summary_keeps_pending(self):
        async def bad(prompt):
            return None
        with patch.object(tm, "summarize_fn", bad):
            key = tm.topic_key(group_id=11)
            for i in range(3):
                tm.note_message(key=key, user_id=1, name="a", text=f"x{i}", now=0)
            await self._drain()
        self.assertEqual(len(tm._data["topics"][key]["pending"]), 3)
        self.assertEqual(tm.topic_summary(key, now=1), "")

    async def test_bot_messages_not_in_user_profile(self):
        tm.note_message(key="g1", user_id=99, name="我", text="hi", is_bot=True)
        self.assertNotIn("99", tm._data["users"])

    def test_switch_off(self):
        with patch.dict("os.environ", {"AI_CHAT_TOPIC_MEMORY": "0", "AI_CHAT_USER_MEMORY": "0"}):
            tm.note_message(key="g1", user_id=1, name="a", text="hi")
            self.assertEqual(tm._data["topics"], {})
            self.assertEqual(tm.build_injection(key="g1", user_id=1), "")

    async def test_persisted_in_sqlite_and_reloaded(self):
        key = tm.topic_key(group_id=20)
        for i in range(3):
            tm.note_message(key=key, user_id=1, name="小明", text=f"周六开黑{i}", now=100)
        await self._drain()
        tm.note_message(key=key, user_id=2, name="小红", text="还没聊完", now=101)
        # 模拟重启：清空内存后从库里读回
        tm._loaded = False
        tm._data = {"v": 1, "topics": {}, "users": {}}
        self.assertIn("周六开黑", tm.topic_summary(key, now=200))
        self.assertEqual([r[3] for r in tm._data["topics"][key]["pending"]], ["还没聊完"])
        self.assertIn("明哥", tm.user_profile(1))

    def test_json_migrated_once(self):
        import json
        tm.DATA_FILE.write_text(json.dumps({"v": 1, "topics": {"g7": {"summary": "- 旧话题", "updated": 50,
            "pending": [[1, "1", "a", "hi"]], "last": 50}}, "users": {"1": {"profile": "爱猫", "updated": 1,
            "pending": [], "name": "a"}}}, ensure_ascii=False), encoding="utf-8")
        tm._loaded = False
        self.assertEqual(tm.topic_summary("g7", now=60), "- 旧话题")
        self.assertEqual(tm.user_profile(1), "爱猫")
        self.assertFalse(tm.DATA_FILE.exists())
        self.assertTrue(tm.DATA_FILE.with_name("m.json.migrated").exists())
        # 再次加载不会重复导入
        tm._loaded = False
        tm._data = {"v": 1, "topics": {}, "users": {}}
        self.assertEqual(len(tm._data["topics"]) + len(tm.topic_summary("g7", now=60)) > 0, True)
        self.assertEqual(len(tm._data["topics"]["g7"]["pending"]), 1)

    def test_water_and_immediate_repeat_stay_out_of_pending(self):
        key = tm.topic_key(group_id=30)
        tm.note_message(key=key, user_id=1, name="a", text="哈哈", now=1)
        tm.note_message(key=key, user_id=1, name="a", text="666", now=2)
        tm.note_message(key=key, user_id=1, name="a", text="周六开黑吗", now=3)
        tm.note_message(key=key, user_id=1, name="a", text="周六开黑吗", now=4)
        tm.note_message(key=key, user_id=1, name="a", text="几点", now=5)
        pending = [row[3] for row in tm._data["topics"][key]["pending"]]
        self.assertEqual(pending, ["周六开黑吗", "几点"])
        self.assertEqual(tm._data["users"]["1"]["pending"], ["周六开黑吗", "几点"])

    def test_handlers_wired(self):
        self.assertIs(tm.summarize_fn.__name__, "fake")  # patched in setUp
        self.assertTrue(callable(handlers._memory_summarize))


if __name__ == "__main__":
    unittest.main()
