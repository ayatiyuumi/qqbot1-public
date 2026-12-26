# -*- coding: utf-8 -*-
"""群聊语录：收录、去重、抽取、删除权限；不发 QQ。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.group_quotes import handlers, store


class GroupQuotesStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="group-quotes-")
        self.addCleanup(temporary.cleanup)
        self._old = store.DATA_FILE
        store.reset_for_tests(Path(temporary.name) / "quotes.json")

    def test_disk_failure_does_not_publish_add_or_deletion(self):
        quote = dict(user_id=1, nickname="test", text="第一条", added_by=2)
        store.add_quote(1, **quote)
        with patch("src.bot_core.json_store.atomic_write_json", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                store.add_quote(1, **{**quote, "text": "第二条"})
            with self.assertRaises(OSError):
                store.delete_quote(1, 1)
        self.assertEqual([row["text"] for row in store.list_quotes(1)], ["第一条"])
        self.assertEqual(store.add_quote(1, **{**quote, "text": "新"})["item"]["id"], 2)

    def test_bad_data_is_preserved_and_queries_do_not_change_the_store(self):
        store.DATA_FILE.write_text('{"groups":false}', encoding="utf-8")
        self.assertEqual(store.list_quotes(1), [])
        with self.assertRaises(OSError):
            store.add_quote(1, user_id=1, nickname="A", text="x", added_by=1)
        self.assertEqual(store.DATA_FILE.read_text(encoding="utf-8"), '{"groups":false}')
        store.DATA_FILE.write_text('{"groups":{"1":{"next_id":1,"items":[{"id":4}]}}}', encoding="utf-8")
        store.reset_for_tests(store.DATA_FILE)
        quote = store.add_quote(1, user_id=1, nickname="A", text="x", added_by=1)["item"]
        self.assertEqual(quote["id"], 5)
        quote["text"] = "changed"
        self.assertEqual(store.get_quote(1, 5)["text"], "x")

    def tearDown(self) -> None:
        store.reset_for_tests(self._old)

    def test_clip_text_drops_commands_and_bare_urls(self) -> None:
        self.assertEqual(store.clip_text("  我不听我不听  "), "我不听我不听")
        self.assertEqual(store.clip_text("/语录加 哈哈"), "")
        self.assertEqual(store.clip_text("https://example.com/a"), "")
        self.assertEqual(len(store.clip_text("哈" * 300)), store.MAX_TEXT)

    def test_add_pick_search_and_duplicate(self) -> None:
        first = store.add_quote(
            101, user_id=1, nickname="小明", text="我不听我不听", added_by=2,
        )
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["item"]["id"], 1)
        again = store.add_quote(
            101, user_id=1, nickname="小明", text="我不听我不听", added_by=9,
        )
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(again["item"]["id"], 1)
        store.add_quote(101, user_id=3, nickname="小红", text="哈？这也太离谱了", added_by=2)
        self.assertEqual(store.pick_quote(202), None)
        hit = store.pick_quote(101, "离谱")
        self.assertIsNotNone(hit)
        self.assertIn("离谱", hit["text"])
        by_id = store.search_quotes(101, "#1")
        self.assertEqual(len(by_id), 1)
        self.assertEqual(by_id[0]["id"], 1)
        self.assertIn("语录 #1", store.format_quote(first["item"]))
        self.assertIn("小明", store.format_quote(first["item"]))
        only_hong = store.pick_quote(101, user_id=3)
        self.assertEqual(only_hong["text"], "哈？这也太离谱了")
        self.assertEqual(store.search_quotes(101, user_id=1)[0]["id"], 1)
        self.assertEqual(store.pick_quote(101, "离谱", user_id=1), None)

    def test_cap_drops_oldest(self) -> None:
        previous = store.MAX_PER_GROUP
        store.MAX_PER_GROUP = 2
        try:
            store.add_quote(7, user_id=1, nickname="a", text="一", added_by=1)
            store.add_quote(7, user_id=2, nickname="b", text="二", added_by=1)
            store.add_quote(7, user_id=3, nickname="c", text="三", added_by=1)
            items = store.list_quotes(7)
            self.assertEqual([it["text"] for it in items], ["二", "三"])
            self.assertEqual(items[-1]["id"], 3)
        finally:
            store.MAX_PER_GROUP = previous

    def test_delete_permission(self) -> None:
        added = store.add_quote(
            5, user_id=11, nickname="原作者", text="名场面", added_by=22,
        )["item"]
        self.assertTrue(store.can_delete(added, user_id=22, role="member"))
        self.assertTrue(store.can_delete(added, user_id=11, role="member"))
        self.assertTrue(store.can_delete(added, user_id=99, role="admin"))
        self.assertFalse(store.can_delete(added, user_id=99, role="member"))
        self.assertEqual(store.delete_quote(5, added["id"])["text"], "名场面")
        self.assertIsNone(store.get_quote(5, added["id"]))

    def test_extract_reply_and_parse_id(self) -> None:
        event = SimpleNamespace(reply=None)
        self.assertIsNone(store.extract_reply(event))
        message = SimpleNamespace(extract_plain_text=lambda: "  哈？这也太离谱了  ")
        sender = SimpleNamespace(user_id=8, card="花名", nickname="真名")
        event.reply = SimpleNamespace(message=message, sender=sender, message_id=77)
        payload = store.extract_reply(event)
        self.assertEqual(payload["text"], "哈？这也太离谱了")
        self.assertEqual(payload["nickname"], "花名")
        self.assertEqual(payload["user_id"], 8)
        self.assertEqual(payload["message_id"], 77)
        self.assertEqual(store.parse_quote_id("#12"), 12)
        self.assertIsNone(store.parse_quote_id("abc"))

    def test_usage_mentions_add(self) -> None:
        self.assertIn("/语录加", handlers.usage_add())
        self.assertIn("/语录删", handlers.usage_del())

    def test_extract_at_user_id(self) -> None:
        from nonebot.adapters.onebot.v11 import Message, MessageSegment

        empty = Message()
        self.assertIsNone(handlers.extract_at_user_id(empty))
        at = Message(MessageSegment.at(11) + " 离谱")
        self.assertEqual(handlers.extract_at_user_id(at), 11)
        everyone = Message(MessageSegment.at("all"))
        self.assertIsNone(handlers.extract_at_user_id(everyone))


if __name__ == "__main__":
    unittest.main()
