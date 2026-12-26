"""共享请求、分阶段重试和缓存的行为测试，使用模拟接口和空配置。"""
import asyncio
from contextlib import contextmanager
import copy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree

import httpx
from nonebot.exception import FinishedException
from nonebot.adapters.onebot.v11 import Message
from src.bot_core import health
from src.bot_core.shared_cache import SharedWork, TTLCache
from tests.test_new_community_plugins import (
    _AsyncClient, analysis, client, handlers, mix_client, response, stream_patch,
)
from tests import test_new_community_plugins as fixtures
from src.plugins.comment_analysis.sampling import evenly, danmaku_sample


def fixture(req):
    if req.url.path.endswith("view"):
        return response(req, {"code": 0, "data": {"aid": 170001, "bvid": "BV17x411w7KC",
                         "title": "fixture", "pages": [{"cid": 1}, {"cid": 2}]}})
    if req.url.path.endswith("reply"):
        return response(req, {"code": 0, "data": {"page": {"size": 20, "count": 1},
                         "replies": [{"rpid": 1, "like": 5, "content": {"message": "fixture"}}]}})
    return response(req, body=b'<i><d p="0,1">first</d><d p="100,1">last</d></i>')


@contextmanager
def routes(route):
    async def execute(proxy, operation):
        async with _AsyncClient(transport=httpx.MockTransport(lambda req: route(proxy, req))) as session:
            return await operation(session)
    with patch.object(client, "_on_route", side_effect=execute):
        yield


class CacheTests(unittest.TestCase):
    def test_health_skip_does_not_count_as_success_or_failure(self):
        health.record("_skip_fixture", "render", ok=False, error=RuntimeError())
        health.skip("_skip_fixture", "render", "no_words")
        stage = health.snapshot()["plugins"]["_skip_fixture"]["stages"]["render"]
        self.assertEqual((stage["successes"], stage["failures"], stage["skipped"]), (0, 1, 1))
        self.assertEqual(stage["consecutive_failures"], 0)
        self.assertEqual(stage["error_type"], "")

    def test_expiry_capacity_and_byte_budget(self):
        now = [0]
        cache = TTLCache(2, 5, max_bytes=6, clock=lambda: now[0])
        cache.put("a", b"aaa", size=3)
        cache.put("b", b"bbb", size=3)
        self.assertEqual(cache.get("a"), b"aaa")
        cache.put("c", b"ccc", size=3)
        self.assertIsNone(cache.get("b"))
        cache.put("oversize", b"x" * 7, size=7)
        self.assertIsNone(cache.get("oversize"))
        now[0] = 5
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.bytes, 0)

    def test_expiry_is_independent_of_read_order_and_refresh(self):
        now = [0]
        cache = TTLCache(3, 5, clock=lambda: now[0])
        cache.put("a", "old", size=1)
        now[0] = 1
        cache.put("b", "second", size=2)
        now[0] = 3
        self.assertEqual(cache.get("a"), "old")
        now[0] = 5
        self.assertEqual(cache.items(), [("b", "second")])
        cache.put("b", "new", size=4)
        now[0] = 6
        self.assertEqual(cache.get("b"), "new")
        self.assertEqual(cache.bytes, 4)
        now[0] = 10
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.bytes, 0)
        cache.clear()
        cache.put("c", "ok")
        now[0] = 16
        self.assertEqual(len(cache), 0)

    def test_sampling_spans_whole_time_range_and_missing_timestamps(self):
        root = ElementTree.fromstring("<i>" + "".join(
            f'<d p="{i},1">row{i}</d>' for i in reversed(range(1000))) + "</i>")
        texts, total, method = danmaku_sample(root)
        self.assertEqual(total, 1000)
        self.assertEqual(len(texts), 500)
        self.assertEqual((texts[0], texts[-1]), ("row0", "row999"))
        self.assertIn("时间排序", method)
        _, _, missing = danmaku_sample(ElementTree.fromstring('<i><d p="NaN">one</d><d>two</d></i>'))
        self.assertIn("时间信息不完整", missing)
        self.assertEqual(evenly(list(range(100)), 3), [0, 49, 99])


class SharedTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_cancel_does_not_cancel_other_waiter(self):
        work, started, finish = SharedWork(), asyncio.Event(), asyncio.Event()
        calls = []
        async def factory():
            calls.append(1)
            started.set()
            await finish.wait()
            return "result"
        first = asyncio.create_task(work.run("same", factory))
        await started.wait()
        second = asyncio.create_task(work.run("same", factory))
        await asyncio.sleep(0)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertFalse(second.done())
        finish.set()
        self.assertEqual(await second, "result")
        self.assertEqual(len(calls), 1)
        self.assertFalse(work.entries)

    async def test_last_cancel_waits_for_cleanup_even_when_cancelled_again(self):
        work, started, cleaning, finish = SharedWork(), asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def factory():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await finish.wait()
        waiter = asyncio.create_task(work.run("same", factory))
        await started.wait()
        waiter.cancel()
        await cleaning.wait()
        waiter.cancel()
        await asyncio.sleep(0)
        self.assertFalse(waiter.done())
        finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertFalse(work.entries)


class PluginTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.NetworkTests.setUp

    async def test_emoji_parallel_reverse_queries_download_once(self):
        async def download(*args):
            await asyncio.sleep(0.02)
            return b"fixture"
        with patch.object(mix_client, "_download", AsyncMock(side_effect=download)) as fetch:
            results = await asyncio.gather(mix_client.mix(("😎", "😁")), mix_client.mix(("😁", "😎")))
        self.assertEqual(results, [b"fixture", b"fixture"])
        fetch.assert_awaited_once()
        self.assertFalse(mix_client._work.entries)

    async def test_missing_emoji_cached_only_after_all_404_and_expires(self):
        calls = []
        def route(req):
            calls.append(str(req.url))
            return response(req, status=404)
        with stream_patch(mix_client, route):
            for _ in range(2):
                with self.assertRaises(mix_client.NoCombination):
                    await mix_client.mix(("😎", "😎"))
        self.assertEqual(len(calls), len(set(calls)))
        self.assertEqual(len(calls), len(mix_client.dates))
        mix_client._missing.clock = lambda: float("inf")
        try:
            self.assertIsNone(mix_client._missing.get(tuple(sorted(("😎", "😎")))))
        finally:
            import time
            mix_client._missing.clock = time.monotonic
        self.assertFalse(mix_client._cache)

    async def test_network_errors_are_never_negative_cached(self):
        with patch.object(mix_client, "_download", AsyncMock(side_effect=httpx.ConnectError("offline"))) as fetch:
            for _ in range(2):
                with self.assertRaises(httpx.ConnectError):
                    await mix_client.mix(("😎", "😁"))
        self.assertEqual(fetch.await_count, 2)
        self.assertFalse(mix_client._missing)

    async def test_bv_av_hot_full_and_different_pages_share_correct_stages(self):
        calls = []
        def route(proxy, req):
            calls.append((req.url.path, str(req.url.params)))
            return fixture(req)
        with routes(route):
            await client.collect(client.VideoRef("bvid", "BV17x411w7KC"), full=False)
            await client.collect(client.VideoRef("aid", "170001"), full=True)
            second = await client.collect(client.VideoRef("bvid", "BV17x411w7KC", 2))
        self.assertEqual(sum(path.endswith("view") for path, _ in calls), 1)
        self.assertEqual(sum(path.endswith("reply") for path, _ in calls), 1)
        self.assertEqual([params for path, params in calls if path.endswith("list.so")], ["oid=1", "oid=2"])
        self.assertEqual(second.page, 2)

    async def test_parallel_full_queries_share_metadata_comments_and_danmaku(self):
        calls = []
        async def route(req):
            calls.append(req.url.path)
            await asyncio.sleep(0.01)
            return fixture(req)
        with stream_patch(client, route):
            ref = client.VideoRef("bvid", "BV17x411w7KC")
            results = await asyncio.gather(client.collect(ref), client.collect(ref))
        self.assertEqual(len(calls), 3)
        self.assertEqual(results[0].comments, results[1].comments)
        self.assertFalse(client._work.entries)

    async def test_failed_comments_retry_only_comments_on_proxy(self):
        calls = []
        def route(proxy, req):
            calls.append((proxy, req.url.path))
            if req.url.path.endswith("reply") and not proxy:
                raise httpx.ConnectError("offline")
            return fixture(req)
        with patch.object(client, "first_available_proxy", return_value="proxy"), routes(route):
            sample = await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
        self.assertFalse(sample.warnings)
        self.assertEqual([(p, path) for p, path in calls if p], [("proxy", "/x/v2/reply")])
        self.assertEqual(sum(path.endswith("list.so") for _, path in calls), 1)

    async def test_failed_danmaku_retries_itself_and_auth_limits_do_not_retry(self):
        for failure in ("transport", "auth"):
            self.setUp_cache_only()
            calls = []
            def route(proxy, req):
                calls.append((proxy, req.url.path))
                if req.url.path.endswith("list.so") and not proxy and failure == "transport":
                    return response(req, status=412)
                if req.url.path.endswith("reply") and failure == "auth":
                    return response(req, {"code": -352})
                return fixture(req)
            with patch.object(client, "first_available_proxy", return_value="proxy"), routes(route):
                sample = await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
            if failure == "transport":
                self.assertFalse(sample.warnings)
                self.assertEqual([path for p, path in calls if p], ["/x/v1/dm/list.so"])
            else:
                self.assertEqual(len(sample.warnings), 1)
                self.assertFalse(any(p for p, _ in calls))

    def setUp_cache_only(self):
        for cache in (client._cache, client._info_cache, client._stage_cache):
            cache.clear()

    async def test_partial_failure_preserves_successful_stage_for_next_query(self):
        calls = []
        fail = [True]
        def route(proxy, req):
            calls.append(req.url.path)
            if req.url.path.endswith("reply") and fail[0]:
                return response(req, {"code": -352})
            return fixture(req)
        with routes(route):
            first = await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
            fail[0] = False
            second = await client.collect(client.VideoRef("aid", "170001"))
        self.assertEqual(len(first.warnings), 1)
        self.assertFalse(second.warnings)
        self.assertEqual(sum(path.endswith("view") for path in calls), 1)
        self.assertEqual(sum(path.endswith("list.so") for path in calls), 1)
        self.assertEqual(sum(path.endswith("reply") for path in calls), 2)

    async def test_stage_timeout_keeps_other_results_and_leaves_no_orphan(self):
        stopped = asyncio.Event()
        async def slow_comments(*args):
            try:
                await asyncio.sleep(10)
            finally:
                stopped.set()
        with routes(lambda proxy, req: fixture(req)), patch.object(client, "_FETCH_BUDGET", 0.05), \
                patch.object(client, "get_comments", side_effect=slow_comments):
            sample = await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
        self.assertTrue(sample.danmakus)
        self.assertEqual(len(sample.warnings), 1)
        self.assertIn("超时", sample.warnings[0])
        self.assertTrue(stopped.is_set())
        self.assertFalse(client._work.entries)

    async def test_complete_cache_hit_clears_old_child_stage_failure(self):
        with routes(lambda proxy, req: fixture(req)):
            ref = client.VideoRef("bvid", "BV17x411w7KC")
            await client.collect(ref)
            health.record("comment_analysis", "comments", ok=False, error=RuntimeError())
            await client.collect(ref)
        stage = health.snapshot()["plugins"]["comment_analysis"]["stages"]["comments"]
        self.assertEqual(stage["consecutive_failures"], 0)

    async def test_both_routes_fail_keeps_partial_comment_pages(self):
        calls = []
        def route(proxy, req):
            calls.append((proxy, req.url.path))
            if req.url.path.endswith("reply"):
                if proxy or req.url.params["pn"] == "2":
                    raise httpx.ConnectError("offline")
                result = fixture(req).json()
                result["data"]["page"]["count"] = 100
                return response(req, result)
            return fixture(req)
        with routes(route), patch.object(client, "first_available_proxy", return_value="proxy"):
            sample = await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
        self.assertEqual(sample.comments, ["fixture"])
        self.assertTrue(sample.hot)
        self.assertTrue(sample.danmakus)
        self.assertEqual(len(sample.warnings), 1)
        self.assertEqual(sum(path.endswith("list.so") for _, path in calls), 1)

    async def test_login_change_invalidates_old_stage_results(self):
        calls = []
        def route(proxy, req):
            calls.append(req)
            return fixture(req)
        with routes(route):
            for cookie in ("cookie-a", "cookie-b"):
                with patch.object(client, "setting", return_value=cookie):
                    await client.collect(client.VideoRef("bvid", "BV17x411w7KC"))
        self.assertEqual(len(calls), 6)
        self.assertNotIn("cookie-a", repr(client._info_cache.entries))

    async def test_render_cache_reuses_real_font_result_and_no_words_skips(self):
        texts = ["游戏画面音乐优秀 剧情有趣"] * 5
        with patch.object(analysis, "_draw", wraps=analysis._draw) as draw:
            first, second = await asyncio.gather(analysis.render(texts), analysis.render(texts))
            again = await analysis.render(texts)
        self.assertEqual(first, second)
        self.assertEqual(first, again)
        self.assertIsNotNone(first)
        self.assertEqual(draw.call_count, 1)
        await analysis.render(["😎", "https://example.com"])
        stage = health.snapshot()["plugins"]["comment_analysis"]["stages"]["render"]
        self.assertEqual(stage["last_outcome"], "skipped")
        self.assertEqual(stage["skip_reason"], "no_words")
        self.assertEqual(stage["consecutive_failures"], 0)

    async def test_real_drawing_failures_stay_failures_and_are_not_cached(self):
        with patch.object(analysis, "_generate_wordcloud_image", return_value=None) as draw:
            for _ in range(2):
                self.assertIsNone(await analysis.render(["游戏画面音乐优秀"]))
        self.assertEqual(draw.call_count, 2)
        self.assertFalse(analysis._render_cache)
        stage = health.snapshot()["plugins"]["comment_analysis"]["stages"]["render"]
        self.assertEqual(stage["last_outcome"], "failure")

    async def test_ai_cache_keys_include_samples_model_prompt_and_credentials(self):
        calls = []
        model = {"api_key": "fake-key", "base_url": "https://model.test/v1", "model": "first"}
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=["first", "middle", "last"] * 2)
        async def route(req):
            calls.append(req)
            await asyncio.sleep(0.01)
            return response(req, {"choices": [{"message": {"content": "answer"}}]})
        with patch.object(analysis, "load_search_models", side_effect=lambda _: [dict(model)]), stream_patch(analysis, route):
            self.assertEqual(await asyncio.gather(analysis.summarize(sample), analysis.summarize(sample)), ["answer"] * 2)
            await analysis.summarize(sample)
            self.assertEqual(len(calls), 1)
            model["model"] = "second"
            await analysis.summarize(sample)
            model["api_key"] = "second-key"
            await analysis.summarize(sample)
            changed = copy.deepcopy(sample)
            changed.comments[0] = "changed"
            await analysis.summarize(changed)
            with patch.object(analysis, "PROMPT_VERSION", "changed-version"):
                await analysis.summarize(changed)
        self.assertEqual(len(calls), 5)
        self.assertNotIn("fake-key", repr(analysis._summary_cache.entries))

    async def test_ai_failure_is_not_cached_and_expiry_requests_fresh_result(self):
        model = {"api_key": "fake-key", "base_url": "https://model.test/v1", "model": "fixture"}
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=[f"观点测试{i}" for i in range(5)])
        calls = []
        def route(req):
            calls.append(req)
            if len(calls) == 1:
                return response(req, status=500)
            return response(req, {"choices": [{"message": {"content": "answer"}}]})
        with patch.object(analysis, "load_search_models", return_value=[model]), stream_patch(analysis, route):
            self.assertIn("暂不可用", await analysis.summarize(sample))
            self.assertFalse(analysis._summary_cache)
            self.assertEqual(await analysis.summarize(sample), "answer")
            now = [1000]
            with patch.object(analysis._summary_cache, "clock", side_effect=lambda: now[0]):
                # 使用确定时钟重建条目，再过期，不必等待真实五分钟。
                analysis._summary_cache.clear()
                await analysis.summarize(sample)
                now[0] += 301
                await analysis.summarize(sample)
        self.assertEqual(len(calls), 4)

    async def test_model_prompt_has_missing_data_and_tail_samples(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1,
            comments=[f"comment{i} " + "x" * 490 for i in range(100)],
            danmakus=[f"danmaku{i} " + "y" * 490 for i in range(500)],
            warnings=["comments：后续页抓取失败"], danmaku_total=1000, danmaku_sampling="按时间均匀选样")
        message = analysis.model_messages(sample)[1]["content"]
        self.assertIn("后续页抓取失败", message)
        self.assertIn("comment99", message)
        self.assertIn("danmaku499", message)
        self.assertLessEqual(len(message), 12000)

    async def test_no_ai_and_hot_only_record_normal_skips(self):
        sample = client.Samples("BV17x411w7KC", "fixture", 1)
        for full, text, reason in ((True, "BV17x411w7KC --no-ai", "user_disabled"),
                                  (False, "BV17x411w7KC", "hot_only")):
            matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
            with patch.object(handlers, "collect", AsyncMock(return_value=sample)):
                with self.assertRaises(FinishedException):
                    await handlers.run_analysis(SimpleNamespace(reply=None), matcher, Message(text), full)
            stage = health.snapshot()["plugins"]["comment_analysis"]["stages"]["summary"]
            self.assertEqual(stage["last_outcome"], "skipped")
            self.assertEqual(stage["skip_reason"], reason)


if __name__ == "__main__":
    unittest.main()
