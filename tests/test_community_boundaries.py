"""缓存过期、真实图片解码、双词云状态和模型输入的边界回归。"""
import asyncio
from io import BytesIO
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zlib

from PIL import Image
from nonebot.adapters.onebot.v11 import Message
from nonebot.exception import FinishedException
from src.bot_core import health
from src.bot_core.shared_cache import TTLCache, digest
from src.bot_core.workload import Gate, WorkloadDenied
from tests import test_new_community_plugins as fixtures
from tests.test_community_optimizations import fixture

client, analysis, handlers, mix = fixtures.client, fixtures.analysis, fixtures.handlers, fixtures.mix_client


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixtures.NetworkTests.setUp(self)

    async def test_valid_result_survives_expired_metadata_for_both_identities(self):
        now = [0]
        with patch.object(client._info_cache, "clock", side_effect=lambda: now[0]), \
                patch.object(client._cache, "clock", side_effect=lambda: now[0]), \
                fixtures.stream_patch(client, fixture):
            info = await client._video_info(client.VideoRef("bvid", "BV17x411w7KC"), digest(""), {}, "")
            now[0] = 20
            sample = await client.collect(client.VideoRef("bvid", info.bvid))
            now[0] = 301
            self.assertFalse(client._info_cache)
            with patch.object(client, "_with_fallback", side_effect=AssertionError("no new request")):
                for kind, value in (("bvid", info.bvid), ("aid", str(info.aid))):
                    self.assertIs(await client.collect(client.VideoRef(kind, value)), sample)
            now[0] = 321
            with patch.object(client, "_video_info", side_effect=client.AnalysisError("detail unavailable")):
                with self.assertRaises(client.AnalysisError):
                    await client.collect(client.VideoRef("bvid", info.bvid))

    async def test_cached_result_does_not_bypass_login_or_page_validation(self):
        with fixtures.stream_patch(client, fixture):
            await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
        for ref, cookie in ((client.VideoRef("bvid", "BV17x411w7KC"), "changed-cookie"),
                            (client.VideoRef("bvid", "BV17x411w7KC", 3), "")):
            with patch.object(client, "setting", return_value=cookie), fixtures.stream_patch(client, fixture) as fetch:
                if ref.page == 3:
                    with self.assertRaises(client.AnalysisError):
                        await client.collect(ref)
                else:
                    result = await client.collect(ref)
                    self.assertTrue(result.comments)
                    self.assertEqual(fetch.call_count, 3)

    async def test_full_and_hot_cache_keys_remain_separate(self):
        calls = []
        def route(req):
            calls.append(req.url.path)
            return fixture(req)
        with fixtures.stream_patch(client, route):
            await client.collect(client.VideoRef("bvid", "BV17x411w7KC"), full=False)
            sample = await client.collect(client.VideoRef("aid", "170001"), full=True)
        self.assertTrue(sample.danmakus)
        self.assertEqual(sum(path.endswith("list.so") for path in calls), 1)
        self.assertEqual(sum(path.endswith("reply") for path in calls), 1)

    async def test_failure_in_first_cloud_is_not_hidden_by_second_success(self):
        with patch.object(analysis, "_draw", side_effect=[RuntimeError("private details"), b"image"]):
            first = await analysis.render_result(["弹幕样本"], stage="render_danmaku")
            second = await analysis.render_result(["评论样本"], stage="render_comments")
        self.assertEqual(first.reason, "failed")
        self.assertEqual(second.image, b"image")
        stages = health.snapshot()["plugins"]["comment_analysis"]["stages"]
        self.assertEqual(stages["render_danmaku"]["last_outcome"], "failure")
        self.assertEqual(stages["render_comments"]["last_outcome"], "success")
        self.assertNotIn("private details", repr(stages))

    async def test_shared_drawing_still_records_each_cloud_stage(self):
        with patch.object(analysis, "_draw", return_value=b"image") as draw:
            results = await asyncio.gather(
                analysis.render_result(["相同内容"], stage="render_comments"),
                analysis.render_result(["相同内容"], stage="render_danmaku"))
        self.assertEqual(draw.call_count, 1)
        self.assertTrue(all(result.image for result in results))
        stages = health.snapshot()["plugins"]["comment_analysis"]["stages"]
        self.assertEqual(stages["render_danmaku"]["last_outcome"], "success")
        self.assertEqual(stages["render_comments"]["last_outcome"], "success")

    async def test_group_messages_distinguish_no_words_busy_and_failure(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=["comment"], danmakus=["danmaku"])
        for reason, expected in (("no_words", "没有可绘制词语"),
                                 ("workload_busy", "资源繁忙或请求受限"), ("failed", "生成失败")):
            matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
            with patch.object(handlers, "collect", AsyncMock(return_value=sample)), \
                    patch.object(handlers, "render_result", AsyncMock(return_value=analysis.RenderResult(reason=reason))):
                with self.assertRaises(FinishedException):
                    await handlers.run_analysis(SimpleNamespace(reply=None), matcher, Message("BV17x411w7KC --no-ai"), True)
            report = str(matcher.send.call_args.args[0])
            self.assertIn("弹幕词云" + expected, report)
            self.assertIn("评论词云" + expected, report)
            self.assertNotIn("暂无可绘制词语、当前资源繁忙或生成失败", report)

    async def test_render_busy_and_no_words_are_distinct_and_failure_not_cached(self):
        with patch.object(analysis, "_draw", return_value=None):
            self.assertEqual((await analysis.render_result(["😎"], stage="render_comments")).reason, "no_words")
        with patch.object(analysis, "run_blocking", side_effect=WorkloadDenied("busy")):
            self.assertEqual((await analysis.render_result(["different"], stage="render_danmaku")).reason, "workload_busy")
        self.assertEqual(len(analysis._render_cache), 1)

    async def test_invalid_png_never_enters_either_cache_and_can_retry(self):
        valid = BytesIO()
        Image.new("RGB", (10, 10)).save(valid, "PNG")
        bodies = iter([b"\x89PNG\r\n\x1a\ninvalid", valid.getvalue()])
        with fixtures.stream_patch(mix, lambda req: fixtures.response(req, body=next(bodies))):
            with self.assertRaises(ValueError):
                await mix.mix(("😎", "😁"))
            self.assertFalse(mix._cache)
            self.assertFalse(mix._missing)
            self.assertEqual(await mix.mix(("😎", "😁")), valid.getvalue())

    async def test_crc_valid_png_with_undecodable_pixels_is_rejected(self):
        def chunk(kind, payload):
            return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))
        data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 10, 10, 8, 2, 0, 0, 0))
        data += chunk(b"IDAT", b"invalid zlib pixels") + chunk(b"IEND", b"")
        # 结构/CRC校验能通过，但实际像素解码必须失败。
        Image.open(BytesIO(data)).verify()
        with self.assertRaisesRegex(ValueError, "不完整"):
            mix._validate_image(data)

    async def test_image_dimensions_truncation_and_format_limits(self):
        for size, fmt in (((2049, 1), "PNG"), ((10, 10), "JPEG")):
            data = BytesIO()
            Image.new("RGB", size).save(data, fmt)
            with self.assertRaises(ValueError):
                mix._validate_image(data.getvalue())
        data = BytesIO()
        Image.new("RGB", (10, 10)).save(data, "PNG")
        with self.assertRaises(ValueError):
            mix._validate_image(data.getvalue()[:-12])

    async def test_ai_merges_duplicates_with_frequency_and_preserves_cloud_samples(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1,
            comments=["画面非常优秀"] * 20 + ["剧情有些拖沓", "音乐相当出色"], danmakus=["画面非常优秀"] * 10)
        original = list(sample.comments)
        prompt = analysis.model_messages(sample)[1]["content"]
        self.assertEqual(prompt.count("[评论] 画面非常优秀"), 1)
        self.assertIn("样本内出现20次", prompt)
        self.assertIn("[弹幕] 画面非常优秀（样本内出现10次）", prompt)
        self.assertEqual(sample.comments, original)
        self.assertTrue(analysis.enough_content(sample))

    async def test_ai_filler_only_skips_without_reading_model_configuration(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=["哈哈哈哈"] * 100,
                                danmakus=["来了", "666666", "😂😂😂"] * 100)
        with patch.object(analysis, "load_search_models") as load, patch.object(analysis, "_model_request", AsyncMock()) as request:
            self.assertIn("有效讨论内容不足", await analysis.summarize(sample))
        load.assert_not_called()
        request.assert_not_awaited()
        self.assertEqual(health.snapshot()["plugins"]["comment_analysis"]["stages"]["summary"]["skip_reason"], "insufficient_content")

    async def test_long_substantive_repeated_comment_can_still_be_analyzed(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=["游戏的画面和音乐表现不错，但是人物动作与剧情之间的衔接比较生硬，希望后续更新能改善操作体验。"] * 5)
        self.assertTrue(analysis.enough_content(sample))

    async def test_mixed_lengths_keep_more_distinct_views_and_tail_under_budget(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1,
            comments=["long " + "x" * 490] + [f"观点{i} 值得讨论" for i in range(99)],
            danmakus=[f"弹幕{i} " + "y" * 490 for i in range(500)])
        prompt = analysis.model_messages(sample)[1]["content"]
        self.assertGreaterEqual(prompt.count("[评论]"), 90)
        self.assertIn("观点98", prompt)
        self.assertIn("弹幕499", prompt)
        self.assertLessEqual(len(prompt), 12000)


class ObservabilityTests(unittest.TestCase):
    def test_query_count_and_stage_capacity_are_independent_without_identifiers(self):
        with tempfile.TemporaryDirectory() as temp:
            gate = Gate(config_path=Path(temp) / "missing")
            owner = gate.acquire("parser", "private-user", "private-group", _capacity=False)
            self.assertEqual(gate.snapshot()["queries"], 1)
            self.assertEqual(sum(gate.snapshot()["active"].values()), 0)
            other = gate.acquire("ai", "private-user")
            snapshot = gate.snapshot()
            self.assertEqual(snapshot["queries"], 2)
            self.assertEqual(snapshot["active"]["ai"], 1)
            self.assertNotIn("private-user", repr(snapshot))
            self.assertNotIn("private-group", repr(snapshot))
            owner.release()
            other.release()
            self.assertEqual(gate.snapshot()["queries"], 0)

    def test_cache_hits_accumulate_and_entry_count_can_drop_to_zero(self):
        plugin = "_cache_metrics_fixture"
        health.cache_stats(plugin, "image", 1, hit=False)
        health.cache_stats(plugin, "image", 1, hit=True)
        health.cache_stats(plugin, "image", 1, hit=True)
        health.cache_stats(plugin, "image", 0)
        stats = health.snapshot()["plugins"][plugin]["gauges"]["caches"]["image"]
        self.assertEqual((stats["entries"], stats["hits"], stats["misses"]), (0, 2, 1))
        self.assertGreater(stats["observed_at"], 0)


if __name__ == "__main__":
    unittest.main()
