"""图库索引与搜索隔离测试。只写临时目录，模型、向量和 QQ 都用模拟调用。"""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.image_store import config, describer, embeddings, handlers, indexing, meme, search, storage


def record(cid, user="1", scope="private:1", **fields):
    return dict(id=cid, scope=scope, saved_by=user, saved_at=cid, keywords=["猫"], filename=cid, **fields)


class IndexTests(unittest.IsolatedAsyncioTestCase):
    def test_text_and_semantic_lists_keep_their_own_preview_and_page_limit(self):
        first = record("x", ocr_text="首行\n内容不要泄漏", tags=list("甲乙丙丁戊己"), description="图" * 41)
        with patch.object(config, "MAX_SEARCH_RESULTS", 1):
            rows = [first, record("y")]
            self.assertEqual(handlers._result_lines(rows, semantic=False), [
                "1. [x] 猫　|　首行", "…还有 1 张，请用更具体的关键词",
            ])
            self.assertEqual(handlers._result_lines(rows, semantic=True), [
                "1. [x] 猫 | 标签：甲、乙、丙、丁、戊 | 描述：" + "图" * 40 + "…",
                "…还有 1 张，请用更具体的描述",
            ])

    async def test_each_list_command_preserves_mine_filter_and_search_mode(self):
        for command, expected in ((handlers.handle_l, "_search"), (handlers.handle_f, "_search_fuzzy")):
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
            with (
                patch.object(storage, "_scope_of", return_value="group:7"),
                patch.object(storage, expected, return_value=[]) as find,
                patch.object(handlers, "cute_reply", side_effect=lambda text, kind: text),
                self.assertRaises(FinishedException),
            ):
                await command(SimpleNamespace(user_id=2), matcher, Message("猫 -me"))
            find.assert_called_once_with(["猫"], "group:7", only_mine=True, user_id="2")
            self.assertIn("只看我存的", matcher.finish.await_args.args[0])

    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(config, "IMAGES_DIR", folder))
        self.enterContext(patch.object(config, "INDEX_FILE", folder / "index.json"))
        self.rows = [record("a"), record("b"), record("c", user="2"), record("d", scope="group:1")]
        self.enterContext(patch.object(storage, "_index", {"records": self.rows}))
        for row in self.rows:
            (folder / row["filename"]).write_bytes(b"fake-image")
        self.enterContext(patch.object(describer, "preprocess_image", return_value=(b"prepared", "image/png")))
        self.describe = self.enterContext(patch.object(describer, "describe_image", AsyncMock()))
        self.describe.return_value = {"description": "测试", "tags": ["样本"]}
        self.enterContext(patch.object(embeddings, "configured", return_value=True))

    def test_failed_load_keeps_index_intact_until_successful_reload(self):
        self.enterContext(patch.object(storage, "_collection", storage.JsonCollection("records", list)))
        for raw in ('{"records":', '{"records":{}}', '[]'):
            with self.subTest(raw=raw):
                config.INDEX_FILE.write_text(raw, encoding="utf-8")
                storage._load_index()
                with self.assertRaises(OSError):
                    storage._save_index({"records": []})
                self.assertEqual(config.INDEX_FILE.read_text(encoding="utf-8"), raw)
                self.assertIs(storage._index["records"], self.rows)
        config.INDEX_FILE.write_text('{"records":[]}', encoding="utf-8")
        storage._load_index()
        storage._save_index({"records": self.rows})
        self.assertIs(storage._index["records"], self.rows)

    async def test_malformed_recent_count_never_starts_model_work(self):
        for text in ("最近0", "最近-2", "最近abc", "最近1多余文字", "最近" + "1" * 5000):
            matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
            with self.subTest(text=text[:20]), self.assertRaises(FinishedException):
                await handlers.handle_index_img(None, SimpleNamespace(user_id=1), matcher, Message(text))
            self.assertIn("用法", str(matcher.finish.await_args.args[0]))
        self.describe.assert_not_awaited()

    async def test_copied_id_and_batch_duplicates(self):
        self.assertEqual(indexing.description_targets("private:1", "[A] a 【b】"), self.rows[:2])
        self.rows[0]["tags"] = ["猫"]
        self.assertEqual(await indexing.vector_targets("private:1", "[A] a #A"), self.rows[:1])
        self.assertIsNone(storage._find_by_id("[d]", "private:1"))
        with patch.object(handlers, "_send_record", AsyncMock()) as send:
            matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
            await handlers.handle_get(None, SimpleNamespace(user_id=1), matcher, Message("[A]"))
            self.assertIs(send.await_args.args[-1], self.rows[0])

    async def test_unreadable_image_is_not_acknowledged_or_sent_to_ocr(self):
        for data in (b"", b"<html>image expired</html>", b"\x89PNG\r\n\x1a\n"):
            with self.subTest(data=data), patch.object(storage, "_get_image_bytes", AsyncMock(return_value=data)), \
                    patch.object(handlers.ocr, "_ocr_image", AsyncMock(return_value=("", "none"))) as ocr:
                result = await handlers._save_one(None, None, "private:1", "1", "猫", ["猫"])
                self.assertNotIn("已保存", result)
                ocr.assert_not_awaited()
        self.assertEqual(len(storage._index["records"]), 4)

    async def test_invalid_legacy_record_does_not_block_search_or_lookup(self):
        invalid = [None, {"scope": "private:1", "id": "broken", "keywords": [0]}]
        with patch.object(storage, "_index", {"records": [*invalid, *self.rows]}):
            self.assertIs(storage._find_by_id("b", "private:1"), self.rows[1])
            self.assertEqual(len(storage._search(["猫"], "private:1")), 3)
            self.assertIsInstance(storage._new_id(), str)

    async def test_remove_only_one_of_two_records_sharing_a_file(self):
        self.rows[1]["filename"] = self.rows[0]["filename"]
        matcher = SimpleNamespace(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(embeddings, "configured", return_value=False), \
                patch.object(embeddings, "delete", AsyncMock()) as remove, self.assertRaises(FinishedException):
            await handlers.handle_del(SimpleNamespace(user_id=1), matcher, Message("[a]"))
        remove.assert_awaited_once_with(scope="private:1", item_id="a")
        self.assertIsNone(storage._find_by_id("a", "private:1"))
        self.assertIsNotNone(storage._find_by_id("b", "private:1"))
        self.assertTrue((config.IMAGES_DIR / "a").is_file())

    async def test_long_list_is_split_without_losing_search_results(self):
        for i in range(20):
            self.rows.append(record(f"r{i}", ocr_text="猫", text="猫"))
            self.rows[-1]["keywords"] = ["猫" * 180]
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with self.assertRaises(FinishedException):
            await handlers.handle_l(SimpleNamespace(user_id=1), matcher, Message("猫"))
        pages = [str(call.args[0]) for call in [*matcher.send.await_args_list, matcher.finish.await_args]]
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(page) <= 2200 for page in pages))
        self.assertIn("/get", pages[-1])

    def test_scope_recent_discard_existing_and_limit(self):
        self.rows[1]["tags"] = ["有标签"]
        self.assertEqual(indexing.description_targets("private:1", "最近"), [self.rows[2], self.rows[0]])
        self.assertEqual(indexing.description_targets("private:1", "最近1"), [self.rows[2]])
        with self.assertRaises(LookupError):
            indexing.description_targets("private:1", "A D")
        self.rows.extend(record(str(i)) for i in range(50))
        self.assertEqual(len(indexing.description_targets("private:1", "最近99")), 20)

    async def test_failed_save_does_not_publish_any_descriptions_or_vectors(self):
        with patch.object(storage, "atomic_write_json", side_effect=OSError("full")), \
                patch.object(embeddings, "index_record", AsyncMock()) as index:
            matcher = Mock(send=AsyncMock())
            with self.assertRaises(OSError):
                await handlers.handle_index_img(None, SimpleNamespace(user_id=1), matcher, Message("a b"))
        self.assertEqual(self.describe.await_count, 2)
        self.assertFalse(any(indexing.described(row) for row in self.rows))
        index.assert_not_awaited()

    async def test_cancelled_batch_does_not_publish_partial_state(self):
        self.describe.side_effect = [{"description": "仅候选"}, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await indexing.describe_batch(self.rows[:2])
        self.assertNotIn("description", self.rows[0])
        self.assertFalse(config.INDEX_FILE.exists())

    async def test_deleted_replaced_or_already_described_records_are_not_overwritten(self):
        old = self.rows[0]
        for replacement in (None, record("a"), dict(old, description="已有描述")):
            with self.subTest(replacement=replacement):
                storage._index = {"records": [old]}

                async def changed(*args):
                    storage._index = {"records": [replacement] if replacement else []}
                    return {"description": "旧结果"}

                self.describe.side_effect = changed
                self.assertEqual(await indexing.describe_batch([old]), ([], 0))
                self.assertEqual(storage._index["records"], [replacement] if replacement else [])
                self.assertFalse(config.INDEX_FILE.exists())

    async def test_batch_merges_concurrent_append_once_and_deduplicates_ids(self):
        async def describe(*args):
            storage._index = {"records": [*self.rows, record("e")]}
            return {"description": "新描述"}

        self.describe.side_effect = describe
        with patch.object(storage, "atomic_write_json", wraps=storage.atomic_write_json) as write:
            saved, failures = await indexing.describe_batch([self.rows[0], self.rows[0]])
            write.assert_called_once()
        self.describe.assert_awaited_once()
        self.assertEqual((len(saved), failures), (1, 0))
        self.assertIs(storage._find_by_id("a", "private:1"), saved[0])
        self.assertEqual(len(storage._index["records"]), 5)
        self.assertEqual(json.loads(config.INDEX_FILE.read_text(encoding="utf-8")), storage._index)

    async def test_vectors_for_batch_use_visible_descriptions_and_one_graph_rebuild(self):
        matcher = Mock(finish=AsyncMock(side_effect=FinishedException), send=AsyncMock())
        with patch.object(embeddings, "index_record", AsyncMock(side_effect=[True, OSError("offline")])) as index, \
                patch.object(handlers, "_rebuild_graph_note", AsyncMock(return_value="完成")) as graph:
            await handlers.handle_index_img(None, SimpleNamespace(user_id=1), matcher, Message("a b"))
        self.assertEqual(index.await_count, 2)
        graph.assert_awaited_once_with("private:1")
        self.assertIn("成功 2 张，失败 0 张", str(matcher.send.await_args))
        self.assertIn("向量索引：成功 1 张，失败 1 张", str(matcher.send.await_args))

    async def test_vector_wait_skips_stale_record(self):
        self.rows[0]["description"] = "有描述"

        async def embed(text):
            storage._index = {"records": [record("a")]}
            return [1.0, 0.0]

        with patch.object(embeddings, "embed_text", side_effect=embed), \
                patch.object(embeddings, "model_id", return_value="offline"), \
                patch.object(embeddings, "_store") as store:
            self.assertEqual(await indexing.index_vectors(self.rows[:1]), (0, 0))
        store.assert_not_called()

    async def test_vector_targets_honor_scope_and_existing_index(self):
        for row in self.rows:
            row["tags"] = ["已有"]
        with patch.object(embeddings, "is_indexed", AsyncMock(side_effect=[True, False])) as check:
            self.assertEqual(await indexing.vector_targets("private:1", "最近1"), [self.rows[1]])
            self.assertEqual(check.await_count, 2)
        with self.assertRaises(ValueError):
            await indexing.vector_targets("private:1", "最近0")
        with self.assertRaises(LookupError):
            await indexing.vector_targets("private:1", "a d")

    async def test_search_rechecks_scope_owner_and_deletion_after_wait(self):
        async def remote(*args, **kwargs):
            storage._index = {"records": self.rows[1:]}
            return [("d", 1.0), ("a", 0.9), ("c", 0.8), ("b", 0.7)]

        with patch.object(embeddings, "count", AsyncMock(return_value=3)), \
                patch.object(embeddings, "search", AsyncMock(side_effect=remote)) as vector_search:
            matches, note = await search.semantic_matches("private:1", ["猫"], only_mine=True, user_id="1")
        self.assertEqual(matches, [self.rows[1]])
        self.assertEqual(note, "")
        vector_search.assert_awaited_once_with("private:1", "猫", owner="1")

    async def test_failed_vector_falls_back_to_visible_text(self):
        with patch.object(embeddings, "count", AsyncMock(side_effect=RuntimeError("offline"))):
            matches, note = await search.semantic_matches("private:1", ["猫"], only_mine=True, user_id="1")
        self.assertEqual([rec["id"] for rec in matches], ["b", "a"])
        self.assertIn("文字匹配", note)

    def test_caption_options_do_not_strip_words_or_overflow(self):
        self.assertEqual(meme.parse_options("keep-top -top -s20")[0], "keep-top")
        self.assertEqual(meme.parse_options("test-s30")[0], "test-s30")
        self.assertEqual(meme.parse_options("图 -s" + "9" * 5000)[2], meme.MAX_FONT_SIZE)

    def test_caption_options_preserve_other_words_and_clip_font_size(self):
        self.assertEqual(meme.parse_options("猫 -top -s999 -黑"), ("猫", "top", meme.MAX_FONT_SIZE, (0, 0, 0)))
        self.assertEqual(meme.parse_options("猫 -s1")[2], meme.MIN_FONT_SIZE)
