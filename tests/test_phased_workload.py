"""真实处理路径验证阶段观测、并行处理与取消收尾，不连接 QQ、不读取生产密钥。"""
import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nonebot.adapters.onebot.v11 import Bot, Message
from nonebot.exception import FinishedException
from nonebot.matcher import matchers
from nonebot.message import handle_event, _apply_run_preprocessors, _apply_run_postprocessors
from src.bot_core.workload import Gate, Workflow, use_workflow, resource_phase
from tests import test_new_community_plugins as fixtures
from tests.test_community_optimizations import fixture

client, analysis, handlers = fixtures.client, fixtures.analysis, fixtures.handlers


class PhaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixtures.NetworkTests.setUp(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.gate = Gate(config_path=Path(self.temp.name) / "missing")
        self.user, self.group = ("11", "101"), ("11", "202")

    def matcher(self, user=None, category="parser", group=None):
        user, group = user or self.user, group or self.group
        owner = self.gate.acquire(category, user, group, _capacity=False)
        self.addCleanup(owner.release)
        flow = Workflow(self.gate, owner, user, group, category)
        return SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException),
                               _workload_lease=owner, _workload_workflow=flow)

    def occupy(self, category, count):
        for index in range(count):
            lease = self.gate.acquire(category, ("other", f"{category}-{index}"))
            self.addCleanup(lease.release)

    async def run_query(self, matcher, full=True, no_ai=False):
        args = "BV17x411w7KC" + (" --no-ai" if no_ai else "")
        with self.assertRaises(FinishedException):
            await handlers.run_analysis(SimpleNamespace(reply=None), matcher, Message(args), full)

    async def test_hot_and_no_ai_work_even_when_ai_capacity_is_full(self):
        self.occupy("ai", 4)
        with fixtures.stream_patch(client, fixture), patch.object(analysis, "load_search_models") as load, \
                patch.object(analysis, "_draw", return_value=b"image"):
            await self.run_query(self.matcher(), full=False)
            await self.run_query(self.matcher(user=("11", "102")), no_ai=True)
        load.assert_not_called()
        active = self.gate.snapshot()["active"]
        self.assertEqual((active["ai"], active["parser"], active["memes"]), (4, 0, 0))

    async def test_full_query_records_actual_stages_and_allows_other_work(self):
        matcher = self.matcher()
        observed = []
        model = {"api_key": "fake", "base_url": "https://model.test/v1", "model": "fixture"}
        def route(req):
            active = self.gate.snapshot()["active"]
            if req.method == "POST":
                observed.append("ai")
                self.assertEqual((active["parser"], active["memes"], active["ai"]), (0, 0, 1))
                return fixtures.response(req, {"choices": [{"message": {"content": "answer"}}]})
            observed.append("parser")
            self.assertEqual((active["parser"], active["memes"], active["ai"]), (1, 0, 0))
            if req.url.path.endswith("reply"):
                return fixtures.response(req, {"code": 0, "data": {"replies": [
                    {"rpid": i + 1, "content": {"message": f"comment{i}"}} for i in range(6)]}})
            return fixture(req)
        def draw(texts):
            observed.append("memes")
            active = self.gate.snapshot()["active"]
            self.assertEqual((active["parser"], active["memes"], active["ai"]), (0, 1, 0))
            other = self.gate.acquire("search", self.user)
            self.assertEqual(self.gate.snapshot()["active"]["search"], 1)
            other.release()
            return b"image"
        with fixtures.stream_patch(client, route), patch.object(analysis, "_draw", side_effect=draw), \
                patch.object(analysis, "load_search_models", return_value=[model]):
            await self.run_query(matcher)
        self.assertEqual(observed.count("memes"), 2)
        self.assertIn("ai", observed)
        for category in ("parser", "memes", "ai"):
            self.assertEqual(self.gate.snapshot()["active"][category], 0)
        self.assertFalse(matcher._workload_workflow.phases)
        self.assertTrue(self.gate.active.get(("user", self.user)))

    async def test_complete_cache_result_works_when_all_compute_categories_are_busy(self):
        model = {"api_key": "fake", "base_url": "https://model.test/v1", "model": "fixture"}
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=[f"观点测试{i}" for i in range(5)])
        def route(req):
            return fixtures.response(req, {"choices": [{"message": {"content": "answer"}}]})
        # 模拟已缓存的样本；绘图和模型缓存由真实本地实现生成。
        with patch.object(handlers, "collect", AsyncMock(return_value=sample)), \
                patch.object(analysis, "_draw", return_value=b"image") as draw, \
                patch.object(analysis, "load_search_models", return_value=[model]), fixtures.stream_patch(analysis, route):
            await self.run_query(self.matcher())
        self.occupy("ai", 4)
        self.occupy("memes", 2)
        self.occupy("parser", 3)
        second = self.matcher(user=("11", "102"))
        with patch.object(handlers, "collect", AsyncMock(return_value=sample)), \
                patch.object(analysis, "_draw", side_effect=AssertionError("cached drawing must not run")), \
                patch.object(analysis, "load_search_models", return_value=[model]), \
                patch.object(analysis, "_model_request", side_effect=AssertionError("cached model must not run")):
            await self.run_query(second)
        active = self.gate.snapshot()["active"]
        self.assertEqual((active["ai"], active["memes"], active["parser"]), (4, 2, 3))

    async def test_ai_analysis_runs_while_other_ai_work_is_active(self):
        self.occupy("ai", 4)
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=[f"观点测试{i}" for i in range(5)])
        matcher = self.matcher()
        model = {"api_key": "fake", "base_url": "https://model.test/v1", "model": "fixture"}
        with patch.object(handlers, "collect", AsyncMock(return_value=sample)), \
                patch.object(analysis, "_draw", return_value=b"image"), \
                patch.object(analysis, "load_search_models", return_value=[model]), \
                patch.object(analysis, "_model_request", AsyncMock(return_value="AI分析成功")) as request:
            await self.run_query(matcher)
        request.assert_awaited_once()
        self.assertIn("AI分析成功", str(matcher.send.call_args_list))
        self.assertEqual(self.gate.snapshot()["active"]["ai"], 4)
        self.assertFalse(matcher._workload_workflow.phases)

    async def test_parallel_fetch_phases_share_one_slot_within_query(self):
        flow = self.matcher()._workload_workflow
        entered, finish = [], asyncio.Event()
        async def job():
            async with resource_phase("parser"):
                entered.append(1)
                if len(entered) == 2:
                    finish.set()
                await finish.wait()
                self.assertEqual(self.gate.snapshot()["active"]["parser"], 1)
        with use_workflow(flow):
            await asyncio.gather(job(), job())
        self.assertFalse(flow.phases)
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
        self.assertEqual(self.gate.snapshot()["queries"], 1)

    async def test_phase_error_releases_capacity_but_keeps_user_until_query_ends(self):
        matcher = self.matcher()
        with use_workflow(matcher._workload_workflow):
            with self.assertRaises(RuntimeError):
                async with resource_phase("parser"):
                    raise RuntimeError("fixture")
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
        other = self.gate.acquire("ai", self.user)
        self.assertEqual(self.gate.snapshot()["queries"], 2)
        other.release()
        matcher._workload_lease.release()
        self.assertFalse(self.gate.active)

    async def test_cancelled_drawing_holds_capacity_until_thread_stops(self):
        matcher = self.matcher()
        started, finish = threading.Event(), threading.Event()
        def draw(texts):
            started.set()
            finish.wait(3)
            return b"image"
        with use_workflow(matcher._workload_workflow), patch.object(analysis, "_draw", side_effect=draw):
            task = asyncio.create_task(analysis.render(["fixture"]))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                task.cancel()
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
                self.assertEqual(self.gate.snapshot()["active"]["memes"], 1)
            finally:
                finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.gate.snapshot()["active"]["memes"], 0)
        self.assertFalse(matcher._workload_workflow.phases)

    async def test_same_model_work_across_queries_uses_one_slot_after_first_cancels(self):
        first = self.matcher()
        second = self.matcher(user=("11", "102"), group=("11", "203"))
        started, finish = asyncio.Event(), asyncio.Event()
        model = {"api_key": "fake", "base_url": "https://model.test/v1", "model": "fixture"}
        sample = client.Samples("BV17x411w7KC", "fixture", 1, comments=[f"观点测试{i}" for i in range(5)])
        async def request(*args):
            started.set()
            await finish.wait()
            return "answer"
        with patch.object(analysis, "load_search_models", return_value=[model]), \
                patch.object(analysis, "_model_request", side_effect=request) as call:
            with use_workflow(first._workload_workflow):
                one = asyncio.create_task(analysis.summarize(sample))
            await asyncio.wait_for(started.wait(), 2)
            with use_workflow(second._workload_workflow):
                two = asyncio.create_task(analysis.summarize(sample))
            await asyncio.sleep(0)
            one.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await one
            first._workload_lease.release()
            self.assertEqual(self.gate.snapshot()["active"]["ai"], 1)
            finish.set()
            self.assertEqual(await two, "answer")
        self.assertEqual(call.await_count, 1)
        self.assertEqual(self.gate.snapshot()["active"]["ai"], 0)

    async def test_real_nonebot_dispatch_hot_query_is_not_blocked_by_busy_ai(self):
        self.occupy("ai", 4)
        old = {p: list(items) for p, items in matchers.items()}
        from src.plugins.group_settings import config
        try:
            matchers.clear()
            matchers[4] = [handlers.hot_command]
            bot = Bot(fixtures.adapter, "11")
            with patch.object(fixtures.runtime_control, "gate", self.gate), \
                    patch.object(fixtures.runtime_control, "command_allowed", return_value=True), \
                    patch.object(config, "is_plugin_disabled", return_value=False), \
                    patch.object(config, "is_quiet_blocking_plugin", return_value=False), \
                    patch.object(Bot, "call_api", AsyncMock(return_value={"message_id": 2})) as api, \
                    fixtures.stream_patch(client, fixture):
                await handle_event(bot, fixtures.event("/b站热评 BV17x411w7KC"))
            self.assertGreaterEqual(api.await_count, 2)
            self.assertEqual(self.gate.snapshot()["active"]["ai"], 4)
            self.assertFalse(self.gate.active.get(("user", self.user)))
        finally:
            matchers.clear()
            for p, items in old.items():
                matchers[p] = items

    async def test_phased_nonebot_postprocessor_releases_user_reservation(self):
        from src.plugins.group_settings import config
        matcher = handlers.hot_command()
        bot = Bot(fixtures.adapter, "11")
        event = fixtures.event("/b站热评 BV17x411w7KC")
        with patch.object(fixtures.runtime_control, "gate", self.gate), \
                patch.object(fixtures.runtime_control, "command_allowed", return_value=True), \
                patch.object(config, "is_plugin_disabled", return_value=False), \
                patch.object(config, "is_quiet_blocking_plugin", return_value=False):
            async with AsyncExitStack() as stack:
                ok = await _apply_run_preprocessors(bot, event, {}, matcher, stack, {})
                self.assertTrue(ok)
                self.assertTrue(matcher._workload_workflow)
                self.assertEqual(self.gate.snapshot()["active"]["parser"], 0)
                self.assertEqual(self.gate.active[("user", self.user)], 1)
                await _apply_run_postprocessors(bot, event, matcher, None, stack, {})
        self.assertFalse(self.gate.active)

    async def test_cached_emoji_does_not_require_free_image_capacity(self):
        first = self.matcher(category="memes")
        async def download(*args):
            self.assertEqual(self.gate.snapshot()["active"]["memes"], 1)
            return b"image"
        with patch.object(fixtures.mix_client, "_download", AsyncMock(side_effect=download)) as request:
            with self.assertRaises(FinishedException):
                await fixtures.mix_handlers.send_pair("😎+😁", first)
        request.assert_awaited_once()
        self.assertEqual(self.gate.snapshot()["active"]["memes"], 0)
        self.occupy("memes", 2)
        second = self.matcher(user=("11", "102"), category="memes")
        with patch.object(fixtures.mix_client, "_download", AsyncMock()) as request:
            with self.assertRaises(FinishedException):
                await fixtures.mix_handlers.send_pair("😁+😎", second)
        request.assert_not_awaited()
        self.assertEqual(second.finish.call_args.args[0].type, "image")

    async def test_cached_queries_do_not_hit_an_entry_request_quota(self):
        for _ in range(100):
            matcher = self.matcher()
            matcher._workload_lease.release()
        self.assertFalse(self.gate.active)

    async def test_uncached_danmaku_fetch_runs_while_other_parser_work_is_active(self):
        from src.bot_core import health
        ref = client.VideoRef("bvid", "BV17x411w7KC")
        first = self.matcher()
        with use_workflow(first._workload_workflow), fixtures.stream_patch(client, fixture):
            await client.collect(ref, full=False)
        self.occupy("parser", 3)
        second = self.matcher(user=("11", "102"))
        with use_workflow(second._workload_workflow), fixtures.stream_patch(client, fixture):
            sample = await client.collect(ref, full=True)
        self.assertTrue(sample.comments)
        self.assertTrue(sample.danmakus)
        self.assertEqual(sample.busy_stages, [])
        self.assertEqual(sample.warnings, [])
        stage = health.snapshot()["plugins"]["comment_analysis"]["stages"]["fetch"]
        self.assertEqual(stage["last_outcome"], "success")
        self.assertEqual(self.gate.snapshot()["active"]["parser"], 3)


if __name__ == "__main__":
    unittest.main()
