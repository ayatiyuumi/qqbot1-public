"""用合成图库检查选图顺序、近期去重、轮换范围和向量缺失时的回退。"""

import asyncio
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter


def setUpModule():
    global config, stickers, sticker_embed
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
    with patch.object(Path, "exists", lambda p: p.name not in {"models.json", "chat_history.json"} and exists(p)):
        from src.plugins.ai_chat import config, contextual_sticker as stickers, sticker_embed


class StickerRankingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bank = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.images = bank / "images"
        self.images.mkdir()
        self.items = []
        self.recent = []
        self.enterContext(patch.multiple(
            stickers, _BANK_DIR=bank, _IMAGES_DIR=self.images, _INDEX_FILE=bank / "index.json",
            _DB_FILE=bank / "stickers.db", _index={"items": self.items}, _index_loaded=True,
            _recent_ids=self.recent,
        ))
        self.enterContext(patch.multiple(
            config, _env_setting=lambda *args: "", STICKER_MATCH_MIN_SCORE=1.0,
            STICKER_EMBED_WEIGHT=2.0, STICKER_CHOOSE_TOP=4, STICKER_CHOOSE_BAND=0.75,
        ))

    def add(self, sid, name, *, exists=True, **fields):
        filename = f"{sid}.png"
        if exists:
            (self.images / filename).write_bytes(b"fixture")
        self.items.append({"id": sid, "name": name, "filename": filename, "caption": "表情", **fields})

    def test_exact_name_precedes_ocr_vectors_and_recent_filter(self):
        self.add("ocr", "小狗", text="橘猫")
        self.add("named", "橘猫")
        self.recent.append("named")
        picked = stickers.choose_sticker("来张「橘 猫！」", embed_scores={"ocr": 1.0})
        self.assertEqual(picked["id"], "named")

    def test_out_of_range_band_never_draws_from_an_empty_pool(self):
        self.add("one", "猫")
        self.add("two", "狗")
        with patch.object(config, "STICKER_CHOOSE_BAND", 1.5):
            chosen = stickers.choose_sticker("查询", embed_scores={"one": 1.0, "two": 0.55})
        self.assertEqual(chosen["id"], "one")

    async def test_failed_wording_model_does_not_replace_the_chat_reply(self):
        from src.plugins.ai_chat import llm

        failed = llm.ModelReply("无法完成请求", failed=True)
        with patch.object(llm, "call_model", return_value=failed):
            fitted = await stickers._fit_wording({"api_key": "fixture"}, "快来看看", {"scene": "一起来吧"})
        self.assertIsNone(fitted)

    def test_ambiguous_name_defers_to_unique_ocr_even_if_recent(self):
        self.add("one", "摸鱼小猫")
        self.add("two", "摸鱼小狗")
        self.add("ocr", "上班", text="今天摸鱼了吗")
        self.recent.append("ocr")
        self.assertEqual(stickers.pick_sticker("摸鱼", embed_scores={"two": 1.0})["id"], "ocr")

    def test_duplicate_ocr_goes_to_scoring_and_recent_images_are_avoided(self):
        self.add("first", "黑猫", text="下班啦")
        self.add("second", "白狗", text="下班啦")
        self.add("third", "小熊", text="早上好")
        self.recent.append("first")
        self.assertEqual(stickers.pick_sticker("下班啦")["id"], "second")
        # 全部都在近期列表时恢复整组候选，同分沿用入库顺序。
        self.recent.extend(["second", "third"])
        self.assertEqual(stickers.pick_sticker("下班啦")["id"], "first")

    def test_ineligible_entries_neither_take_names_nor_appear_in_fallback(self):
        self.add("disabled", "微笑", disabled=True)
        self.add("pending", "微笑", pending=True)
        self.add("missing", "微笑", exists=False)
        self.add("empty", "微笑", caption="")
        self.assertIsNone(stickers.choose_sticker("微笑", fallback_any=True))
        self.add("ready", "微笑")
        catalog = stickers.sticker_tool_catalog()
        self.assertEqual([(row["id"], row["name"]) for row in catalog], [("ready", "微笑")])
        self.assertEqual(stickers.pick_sticker("微笑")["id"], "ready")

    def test_threshold_is_strict_and_negative_scores_do_not_penalize_fallback(self):
        self.add("first", "黑猫")
        self.add("second", "白狗")
        # 纯向量得分恰好为 2 × 0.5，未超过门槛 1。
        self.assertIsNone(stickers.pick_sticker("unrelated", embed_scores={"second": 0.5}))
        self.assertEqual(stickers.pick_sticker("unrelated", embed_scores={"second": 0.51})["id"], "second")
        picked = stickers.pick_sticker("unrelated", fallback_any=True, embed_scores={"first": -0.9})
        self.assertEqual(picked["id"], "first")

    def test_rotation_pool_respects_relative_band_then_top_count(self):
        scores = {"edge": 0.75, "best": 1.0, "below": 0.74, "close": 0.85}
        for sid, name in zip(scores, ("甲", "乙", "丙", "丁")):
            self.add(sid, name)
        for top, expected in ((4, ["best", "close", "edge"]), (2, ["best", "close"])):
            with self.subTest(top=top), patch.object(config, "STICKER_CHOOSE_TOP", top):
                rng = Mock(spec=random.Random)
                rng.choice.side_effect = lambda pool: pool[-1]
                picked = stickers.choose_sticker("unrelated", embed_scores=scores, rng=rng)
                self.assertEqual([item["id"] for item in rng.choice.call_args.args[0]], expected)
                self.assertEqual(picked["id"], expected[-1])

    async def test_empty_or_failed_embedding_keeps_text_match(self):
        self.add("sleep", "白狗", caption="赶紧睡觉")
        self.add("laugh", "蓝猫", caption="哈哈大笑")
        for selector in (stickers.pick_sticker_async, stickers.choose_sticker_async):
            with self.subTest(selector=selector.__name__), patch.object(
                sticker_embed, "search_scores", side_effect=[{}, RuntimeError("向量不可用")],
            ) as search:
                for _ in range(2):
                    picked = await selector("来张「大笑」")
                    self.assertEqual(picked["id"], "laugh")
                self.assertEqual(search.await_count, 2)
                search.assert_awaited_with("大笑")

    async def test_embedding_cancellation_stops_selection_including_fallback(self):
        self.add("one", "白狗")
        with (
            patch.object(sticker_embed, "search_scores", side_effect=asyncio.CancelledError),
            self.assertRaises(asyncio.CancelledError),
        ):
            await stickers.choose_sticker_async("unrelated", fallback_any=True)
