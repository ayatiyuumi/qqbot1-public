"""用独立的临时图库核对采集、待审、补标和人工改标的先后顺序。"""

import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, MessageSegment


def setUpModule():
    global cs
    folder = unittest.enterModuleContext(tempfile.TemporaryDirectory())
    db = Path(folder) / "ai_chat.db"
    unittest.enterModuleContext(patch.dict("os.environ", {"AI_CHAT_DB": str(db)}))
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init(_env_file=None)
        nonebot.get_driver().register_adapter(Adapter)
    from src.bot_core import sqlite_store
    unittest.enterModuleContext(patch.object(sqlite_store, "DEFAULT_DB", db))
    unittest.addModuleCleanup(sqlite_store.close_all)
    exists = Path.exists
    with (
        patch("src.command_registry._load_commands", return_value={}),
        patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)),
    ):
        from src.plugins.ai_chat import contextual_sticker as cs


IMAGE = b"\x89PNG\r\n\x1a\n" + b"X" * 80
DIGEST = hashlib.md5(IMAGE).hexdigest()
ANNOTATION = ("模型配文", ["疑惑"], "猫歪头", "啊")


class StickerIngestionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bank = Path(self.enterContext(tempfile.TemporaryDirectory())) / "bank"
        cs.reset_for_tests(bank_dir=self.bank)
        self.addCleanup(cs._db.close_all)
        cs._load_index()
        self.enterContext(patch.multiple(cs.config, VISION_ENABLED=True, STICKER_COLLECT_ENABLED=True,
                                         STICKER_BANK_MAX=1, _env_setting=lambda key, default: default))
        self.get_image = self.enterContext(patch.object(cs.vision, "_get_image_bytes", return_value=IMAGE))
        self.judge = self.enterContext(patch.object(cs, "_judge_sticker", return_value=(True, "表情")))
        self.annotate = self.enterContext(patch.object(cs, "_annotate_bytes", return_value=ANNOTATION))
        self.embed = self.enterContext(patch.object(cs, "_schedule_embed"))
        self.enterContext(patch.object(cs, "_forget_embed"))

    def seed(self, **fields):
        item = {
            "id": "old", "hash": "old", "filename": "old.png", "created_at": "2000-01-01",
            "scene": "赞同", "caption": "猫点头", "text": "好", "tags": ["肯定"],
            **fields,
        }
        (cs._IMAGES_DIR / item["filename"]).write_bytes(IMAGE)
        cs._items().append(item)
        cs._save_index()
        return item

    def reload(self, item_id):
        # 重新从 SQLite 读回，防止只验证到修改后的内存对象。
        cs.reset_for_tests(bank_dir=self.bank)
        return cs._find_by_id(item_id)

    async def ingest(self):
        event = GroupMessageEvent.model_construct(group_id=321, user_id=123)
        await cs._ingest_segment(object(), event, MessageSegment.image("fixture.png"))

    async def test_pending_image_never_displaces_approved_image_at_capacity(self):
        self.seed()
        started, release = asyncio.Event(), asyncio.Event()
        tasks = []

        async def judge(data):
            tasks.append(asyncio.current_task())
            started.set()
            await release.wait()
            return True, "表情"

        self.judge.side_effect = judge
        async with asyncio.timeout(2):
            await self.ingest()
            try:
                await started.wait()
                self.assertTrue(cs._find_by_id(DIGEST)["pending"])
                self.assertEqual([row["id"] for row in cs.sticker_tool_catalog()], ["old"])
                await self.ingest()
            finally:
                release.set()
                await asyncio.gather(*tasks)
        self.judge.assert_awaited_once_with(IMAGE)
        self.annotate.assert_awaited_once_with(IMAGE)
        new = self.reload(DIGEST)
        self.assertFalse(new.get("pending"))
        self.assertTrue(new["disabled"] and new["awaiting_review"])
        self.assertEqual((new["source_group"], new["source_user"]), (321, 123))
        self.assertEqual([row["id"] for row in cs.sticker_tool_catalog()], ["old"])
        self.assertFalse(cs._find_by_id("old").get("soft_deleted"))

    async def test_concurrent_downloads_only_schedule_one_review(self):
        both_started = asyncio.Event()

        async def download(bot, seg):
            self.assertFalse(cs._index_lock.locked())
            if self.get_image.await_count == 2:
                both_started.set()
            await both_started.wait()
            return IMAGE

        self.get_image.side_effect = download
        with patch.object(cs, "_finish_ingest") as finish:
            async with asyncio.timeout(2):
                await asyncio.gather(self.ingest(), self.ingest())
                await asyncio.sleep(0)
            finish.assert_awaited_once_with(DIGEST, IMAGE)
        self.assertEqual([item["id"] for item in cs._items()], [DIGEST])

    async def test_failed_library_read_prevents_import_and_preserves_usage(self):
        self.seed()
        cs._record_usage("old", "g1", "2026-12-01")
        cs.reset_for_tests(bank_dir=self.bank)
        with (
            patch.object(cs.sticker_storage, "load_items", side_effect=OSError("busy")),
            patch.object(cs, "_finish_ingest") as finish,
        ):
            await self.ingest()
            await asyncio.sleep(0)
        self.assertEqual([item["id"] for item in cs._items()], ["old"])
        self.assertEqual(cs.sticker_usage_stats()["old"]["use_count"], 1)
        self.assertEqual([p.name for p in cs._IMAGES_DIR.iterdir()], ["old.png"])
        finish.assert_not_awaited()

    async def test_review_bounds_file_reads_and_cancels_both_workers(self):
        for i in range(6):
            self.seed(id=str(i), hash=str(i), filename=f"{i}.png")
        entered = asyncio.Event()
        waiting = asyncio.Event()
        running = set()
        reads = []
        original = Path.read_bytes

        def read_file(path):
            if path.suffix == ".png":
                reads.append(path.name)
            return original(path)

        async def judge(data):
            current = asyncio.current_task()
            running.add(current)
            if len(running) == 2:
                entered.set()
            try:
                await waiting.wait()
            finally:
                running.discard(current)

        self.judge.side_effect = judge
        with patch.object(Path, "read_bytes", read_file), patch.object(cs, "_remember_verdict") as remember:
            task = asyncio.create_task(cs.review_existing_stickers())
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(len(reads), 2)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertFalse(running)
            remember.assert_not_called()

    async def test_review_retries_uncertain_and_preserves_file(self):
        self.seed()
        self.judge.return_value = (None, "")
        with patch.object(cs.asyncio, "sleep") as sleep, patch.object(cs, "_remember_verdict") as remember:
            summary = await cs.review_existing_stickers()
        self.assertEqual((summary["checked"], summary["uncertain"]), (1, 1))
        self.assertEqual(self.judge.await_count, 3)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [1.5, 3.0])
        remember.assert_not_called()
        self.assertTrue((cs._IMAGES_DIR / "old.png").is_file())

    async def test_existing_review_cannot_reject_a_manually_updated_sticker(self):
        self.seed()

        async def judge(data):
            cs.correct_sticker("old", {"scene": "人工确认"})
            return False, "过时的判定"

        self.judge.side_effect = judge
        result = await cs.review_existing_stickers()
        self.assertEqual((result["dropped"], result["uncertain"]), (0, 1))
        self.assertEqual(self.reload("old")["scene"], "人工确认")
        self.assertNotIn("old", cs._load_verdicts())
        self.assertTrue((cs._IMAGES_DIR / "old.png").is_file())

    async def test_replaced_record_with_same_fields_ignores_old_result(self):
        old = self.seed()

        async def annotate(data):
            cs._items()[0] = dict(old)
            return ANNOTATION

        self.annotate.side_effect = annotate
        row = await cs.backfill_one("old")
        self.assertEqual(row["caption"], "猫点头")
        self.assertEqual(self.reload("old")["caption"], "猫点头")
        self.embed.assert_not_called()

    async def test_backfill_can_start_again_for_a_later_pending_image(self):
        self.seed(caption="", text="")
        cs._ensure_backfill()
        first = cs._backfill_task
        cs._ensure_backfill()
        self.assertIs(cs._backfill_task, first)
        await asyncio.wait_for(first, timeout=2)
        self.seed(id="later", hash="later", filename="later.png", pending=True, disabled=True, annotate_tries=1)
        cs._ensure_backfill()
        self.assertIsNot(cs._backfill_task, first)
        await asyncio.wait_for(cs._backfill_task, timeout=2)
        self.judge.assert_awaited_once_with(IMAGE)
        self.assertTrue(self.reload("later")["awaiting_review"])

    async def test_pending_edit_during_judgment_is_not_retried_in_same_batch(self):
        self.seed(pending=True, disabled=True)

        async def judge(data):
            cs.correct_sticker("old", {"caption": "人工修改"})
            return False, "过时的审核"

        self.judge.side_effect = judge
        await asyncio.wait_for(cs._backfill_annotations(), timeout=2)
        self.judge.assert_awaited_once_with(IMAGE)
        self.assertEqual(self.reload("old")["caption"], "人工修改")

    async def test_vision_disabled_never_schedules_automatic_retry(self):
        self.seed(pending=True, disabled=True, annotate_tries=2)
        with patch.object(cs.config, "VISION_ENABLED", False):
            cs._ensure_backfill()
            cs._ensure_stance_rewrite()
        self.assertIsNone(cs._backfill_task)
        self.assertFalse(cs._stance_rewrite_started)
        self.assertEqual(self.reload("old")["annotate_tries"], 2)

    async def test_unknown_verdict_retries_without_caching_a_rejection(self):
        self.seed(pending=True, disabled=True)
        self.judge.return_value = (None, "暂时不能判断")
        for count in (1, 2):
            await cs._finish_ingest("old", IMAGE)
            item = self.reload("old")
            self.assertTrue(item["pending"])
            self.assertEqual(item["annotate_tries"], count)
        await cs._finish_ingest("old", IMAGE)
        self.assertIsNone(self.reload("old"))
        self.assertNotIn("old", cs._load_verdicts())
        self.annotate.assert_not_awaited()
        self.embed.assert_not_called()

    async def test_comic_rejected_after_initial_approval_is_not_collected_again(self):
        self.seed(id=DIGEST, hash=DIGEST, pending=True)
        self.annotate.return_value = ("场景", ["漫画分镜"], "多人对话", "第一格")
        await cs._finish_ingest(DIGEST, IMAGE)
        self.assertIsNone(self.reload(DIGEST))
        self.assertIs(cs._load_verdicts()[DIGEST], False)
        await self.ingest()
        self.assertEqual(cs._items(), [])
        self.judge.assert_awaited_once()
        self.embed.assert_not_called()

    async def test_invalid_image_sizes_are_not_saved_or_annotated(self):
        for data in (b"", b"x" * 63, b"x" * 1_500_001):
            self.get_image.return_value = data
            await self.ingest()
        self.assertEqual(cs._items(), [])
        self.assertEqual(list(cs._IMAGES_DIR.iterdir()), [])
        self.judge.assert_not_awaited()
        self.annotate.assert_not_awaited()

    async def check_manual_correction(self, operation):
        self.seed(caption="", text="", scene="适合聊天时", disabled=True, awaiting_review=True)
        manual = {"scene": "收到啦", "caption": "人工确认猫在点头", "text": "好的", "tags": ["赞同"]}

        async def annotate(data):
            # 识图尚未返回时，管理员已在审核页保存了新标注。
            cs.correct_sticker("old", manual)
            return ANNOTATION

        self.annotate.side_effect = annotate
        async with asyncio.timeout(2):
            row = await operation()
        self.annotate.assert_awaited_once()
        item = self.reload("old")
        self.assertTrue(item["disabled"] and item["awaiting_review"])
        self.assertEqual({key: item[key] for key in manual}, manual)
        self.embed.assert_called_once()
        return row

    async def test_single_backfill_returns_the_newer_manual_annotation(self):
        row = await self.check_manual_correction(lambda: cs.backfill_one("old"))
        self.assertEqual(row, cs.sticker_record(cs._find_by_id("old")))

    async def test_idle_backfill_keeps_newer_manual_annotation(self):
        await self.check_manual_correction(cs._backfill_annotations)

    async def test_stance_rewrite_keeps_newer_manual_annotation(self):
        await self.check_manual_correction(cs._rewrite_legacy_stances)

    async def test_cancelled_backfill_releases_batch_for_retry(self):
        self.seed()
        self.annotate.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await cs.backfill_batch(ids=["old"])
        self.assertEqual(cs._find_by_id("old")["caption"], "猫点头")
        self.embed.assert_not_called()
        self.annotate.side_effect = None
        result = await cs.backfill_batch(ids=["old", "old"])
        self.assertFalse(result["busy"])
        self.assertEqual([row["caption"] for row in result["items"]], ["猫歪头"])
