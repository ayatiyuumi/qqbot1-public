# -*- coding: utf-8 -*-
"""contextual_sticker：分词 / BM25 / 模型标记发送的轻量单测（不发 QQ、不调视觉）。"""

from __future__ import annotations

import asyncio
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import config, contextual_sticker as cs, handlers, vision


class ContextualStickerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        bank = Path(self._tmpdir.name) / "bank"
        cs.reset_for_tests(bank_dir=bank)
        config.STICKER_REPLY_ENABLED = True

    def tearDown(self) -> None:
        cs.reset_for_tests(bank_dir=Path(self._tmpdir.name) / "bank2")
        self._tmpdir.cleanup()

    def test_tokenize_chinese_bigrams(self) -> None:
        toks = cs.tokenize("哈哈哈笑死")
        self.assertIn("哈", toks)
        self.assertIn("哈哈", toks)
        self.assertIn("笑死", toks)

    def test_bm25_prefers_matching_scene(self) -> None:
        docs = [
            "被夸时得意地回一句 得意 开心",
            "社死想钻地缝 尴尬 害羞",
            "无语凝视 无语",
        ]
        scores = cs._bm25_scores("太厉害了给你点赞，得意一下", docs)
        self.assertEqual(scores[0], max(scores))
        self.assertGreater(scores[0], 0)

    def test_split_sticker_marker_at_suffix(self) -> None:
        text, query = cs.split_sticker_marker("哈？这也太离谱了\n[STICKER:无语]")
        self.assertEqual(text, "哈？这也太离谱了")
        self.assertEqual(query, "无语")

        none_cases = [
            "认真回答。[STICKER:none]",
            "认真回答。[STICKER:不发]",
            "认真回答。",
        ]
        for raw in none_cases:
            with self.subTest(raw=raw):
                body, mood = cs.split_sticker_marker(raw)
                self.assertIsNone(mood)
                self.assertTrue(body.startswith("认真回答"))

        mid = "格式示例：[STICKER:得意] 是一个字符串。"
        self.assertEqual(cs.split_sticker_marker(mid), (mid, None))

    def test_outbound_split_keeps_both_markers(self) -> None:
        text, face_id, query, search, thought, fetch, plugin = handlers._split_outbound_reply(
            "哈？这也太离谱了\n[STICKER:无语]\n[QQ_FACE:facepalm]"
        )
        self.assertEqual(text, "哈？这也太离谱了")
        self.assertEqual(face_id, "264")
        self.assertEqual(query, "无语")
        self.assertIsNone(search)
        self.assertIsNone(thought)
        self.assertIsNone(fetch)
        self.assertIsNone(plugin)

        text, face_id, query, search, thought, fetch, plugin = handlers._split_outbound_reply(
            "来了来了[QQ_FACE:laugh][STICKER:得意]"
        )
        self.assertEqual(text, "来了来了")
        self.assertEqual(face_id, "182")
        self.assertEqual(query, "得意")
        self.assertIsNone(search)
        self.assertIsNone(thought)
        self.assertIsNone(fetch)
        self.assertIsNone(plugin)

        text, face_id, query, search, thought, fetch, plugin = handlers._split_outbound_reply("[STICKER:得意]")
        self.assertEqual(text, "嗯，我在听。")
        self.assertIsNone(face_id)
        self.assertEqual(query, "得意")
        self.assertIsNone(search)
        self.assertIsNone(thought)
        self.assertIsNone(fetch)
        self.assertIsNone(plugin)

    def test_gate_skips_unrequested_not_topics(self) -> None:
        self.assertEqual(cs.should_skip_send("哈哈哈", None), "no_request")
        self.assertEqual(cs.should_skip_send("哈哈哈", ""), "no_request")
        self.assertIsNone(cs.should_skip_send("听说他考试没过心里难受", "安慰"))
        self.assertIsNone(cs.should_skip_send("哈哈哈这也太好笑了吧", "笑死"))

    def test_pick_requires_annotated_file(self) -> None:
        cs._load_index()
        cs._index["items"] = [
            {
                "id": "abc",
                "hash": "abc",
                "filename": "missing.png",
                "scene": "被夸时得意",
                "tags": ["得意"],
                "caption": "得意的脸",
                "text": "",
            }
        ]
        self.assertIsNone(cs.pick_sticker("太厉害了得意一下"))

        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / "abc.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._index["items"][0]["filename"] = "abc.png"
        picked = cs.pick_sticker("太厉害了得意一下给你点赞")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "abc")

        self.assertIsNone(cs.pick_sticker("完全无关的xyz检索词"))
        fallback = cs.pick_sticker("完全无关的xyz检索词", fallback_any=True)
        self.assertIsNotNone(fallback)
        self.assertEqual(fallback["id"], "abc")

        semantic = cs.pick_sticker(
            "完全无关的xyz检索词",
            embed_scores={"abc": 0.92},
        )
        self.assertIsNotNone(semantic)
        self.assertEqual(semantic["id"], "abc")

    def test_fallback_any_picks_highest_score(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        items = []
        for item_id, scene in (("abc", "被夸时得意"), ("zzz", "完全无关的别的场景")):
            (cs._IMAGES_DIR / f"{item_id}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            items.append(
                {
                    "id": item_id,
                    "hash": item_id,
                    "filename": f"{item_id}.png",
                    "scene": scene,
                    "tags": [scene[:2]],
                    "caption": scene,
                    "text": "",
                }
            )
        cs._index["items"] = items
        ranked = cs.pick_sticker(
            "完全无关的xyz检索词",
            fallback_any=True,
            embed_scores={"zzz": 0.08, "abc": 0.0},
        )
        self.assertIsNotNone(ranked)
        self.assertEqual(ranked["id"], "zzz")

    def test_collect_skips_share_and_captioned_photos(self) -> None:
        img = SimpleNamespace(type="image", data={})
        sticker = SimpleNamespace(type="image", data={"sub_type": 1})

        def fake(text: str, segs: list):
            event = SimpleNamespace()
            event.get_plaintext = lambda: text
            event.get_message = lambda: segs
            return event

        self.assertEqual(cs._message_is_sticker_candidate(fake("", [sticker])), [sticker])
        self.assertEqual(cs._message_is_sticker_candidate(fake("哈哈", [sticker])), [sticker])
        self.assertEqual(cs._message_is_sticker_candidate(fake("", [img])), [img])
        self.assertEqual(cs._message_is_sticker_candidate(fake("哈哈", [img])), [])
        self.assertEqual(cs._message_is_sticker_candidate(fake("https://b23.tv/x", [img])), [])
        self.assertEqual(cs._message_is_sticker_candidate(fake("分享了视频", [img])), [])
        self.assertEqual(cs._message_is_sticker_candidate(fake("来看", [img, img])), [])

    def test_instruction_mentions_real_send(self) -> None:
        text = cs.outbound_sticker_instruction()
        self.assertIn("[STICKER:", text)
        self.assertIn("发不了图", text)
        self.assertIn("来个图", text)
        self.assertIn("图上文字", text)
        self.assertIn("短名", text)

    def test_parse_json_annotation_keeps_ocr_and_caption(self) -> None:
        scene, tags, caption, ocr = cs._parse_annotation(
            '前言\n```json\n{"caption":"橘猫双手捂耳","text":"我不听我不听",'
            '"scene":"不想听对方讲道理时","tags":["拒绝","猫"]}\n```'
        )
        self.assertEqual(caption, "橘猫双手捂耳")
        self.assertEqual(ocr, "我不听我不听")
        self.assertEqual(scene, "不想听对方讲道理时")
        self.assertIn("拒绝", tags)
        self.assertTrue(any("我不听" in t or t == "猫" for t in tags))

        scene, tags, caption, ocr = cs._parse_annotation("被夸时得意地回一句|得意,开心")
        self.assertEqual(scene, "被夸时得意地回一句")
        self.assertEqual(tags, ["得意", "开心"])
        self.assertEqual(caption, "")
        self.assertEqual(ocr, "")

    def test_pick_matches_ocr_text_over_generic_mood(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for name, extra in (
            ("mood.png", {"scene": "听到离谱发言时无语", "tags": ["无语"], "caption": "人坐着发呆", "text": ""}),
            ("ocr.png", {"scene": "抬杠时拒绝听", "tags": ["拒绝"], "caption": "橘猫捂耳", "text": "我不听我不听"}),
        ):
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            item = {"id": name, "hash": name, "filename": name, **extra}
            cs._index["items"].append(item)
        picked = cs.pick_sticker("我不听")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "ocr.png")

        quoted = cs.pick_sticker("来张「我不听」")
        self.assertIsNotNone(quoted)
        self.assertEqual(quoted["id"], "ocr.png")

    def test_pick_mood_uses_semantic_channel(self) -> None:
        """气氛词走画面/场景，不因为另一张图有 OCR 就误伤。"""
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for name, extra in (
            (
                "mood.png",
                {
                    "scene": "听到离谱发言时无语凝视",
                    "tags": ["尴尬"],
                    "caption": "人坐着发呆",
                    "text": "",
                },
            ),
            (
                "ocr.png",
                {
                    "scene": "抬杠时拒绝听",
                    "tags": ["拒绝"],
                    "caption": "橘猫捂耳",
                    "text": "我不听我不听",
                },
            ),
        ):
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            cs._index["items"].append(
                {"id": name, "hash": name, "filename": name, **extra}
            )
        picked = cs.pick_sticker("无语")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "mood.png")

    def test_pick_exact_short_name(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for name, extra in (
            (
                "a.png",
                {
                    "name": "得意",
                    "scene": "被夸",
                    "tags": ["开心"],
                    "caption": "少年叉腰",
                    "text": "",
                },
            ),
            (
                "b.png",
                {
                    "name": "捂耳",
                    "scene": "被夸时也可以得意地回一句",
                    "tags": ["得意"],
                    "caption": "得意的笑",
                    "text": "",
                },
            ),
        ):
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            cs._index["items"].append(
                {"id": name, "hash": name, "filename": name, **extra}
            )
        picked = cs.pick_sticker("得意")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "a.png")

    def test_short_name_stable_when_recent_filtered(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        for name, extra in (
            (
                "first.png",
                {"scene": "拒绝", "tags": ["拒绝"], "caption": "第一张", "text": "我不听"},
            ),
            (
                "second.png",
                {"scene": "拒绝", "tags": ["拒绝"], "caption": "第二张", "text": "我不听"},
            ),
        ):
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            cs._index["items"].append(
                {"id": name, "hash": name, "filename": name, **extra}
            )
        named = cs._unique_names([it for it in cs._index["items"] if cs._sticker_ready(it)])
        self.assertEqual([name for name, _ in named], ["我不听", "我不听2"])
        cs._recent_ids.append("first.png")
        picked = cs.pick_sticker("我不听2")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "second.png")

    def test_parse_correction_fields(self) -> None:
        fields = cs.parse_sticker_correction(
            "短名 我不听 画面 橘猫捂耳 文字 我不听我不听 场景 抬杠时 标签 拒绝,捂耳"
        )
        self.assertEqual(fields["name"], "我不听")
        self.assertEqual(fields["caption"], "橘猫捂耳")
        self.assertEqual(fields["text"], "我不听我不听")
        self.assertEqual(fields["scene"], "抬杠时")
        self.assertEqual(fields["tags"], ["拒绝", "捂耳"])
        self.assertEqual(cs.parse_sticker_correction("我不听")["name"], "我不听")

    def _seed_sticker(self, name: str, extra: dict) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / name
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        item = {"id": name, "hash": name, "filename": name, **extra}
        cs._index["items"].append(item)
        return item

    def test_correct_and_disable_sticker(self) -> None:
        self._seed_sticker(
            "ocr.png",
            {
                "scene": "搞笑",
                "tags": ["搞笑"],
                "caption": "灭霸身份证",
                "text": "",
            },
        )
        updated = cs.correct_sticker(
            "ocr.png",
            {"name": "捂耳", "caption": "橘猫捂耳", "text": "我不听", "scene": "抬杠", "tags": ["拒绝"]},
        )
        self.assertIsNotNone(updated)
        self.assertEqual(updated["name"], "捂耳")
        self.assertEqual(updated["text"], "我不听")
        self.assertIn("捂耳", cs.sticker_catalog_block())
        cs.set_sticker_disabled("ocr.png", True)
        self.assertIsNone(cs.pick_sticker("捂耳"))
        self.assertNotIn("捂耳", cs.sticker_catalog_block())
        cs.set_sticker_disabled("ocr.png", False)
        picked = cs.pick_sticker("捂耳")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "ocr.png")

    def test_catalog_injected_with_short_names(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / "ocr.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._index["items"] = [
            {
                "id": "ocr.png",
                "hash": "ocr.png",
                "filename": "ocr.png",
                "scene": "不想听讲道理",
                "tags": ["拒绝"],
                "caption": "橘猫双手捂耳",
                "text": "我不听我不听",
            }
        ]
        block = cs.sticker_catalog_block()
        self.assertIn("我不听", block)
        self.assertIn("不想听讲道理", block)
        self.assertNotIn("橘猫双手捂耳", block)
        text = cs.outbound_sticker_instruction()
        self.assertIn("短名目录", text)
        self.assertIn("我不听", text)

    def test_catalog_order_ignores_last_used(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        items = []
        for name, created, used, stance in (
            ("old.png", "2020-01-01", "2026-11-05T00:00:00+00:00", "旧口气"),
            ("new.png", "2024-01-01", "", "新口气"),
        ):
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            items.append(
                {
                    "id": name,
                    "hash": name,
                    "filename": name,
                    "scene": stance,
                    "tags": ["标"],
                    "caption": "画面",
                    "text": "",
                    "created_at": created,
                    "last_used_at": used,
                }
            )
        cs._index["items"] = items
        block = cs.sticker_catalog_block()
        self.assertLess(block.index("新口气"), block.index("旧口气"))

    def test_catalog_respects_max(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        items = []
        for i in range(5):
            name = f"{i}.png"
            path = cs._IMAGES_DIR / name
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            items.append(
                {
                    "id": name,
                    "hash": name,
                    "filename": name,
                    "scene": f"场景{i}",
                    "tags": [f"标{i}"],
                    "caption": f"画面{i}",
                    "text": "",
                }
            )
        cs._index["items"] = items
        previous = config.STICKER_CATALOG_MAX
        try:
            config.STICKER_CATALOG_MAX = 2
            block = cs.sticker_catalog_block()
            self.assertEqual(block.count("· "), 2)
            self.assertIn("共 5 张", block)
        finally:
            config.STICKER_CATALOG_MAX = previous

    def test_preprocess_flattens_gif_first_frame(self) -> None:
        from io import BytesIO
        from PIL import Image

        buf = BytesIO()
        frames = [Image.new("RGB", (12, 12), color) for color in ("red", "blue")]
        frames[0].save(
            buf, format="GIF", save_all=True, append_images=frames[1:], duration=40, loop=0
        )
        data, mime = vision._preprocess_image(buf.getvalue())
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(data.startswith(b"\xff\xd8"))

    def test_infer_from_ask_or_claimed_send(self) -> None:
        self.assertIsNone(cs.infer_sticker_query("今天天气", "哈哈", None))
        self.assertEqual(cs.infer_sticker_query("来个图", "好嘛", None), cs._GENERIC_STICKER_QUERY)
        self.assertEqual(
            cs.infer_sticker_query("你好", "好嘛，那千花甩一张～", None),
            cs._GENERIC_STICKER_QUERY,
        )
        self.assertEqual(cs.infer_sticker_query("来个图", "好嘛", "得意"), "得意")
        self.assertEqual(cs.infer_sticker_query("来个「我不听」", "好嘛", None), "我不听")

    def test_is_incomplete_covers_old_format_and_placeholder(self) -> None:
        self.assertTrue(cs.is_incomplete({"scene": "无语凝视", "tags": ["无语"]}))
        self.assertTrue(cs.is_incomplete({"caption": "", "text": "", "scene": "", "tags": []}))
        self.assertTrue(cs.is_incomplete({
            "caption": "聊天表情", "text": "", "scene": "聊天表情", "tags": [],
        }))
        self.assertTrue(cs.is_incomplete({
            "caption": "", "text": "", "scene": "无语凝视", "tags": ["无语"],
        }))
        self.assertFalse(cs.is_incomplete({
            "caption": "橘猫捂耳", "text": "我不听", "scene": "抬杠", "tags": ["拒绝"],
        }))
        self.assertFalse(cs.is_incomplete({"caption": "橘猫捂耳", "text": "", "tags": []}))
        self.assertFalse(cs.is_incomplete("not-a-dict"))

    def test_needs_rich_annotation_skips_pending_and_capped_tries(self) -> None:
        blank = {"caption": "", "text": "", "scene": "", "tags": []}
        self.assertTrue(cs._needs_rich_annotation(blank))
        # 新图默认禁用待复核，仍然允许回填标注，方便人工筛。
        self.assertTrue(cs._needs_rich_annotation({**blank, "disabled": True, "awaiting_review": True}))
        self.assertFalse(cs._needs_rich_annotation({**blank, "soft_deleted": True}))
        self.assertFalse(cs._needs_rich_annotation({**blank, "pending": True}))
        self.assertFalse(cs._needs_rich_annotation({**blank, "annotate_tries": 3}))
        self.assertTrue(cs._needs_rich_annotation({**blank, "annotate_tries": 2}))

    def test_set_sticker_disabled_enable_clears_review_flags(self) -> None:
        self._seed_sticker(
            "abc.png",
            {"disabled": True, "soft_deleted": True, "awaiting_review": True, "caption": "橘猫捂耳", "text": "不听"},
        )
        updated = cs.set_sticker_disabled("abc.png", False)
        self.assertIsNotNone(updated)
        self.assertNotIn("disabled", updated)
        self.assertNotIn("soft_deleted", updated)
        self.assertNotIn("awaiting_review", updated)

    def test_not_sticker_style_reason_blocks_comic_pages(self) -> None:
        self.assertEqual(cs._not_sticker_style_reason(ocr="我不听", tags=["拒绝"], caption="橘猫捂耳"), "")
        self.assertEqual(
            cs._not_sticker_style_reason(
                ocr="短句",
                tags=["可爱"],
                caption="黑白漫画分镜中一人握拳",
                scene="打气",
            ),
            "漫画分镜或完整插画",
        )
        long_ocr = "你的父母把你卖给了我做新娘，我接受了，因为我知道如果我不接受他们也会换去跟别的神做交易。但是，我会尊重你的个人意志。拿上这张信用卡去过你想要的生活吧。"
        self.assertEqual(
            cs._not_sticker_style_reason(
                ocr=long_ocr,
                tags=["怪物", "女孩", "信用卡", "漫画"],
                caption="一个长角多臂的怪物蹲下把信用卡递给低头的女孩",
                scene="用夸张反差表达霸道宠溺或尊重对方选择时",
            ),
            "长对白插画",
        )
        # 长文梗图但不是漫画页，交给人工筛，不在入库时直接丢掉
        self.assertEqual(
            cs._not_sticker_style_reason(
                ocr="x" * 80,
                tags=["考试", "自嘲"],
                caption="一张试卷上写满答案",
                scene="考试前自嘲时",
            ),
            "",
        )

    def test_sticker_verdict_requires_explicit_boolean(self) -> None:
        self.assertIs(cs._sticker_verdict('{"sticker": true, "reason": "梗图"}'), True)
        self.assertIs(cs._sticker_verdict('{"sticker": false, "reason": "选举海报"}'), False)
        self.assertIs(cs._sticker_verdict('{"sticker": "true"}'), True)
        self.assertIs(cs._sticker_verdict('{"sticker": "false"}'), False)
        self.assertIsNone(cs._sticker_verdict('{"caption": "候选人海报"}'))
        self.assertIsNone(cs._sticker_verdict("这是一张表情包"))
        for invalid in ("null", '"unknown"', "0", "1", "[]", "{}"):
            with self.subTest(value=invalid):
                self.assertIsNone(cs._sticker_verdict('{"sticker": ' + invalid + '}'))

    def test_pending_sticker_is_not_sent(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / "wait.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._index["items"].append({
            "id": "wait.png",
            "hash": "wait.png",
            "filename": "wait.png",
            "pending": True,
            "scene": "抬杠时拒绝听",
            "tags": ["拒绝"],
            "caption": "橘猫捂耳",
            "text": "我不听我不听",
        })
        self.assertIsNone(cs.pick_sticker("我不听", fallback_any=True))

    def test_sticker_audit_stats_and_record_flags(self) -> None:
        ready = {
            "id": "ok",
            "name": "我不听",
            "caption": "橘猫捂耳",
            "text": "我不听",
            "scene": "抬杠",
            "tags": ["拒绝"],
            "filename": "missing.png",
        }
        blank = {
            "id": "blank",
            "caption": "",
            "text": "",
            "scene": "聊天表情",
            "tags": [],
            "disabled": True,
            "filename": "missing.png",
        }
        cs._index["items"] = [ready, blank]
        cs._index_loaded = True
        records = cs.list_sticker_records()
        self.assertEqual(len(records), 2)
        by_id = {row["id"]: row for row in records}
        self.assertFalse(by_id["ok"]["incomplete"])
        self.assertTrue(by_id["blank"]["incomplete"])
        self.assertTrue(by_id["blank"]["disabled"])
        self.assertFalse(by_id["ok"]["has_image"])
        self.assertEqual(
            cs.sticker_audit_stats(records),
            {"total": 2, "incomplete": 1, "disabled": 1},
        )

    def _seed_scored_pair(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        items = []
        for item_id, caption in (("strong", "少年叉腰"), ("close", "另一张笑脸"), ("weak", "无关风景")):
            (cs._IMAGES_DIR / f"{item_id}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            items.append({
                "id": item_id,
                "hash": item_id,
                "filename": f"{item_id}.png",
                "scene": "别的场景",
                "tags": ["图"],
                "caption": caption,
                "text": "",
            })
        cs._index["items"] = items

    def test_choose_rotates_among_close_matches(self) -> None:
        self._seed_scored_pair()
        scores = {"strong": 0.90, "close": 0.82, "weak": 0.05}
        picks = {
            cs.choose_sticker("zzzzmood", embed_scores=scores, rng=random.Random(seed))["id"]
            for seed in range(20)
        }
        self.assertEqual(picks, {"strong", "close"})

    def test_pick_still_takes_the_highest(self) -> None:
        self._seed_scored_pair()
        picked = cs.pick_sticker(
            "zzzzmood", embed_scores={"strong": 0.90, "close": 0.82, "weak": 0.05},
        )
        self.assertEqual(picked["id"], "strong")

    def test_choose_fallback_stays_on_the_highest(self) -> None:
        self._seed_scored_pair()
        picked = cs.choose_sticker(
            "zzzzmood",
            fallback_any=True,
            embed_scores={"strong": 0.01, "close": 0.02, "weak": 0.0},
            rng=random.Random(1),
        )
        self.assertEqual(picked["id"], "close")

    def test_choose_exact_name_does_not_rotate(self) -> None:
        self._seed_scored_pair()
        cs._index["items"][0]["name"] = "得意"
        picks = {
            cs.choose_sticker(
                "得意",
                embed_scores={"strong": 0.1, "close": 0.99},
                rng=random.Random(seed),
            )["id"]
            for seed in range(6)
        }
        self.assertEqual(picks, {"strong"})

    def test_accept_fitted_reply_keeps_small_edits_only(self) -> None:
        self.assertEqual(cs.accept_fitted_reply("太厉害了吧", "行吧，就这点出息"), "行吧，就这点出息")
        self.assertEqual(cs.accept_fitted_reply("太厉害了吧", "「行吧，就这点出息」"), "行吧，就这点出息")
        self.assertIsNone(cs.accept_fitted_reply("太厉害了吧", ""))
        self.assertIsNone(cs.accept_fitted_reply("太厉害了吧", "我发不了图，你自己看"))
        self.assertIsNone(cs.accept_fitted_reply("太厉害了吧", "太厉害了吧" + "啊" * 80))
        self.assertEqual(
            cs.accept_fitted_reply("太厉害了吧", "行吧，就这点出息\n[STICKER:得意]"),
            "行吧，就这点出息",
        )


class ContextualStickerSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        bank = Path(self._tmpdir.name) / "bank"
        cs.reset_for_tests(bank_dir=bank)
        config.STICKER_REPLY_ENABLED = True

    def tearDown(self) -> None:
        cs.reset_for_tests(bank_dir=Path(self._tmpdir.name) / "bank2")
        self._tmpdir.cleanup()

    def _seed_item(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        path = cs._IMAGES_DIR / "abc.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        cs._index["items"] = [
            {
                "id": "abc",
                "hash": "abc",
                "filename": "abc.png",
                "scene": "被夸时得意地回一句",
                "tags": ["得意", "开心"],
                "caption": "少年叉腰笑",
                "text": "",
            }
        ]

    async def test_finish_ingest_drops_non_sticker(self) -> None:
        self._seed_item()
        cs._index["items"][0]["pending"] = True
        cs._save_index()
        path = cs._IMAGES_DIR / "abc.png"
        with patch.object(cs, "_judge_sticker", new_callable=AsyncMock, return_value=(False, "选举海报")), \
             patch.object(cs, "_annotate_bytes", new_callable=AsyncMock) as annotate:
            await cs._finish_ingest("abc", path.read_bytes())
        annotate.assert_not_awaited()
        self.assertIsNone(cs._find_by_id("abc"))
        self.assertFalse(path.is_file())
        self.assertIs(cs._load_verdicts().get("abc"), False)

    async def test_finish_ingest_keeps_real_sticker(self) -> None:
        self._seed_item()
        cs._index["items"][0]["pending"] = True
        cs._index["items"][0]["caption"] = ""
        cs._index["items"][0]["scene"] = ""
        cs._save_index()
        path = cs._IMAGES_DIR / "abc.png"
        annotated = ("不想听", ["拒绝"], "橘猫捂耳", "我不听")
        with patch.object(cs, "_judge_sticker", new_callable=AsyncMock, return_value=(True, "梗图")), \
             patch.object(cs, "_annotate_bytes", new_callable=AsyncMock, return_value=annotated):
            await cs._finish_ingest("abc", path.read_bytes())
        item = cs._find_by_id("abc")
        self.assertIsNotNone(item)
        self.assertNotIn("pending", item)
        self.assertTrue(item.get("sticker_ok"))
        self.assertTrue(item.get("disabled"))
        self.assertTrue(item.get("awaiting_review"))
        self.assertEqual(item.get("caption"), "橘猫捂耳")
        self.assertTrue(path.is_file())

    async def test_review_removes_non_sticker_and_keeps_meme(self) -> None:
        cs._load_index()
        cs._IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        keep = cs._IMAGES_DIR / "keep.png"
        drop = cs._IMAGES_DIR / "drop.png"
        keep.write_bytes(b"\x89PNG\r\n\x1a\n" + b"K" * 64)
        drop.write_bytes(b"\x89PNG\r\n\x1a\n" + b"D" * 64)
        cs._index["items"] = [
            {"id": "keep", "hash": "keep", "filename": "keep.png", "caption": "橘猫捂耳", "text": "不听", "scene": "拒绝", "tags": ["猫"]},
            {"id": "drop", "hash": "drop", "filename": "drop.png", "caption": "候选人讲话", "text": "投票", "scene": "新闻", "tags": ["选举"]},
        ]
        cs._save_index()

        async def judge(data: bytes):
            if data.endswith(b"K" * 8):
                return True, "梗图"
            return False, "选举海报"

        with patch.object(cs, "_judge_sticker", side_effect=judge):
            summary = await cs.review_existing_stickers()
        self.assertEqual(summary["kept"], 1)
        self.assertEqual(summary["dropped"], 1)
        self.assertIsNotNone(cs._find_by_id("keep"))
        self.assertTrue(cs._find_by_id("keep").get("sticker_ok"))
        self.assertIsNone(cs._find_by_id("drop"))
        self.assertTrue(keep.is_file())
        self.assertTrue((cs._BANK_DIR / "rejected" / "drop.png").is_file())

    async def test_maybe_send_requires_llm_query(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        bot = SimpleNamespace(send=AsyncMock())
        sent = await cs.maybe_send_contextual_sticker(
            bot, event, "哈哈哈这也太好笑了吧", query=None
        )
        self.assertFalse(sent)
        bot.send.assert_not_awaited()

    async def test_maybe_send_honors_query_without_probability(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        bot = SimpleNamespace(send=AsyncMock())
        sent = await cs.maybe_send_contextual_sticker(
            bot, event, "太厉害了给你点赞", query="得意"
        )
        self.assertTrue(sent)
        bot.send.assert_awaited()

    async def test_maybe_send_when_reply_claims_but_forgets_marker(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        bot = SimpleNamespace(send=AsyncMock())
        sent = await cs.maybe_send_contextual_sticker(
            bot, event, "好嘛，那千花甩一张～",
            query=None, user_text="来个图",
        )
        self.assertTrue(sent)
        bot.send.assert_awaited()

    async def test_maybe_send_when_user_asks_without_claim(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        bot = SimpleNamespace(send=AsyncMock())
        sent = await cs.maybe_send_contextual_sticker(
            bot, event, "好嘛",
            query=None, user_text="来个图",
        )
        self.assertTrue(sent)
        bot.send.assert_awaited()

    async def test_uri_rejection_falls_back_to_image_bytes(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        calls = []

        async def send(_event, message, **_kwargs):
            calls.append(message)
            if len(calls) == 1:
                raise OSError("file uri rejected")

        sent = await cs.maybe_send_contextual_sticker(
            SimpleNamespace(send=send), event, "太厉害了给你点赞", query="得意"
        )
        self.assertTrue(sent)
        self.assertEqual(len(calls), 2)
        fallback = calls[1][0]
        self.assertEqual(fallback.type, "image")
        self.assertTrue(str(fallback.data.get("file", "")).startswith("base64://"))

    async def test_maybe_send_when_reply_claims_without_ask(self) -> None:
        self._seed_item()
        event = SimpleNamespace(get_session_id=lambda: "s1")
        bot = SimpleNamespace(send=AsyncMock())
        sent = await cs.maybe_send_contextual_sticker(
            bot, event, "好嘛，那千花甩一张～",
            query=None, user_text="你好",
        )
        self.assertTrue(sent)
        bot.send.assert_awaited()

    async def test_align_fits_wording_and_keeps_the_same_sticker(self) -> None:
        self._seed_item()
        from src.plugins.ai_chat import llm as llm_mod

        model = {"api_key": "test-key", "base_url": "https://example.invalid", "model": "m"}
        with patch.object(llm_mod, "call_model", new_callable=AsyncMock) as call_model, \
             patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}):
            call_model.return_value = "行吧，就这点出息"
            text, sid = await cs.align_reply_with_sticker(
                model, "太厉害了给你点赞", query="得意", user_text="夸我",
            )
        self.assertEqual(text, "行吧，就这点出息")
        self.assertEqual(sid, "abc")
        brief = call_model.await_args.args[1][1]["content"]
        self.assertIn("少年叉腰笑", brief)
        sent = await cs.send_chosen_sticker(
            SimpleNamespace(send=AsyncMock()),
            SimpleNamespace(get_session_id=lambda: "s1"),
            sid,
        )
        self.assertTrue(sent)

    async def test_align_keeps_wording_when_the_edit_runs_off(self) -> None:
        self._seed_item()
        from src.plugins.ai_chat import llm as llm_mod

        model = {"api_key": "test-key", "base_url": "https://example.invalid", "model": "m"}
        with patch.object(llm_mod, "call_model", new_callable=AsyncMock) as call_model, \
             patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}):
            call_model.return_value = "我发不了图，你自己找"
            text, sid = await cs.align_reply_with_sticker(
                model, "太厉害了给你点赞", query="得意", user_text="夸我",
            )
        self.assertEqual(text, "太厉害了给你点赞")
        self.assertEqual(sid, "abc")

    async def test_align_skips_fit_when_wording_already_matches(self) -> None:
        self._seed_item()
        cs._index["items"][0]["scene"] = "太厉害了"
        from src.plugins.ai_chat import llm as llm_mod

        with patch.object(llm_mod, "call_model", new_callable=AsyncMock) as call_model, \
             patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}):
            text, sid = await cs.align_reply_with_sticker(
                {"api_key": "test-key"},
                "太厉害了给你点赞",
                query="得意",
                user_text="夸我",
            )
        call_model.assert_not_awaited()
        self.assertEqual(text, "太厉害了给你点赞")
        self.assertEqual(sid, "abc")

    async def test_align_skips_fit_for_legacy_usage_scene(self) -> None:
        self._seed_item()
        cs._index["items"][0]["scene"] = "适合在被夸时得意地回一句"
        from src.plugins.ai_chat import llm as llm_mod

        with patch.object(llm_mod, "call_model", new_callable=AsyncMock) as call_model, \
             patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}):
            text, sid = await cs.align_reply_with_sticker(
                {"api_key": "test-key"},
                "太厉害了给你点赞",
                query="得意",
                user_text="夸我",
            )
        call_model.assert_not_awaited()
        self.assertEqual(sid, "abc")
        self.assertEqual(text, "太厉害了给你点赞")

    def test_legacy_usage_scene_is_not_a_spoken_line(self) -> None:
        self.assertTrue(cs.stance_is_legacy("适合在聊天里开玩笑时"))
        self.assertTrue(cs.stance_is_legacy("想表达无语、冷漠或不想接话时"))
        self.assertFalse(cs.stance_is_legacy("不想听你讲道理"))
        self.assertFalse(cs._needs_stance_rewrite({"scene": "不想听你讲道理", "stance_style": "spoken"}))
        self.assertTrue(cs._needs_stance_rewrite({"scene": "适合在被夸时"}))

    async def test_align_skips_fit_when_nothing_matches(self) -> None:
        from src.plugins.ai_chat import llm as llm_mod

        with patch.object(llm_mod, "call_model", new_callable=AsyncMock) as call_model, \
             patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}):
            text, sid = await cs.align_reply_with_sticker(
                {"api_key": "test-key"},
                "今天周几",
                query="完全无关xyz",
                user_text="今天周几",
            )
        call_model.assert_not_awaited()
        self.assertIsNone(sid)
        self.assertEqual(text, "今天周几")

    async def test_generate_reply_returns_sticker_query(self) -> None:
        session = "sticker_marker_session"
        previous = config._history.pop(session, None)

        class Event:
            def get_session_id(self) -> str:
                return session

        try:
            with patch.object(handlers.llm, "call_model", new_callable=AsyncMock) as call_model, \
                 patch("src.plugins.ai_chat.sticker_embed.search_scores", new_callable=AsyncMock, return_value={}), \
                 patch.object(config, "save_history"), \
                 patch.object(config, "load_persona", return_value="人设"), \
                 patch.object(handlers, "_memory_note_turn"):
                call_model.return_value = "来了来了\n[STICKER:得意]\n[QQ_FACE:none]"
                text, face_id, query = await handlers._generate_reply(
                    Event(), {}, "发张表情包", with_group_context=False, use_persona=True
                )
            self.assertEqual(text, "来了来了")
            self.assertIsNone(face_id)
            self.assertEqual(query, "得意")
            self.assertEqual(
                config._history[session][config.HISTORY_KEY][-1]["content"],
                "来了来了",
            )
            system_blobs = [
                str(msg.get("content", ""))
                for msg in call_model.await_args.args[1]
                if msg.get("role") == "system"
            ]
            self.assertTrue(any("[STICKER:" in blob for blob in system_blobs))
            self.assertNotIn("STICKER", text)
            self.assertNotIn("发不了图", text)
        finally:
            config._history.pop(session, None)
            if previous is not None:
                config._history[session] = previous


if __name__ == "__main__":
    unittest.main()
