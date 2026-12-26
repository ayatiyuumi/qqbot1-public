"""图库模糊检索和空 /r 只读内存索引，不写盘、不发图。"""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Message

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None, driver="~fastapi+~httpx", command_start={"/"}, superusers=set())

from src.plugins.image_store import handlers, storage


def _rec(cid, keywords, scope="group:1", **extra):
    item = {"id": cid, "keywords": keywords, "scope": scope, "filename": "x.png", "saved_at": cid}
    item.update(extra)
    return item


class FuzzySearchTests(unittest.TestCase):
    def setUp(self):
        self.saved = storage._index
        storage._index = {"records": [
            _rec("tight", ["不想听你讲道理"]),
            _rec("typo", ["表情包"]),
            _rec("other", ["苹果"]),
            _rec("mine", ["猫"], saved_by="7"),
            _rec("elsewhere", ["不想听你讲道理"], scope="group:2"),
        ]}

    def tearDown(self):
        storage._index = self.saved

    def test_exact_search_misses_a_skipped_phrase(self):
        self.assertEqual(storage._search(["不讲道理"], "group:1"), [])

    def test_fuzzy_search_allows_characters_in_order_and_a_small_typo(self):
        fuzzy = storage._search_fuzzy(["不讲道理"], "group:1")
        self.assertEqual([item["id"] for item in fuzzy], ["tight"])
        typo = storage._search_fuzzy(["表清包"], "group:1")
        self.assertEqual([item["id"] for item in typo], ["typo"])

    def test_fuzzy_search_stays_inside_the_current_scope_and_can_filter_mine(self):
        self.assertEqual(storage._search_fuzzy(["不讲道理"], "group:2")[0]["id"], "elsewhere")
        mine = storage._search_fuzzy(["猫"], "group:1", only_mine=True, user_id="7")
        self.assertEqual([item["id"] for item in mine], ["mine"])

    def test_fuzzy_score_keeps_threshold_and_does_not_change_saved_records(self):
        # 三个匹配字、两段合计十个字，刚好达到 0.6，不能提前排除。
        self.assertEqual(storage._piece_similarity("abc", "abcdefg"), 0.6)
        with patch.object(storage, "SequenceMatcher", side_effect=AssertionError("不需要比较")):
            self.assertEqual(storage._piece_similarity("abc", "abcdefgh"), 0.0)
            self.assertEqual(storage._piece_similarity("小猫", "狗狗"), 0.0)
        rows = [_rec("a", ["表情包"]), _rec("b", ["表情包"])]
        storage._index = {"records": rows}
        with patch.object(storage, "SequenceMatcher", wraps=storage.SequenceMatcher) as compare:
            result = storage._search_fuzzy(["表清包"], "group:1")
            self.assertEqual([row["id"] for row in result], ["b", "a"])
            self.assertEqual(compare.call_count, 1)
            storage._search_fuzzy(["表清包"], "group:1")
            self.assertEqual(compare.call_count, 2)
        self.assertTrue(all("_score" not in record for record in rows))

    def test_exact_and_ordered_matches_skip_splitting_and_missing_word_stops_search(self):
        storage._index = {"records": [_rec("a", ["不想听你讲道理"])]}
        with patch.object(storage, "_fuzzy_pieces", side_effect=AssertionError("不应拆词")):
            self.assertEqual(storage._search_fuzzy(["不想"], "group:1")[0]["_score"], 1.0)
            self.assertEqual(storage._search_fuzzy(["不讲道理"], "group:1")[0]["_score"], 4 / 7)
            self.assertEqual(storage._search_fuzzy(["狗", "表清包"], "group:1"), [])

    def test_bare_random_uses_every_picture_in_scope(self):
        found = storage._records_in_scope("group:1")
        self.assertEqual({item["id"] for item in found}, {"tight", "typo", "other", "mine"})


class FuzzyCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_runs_off_loop_and_removed_or_replaced_items_stay_hidden(self):
        records = [_rec(key, ["猫"], saved_by="7") for key in ("stay", "removed", "reused", "changed")]
        loop_thread = threading.get_ident()
        actual_search = storage._search_fuzzy

        def search(*args, **kwargs):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            rows = actual_search(*args, **kwargs)
            storage._index = {"records": [
                records[0],
                _rec("removed", ["猫"], scope="group:2", saved_by="7"),
                _rec("reused", ["猫"], saved_by="8"),
                _rec("changed", ["猫"], saved_by="7", ocr_text="已更新"),
            ]}
            return rows

        with (
            patch.object(storage, "_index", {"records": records}),
            patch.object(storage, "_scope_of", return_value="group:1"),
            patch.object(storage, "_search_fuzzy", side_effect=search),
            patch.object(handlers, "_finish_text", new_callable=AsyncMock) as finish,
            patch.object(handlers, "cute_reply", side_effect=lambda text, kind: text),
        ):
            await handlers.handle_f(SimpleNamespace(user_id=7), object(), Message("猫 -me"))
        text = finish.await_args.args[1]
        self.assertIn("[stay]", text)
        self.assertNotIn("[removed]", text)
        self.assertNotIn("[reused]", text)
        self.assertNotIn("[changed]", text)


class RandomCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.saved = storage._index
        storage._index = {"records": [
            _rec("a", ["猫"]),
            _rec("b", ["狗"]),
        ]}

    def tearDown(self):
        storage._index = self.saved

    async def test_r_without_keyword_picks_any_record(self):
        event = SimpleNamespace(user_id=3, group_id=1)
        matcher = SimpleNamespace(finish=AsyncMock())
        with patch.object(storage, "_scope_of", return_value="group:1"), \
             patch.object(handlers, "_send_record", new_callable=AsyncMock) as send, \
             patch.object(handlers.random, "choice", side_effect=lambda items: items[0]):
            await handlers.handle_r(SimpleNamespace(), event, matcher, Message(""))
        send.assert_awaited()
        self.assertEqual(send.await_args.args[3]["id"], "a")
        matcher.finish.assert_not_awaited()
