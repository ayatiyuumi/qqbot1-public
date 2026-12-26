"""检索参数、真实工具结果、清单隔离与选号回归；不访问网络或调用真实模型。"""

import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, Message, MessageSegment
from nonebot.config import Config
from nonebot.exception import FinishedException

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import search_model
from src.plugins.pixiv_parser import image_search as pixiv_image_search, llm, parser, search, search_handlers


def group_event(user=1, group=100, text=""):
    return GroupMessageEvent(
        time=0, self_id=999, post_type="message", sub_type="normal",
        user_id=user, message_type="group", group_id=group, message_id=1,
        message=Message(text), original_message=Message(text), raw_message=text,
        font=0, sender={"user_id": user}, to_me=True,
    )


def response(message):
    result = Mock(status_code=200)
    result.json.return_value = {"choices": [{"message": message}]}
    return result


def tool_call(arguments, name="search_pixiv"):
    return {"role": "assistant", "tool_calls": [{
        "id": "search_1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}


MODEL = {"command": "demo", "base_url": "https://model.invalid/v1", "model": "demo", "api_key": "test-only"}
WORK = {"id": "12345", "title": "测试作品", "author": "作者", "tags": ["风景"], "url": "https://www.pixiv.net/artworks/12345"}


class SauceNaoConfigurationTests(unittest.TestCase):
    """模拟系统环境与框架配置两种来源，不读取真实密钥或请求搜图接口。"""

    modules = (pixiv_image_search,)

    def test_dotenv_key_is_available_without_exporting_system_environment(self):
        # 用临时 .env.prod 重现正常启动的读取方式：配置属于 NoneBot 对象，
        # 并不自动变成 os.getenv 能取到的系统环境变量。
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            path = Path(folder) / ".env.prod"
            path.write_text("SAUCENAO_API_KEY=synthetic-dotenv-key\n", encoding="utf-8")
            driver = SimpleNamespace(config=Config(_env_file=path))
            self.assertEqual(driver.config.saucenao_api_key, "synthetic-dotenv-key")
            self.assertIsNone(os.getenv("SAUCENAO_API_KEY"))
            for module in self.modules:
                with self.subTest(plugin=module.__name__), patch.object(
                    module, "get_driver", return_value=driver, create=True
                ):
                    self.assertEqual(module.require_api_key(), "synthetic-dotenv-key")

    def test_nonempty_system_environment_keeps_priority(self):
        with patch.dict(os.environ, {"SAUCENAO_API_KEY": "  synthetic-env-key  "}):
            for module in self.modules:
                with self.subTest(plugin=module.__name__), patch.object(
                    module, "get_driver", side_effect=ValueError("not initialized"), create=True
                ) as getter:
                    self.assertEqual(module.require_api_key(), "synthetic-env-key")
                    getter.assert_not_called()

    def test_whitespace_environment_falls_back_to_trimmed_driver_key(self):
        driver = SimpleNamespace(config=SimpleNamespace(saucenao_api_key="  synthetic-driver-key  "))
        with patch.dict(os.environ, {"SAUCENAO_API_KEY": " \t "}):
            for module in self.modules:
                with self.subTest(plugin=module.__name__), patch.object(
                    module, "get_driver", return_value=driver, create=True
                ):
                    self.assertEqual(module.require_api_key(), "synthetic-driver-key")

    def test_empty_sources_keep_readable_setup_message(self):
        driver = SimpleNamespace(config=SimpleNamespace(saucenao_api_key=" \t "))
        with patch.dict(os.environ, {"SAUCENAO_API_KEY": ""}):
            for module in self.modules:
                with self.subTest(plugin=module.__name__), patch.object(
                    module, "get_driver", return_value=driver, create=True
                ), self.assertRaisesRegex(ValueError, "SAUCENAO_API_KEY"):
                    module.require_api_key()

    def test_missing_or_none_driver_value_is_not_used_as_a_key(self):
        with patch.dict(os.environ, {"SAUCENAO_API_KEY": ""}):
            for config in (SimpleNamespace(), SimpleNamespace(saucenao_api_key=None)):
                for module in self.modules:
                    with self.subTest(plugin=module.__name__, config=config), patch.object(
                        module, "get_driver", return_value=SimpleNamespace(config=config), create=True
                    ), self.assertRaisesRegex(ValueError, "SAUCENAO_API_KEY"):
                        module.require_api_key()

    def test_uninitialized_driver_keeps_readable_setup_message(self):
        with patch.dict(os.environ, {"SAUCENAO_API_KEY": ""}):
            for module in self.modules:
                with self.subTest(plugin=module.__name__), patch.object(
                    module, "get_driver", side_effect=ValueError("not initialized"), create=True
                ), self.assertRaisesRegex(ValueError, "SAUCENAO_API_KEY"):
                    module.require_api_key()


class QueryAndSelectionTests(unittest.TestCase):
    def tearDown(self):
        search._pending.clear()

    def test_pixiv_result_filters_restricted_masked_missing_rating_and_ads(self):
        base = {"id": "12345", "title": "公开", "xRestrict": 0, "tags": ["风景"]}
        items = [base, base.copy(), {**base, "id": "2", "xRestrict": 1},
                 {**base, "id": "3", "xRestrict": 2}, {"id": "4", "title": "缺少评级"},
                 {**base, "id": "5", "isMasked": True}, {"advertisement": True},
                 {**base, "id": "6", "xRestrict": "invalid"}]
        self.assertEqual([work["id"] for work in search.public_results(items)], ["12345"])

    def test_malformed_candidate_flags_and_ids_never_appear_in_results(self):
        items = [{"id": str(i + 1), "xRestrict": value}
                 for i, value in enumerate((False, 0.4, float("inf"), None, "00"))]
        items.extend({"id": invalid, "xRestrict": 0} for invalid in ("0", "9" * 80))
        self.assertEqual(search.public_results(items), [])

    def test_copied_id_does_not_fall_back_to_position(self):
        event = group_event()
        search.remember(event, [WORK])
        for number in ("１", "＃１２３４５", "[#12345]", "【#12345】"):
            self.assertEqual(search.select(event, number), WORK)
        for number in ("#1", "0", "9" * 5000):
            with self.subTest(length=len(number)), self.assertRaisesRegex(ValueError, "序号"):
                search.select(event, number)

    def test_pixiv_rejects_invalid_search_index_numbers(self):
        for index in (5.1, float("inf"), None):
            self.assertFalse(pixiv_image_search.pixiv_candidates({"results": [
                {"header": {"index_id": index, "similarity": 100}, "data": {"pixiv_id": 123}},
            ]}))

    def test_pixiv_ai_filter(self):
        self.assertEqual(search.public_results([{"id": "1", "xRestrict": 0, "aiType": 2}], exclude_ai=True), [])

    def test_pixiv_image_results_only_accept_pixiv_index_and_strong_ids(self):
        payload = {"results": [
            {"header": {"index_id": 5, "similarity": "92.5"}, "data": {"pixiv_id": 12345}},
            {"header": {"index_id": 5, "similarity": "90"}, "data": {"pixiv_id": 12345}},
            {"header": {"index_id": 9, "similarity": "99"}, "data": {"pixiv_id": 99999}},
            {"header": {"index_id": 5, "similarity": "79.9"}, "data": {"pixiv_id": 77777}},
            {"header": {"index_id": 5, "similarity": "98"}, "data": {"pixiv_id": "bad"}},
        ]}
        self.assertEqual(pixiv_image_search.pixiv_candidates(payload), [("12345", 92.5)])

    def test_pixiv_image_segment_accepts_attachment_and_reply(self):
        image = MessageSegment.image("https://example.invalid/image.jpg")
        attached = group_event(text="/pixivai")
        attached.message += image
        self.assertEqual(pixiv_image_search.image_segment(attached), image)
        quoted = group_event(text="/pixivai")
        quoted.reply = Mock(message=Message(image))
        self.assertEqual(pixiv_image_search.image_segment(quoted), image)

    def test_pixiv_selection_is_isolated_by_group_and_user(self):
        event = group_event()
        search.remember(event, [WORK])
        self.assertEqual(search.select(event, "1"), WORK)
        self.assertEqual(search.select(event, "12345"), WORK)
        for other in (group_event(user=2), group_event(group=200)):
            with self.assertRaises(ValueError):
                search.select(other, "1")
        with self.assertRaises(ValueError):
            search.select(event, "2")

    def test_expired_selection_is_removed(self):
        event = group_event()
        search.remember(event, [WORK])
        search._pending[search.chat_key(event)]["expires"] = time.monotonic() - 1
        with self.assertRaises(ValueError):
            search.select(event, "1")
        self.assertNotIn(search.chat_key(event), search._pending)

    def test_natural_pixiv_query_does_not_take_over_commands_or_links(self):
        self.assertTrue(search_handlers._is_pixiv_query(group_event(text="帮我在P站找风景插画")))
        self.assertTrue(search_handlers._is_pixiv_query(group_event(text="推荐 Pixiv 漫画")))
        for text in ("找张插画", "/翻译 推荐 Pixiv 插画", "看看 https://www.pixiv.net/artworks/12345", "Pixiv是什么"):
            self.assertFalse(search_handlers._is_pixiv_query(group_event(text=text)))

    def test_model_loader_prefers_named_complete_config(self):
        with patch.object(search_model, "load_json", return_value=[{**MODEL, "command": "other"}, MODEL]):
            self.assertEqual(search_model.load_search_model("demo"), MODEL)
        with patch.object(search_model, "load_json", side_effect=ValueError("sensitive test fragment")):
            with self.assertRaises(ValueError) as caught:
                search_model.load_search_model("demo")
            self.assertNotIn("sensitive", str(caught.exception))


class SearchToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.client.__aenter__.return_value = self.client
        self.enterContext(patch.object(llm.httpx, "AsyncClient", return_value=self.client))
        self.pixiv = self.enterContext(patch.object(search, "search_artworks"))

    async def test_multiple_pixiv_calls_are_capped_even_in_a_single_round(self):
        calls = [tool_call({"query": str(i)})["tool_calls"][0] for i in range(5)]
        self.client.post.return_value = response({"tool_calls": calls})
        self.pixiv.side_effect = [[WORK], []]
        with patch.object(llm.config, "MAX_SEARCH_ROUNDS", 2):
            text, works = await llm._run_search(MODEL, "示例")
        self.assertEqual(self.pixiv.await_count, 2)
        self.assertEqual(works, [WORK])
        self.assertIn("搜索标签：0", text)
        self.client.post.assert_awaited_once()

    async def test_malformed_pixiv_message_cannot_override_fallback_policy(self):
        self.client.post.return_value = response({"tool_calls": [False]})
        with patch.object(llm, "load_search_models", return_value=[MODEL]):
            with self.assertRaisesRegex(ValueError, "格式异常"):
                await llm.run_search("示例")
        self.pixiv.assert_not_awaited()
        self.client.post.assert_awaited_once()


class SearchRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_pixiv_image_request_uses_pixiv_index(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = Mock(status_code=200)
        client.post.return_value.json.return_value = {"header": {"status": 0}, "results": [
            {"header": {"index_id": 5, "similarity": "95"}, "data": {"pixiv_id": 12345}},
        ]}
        with patch.object(pixiv_image_search, "require_api_key", return_value="test-only"), \
                patch.object(pixiv_image_search, "_get_image_bytes", new_callable=AsyncMock, return_value=b"image"), \
                patch.object(pixiv_image_search, "_prepare_image", return_value=b"jpeg"), \
                patch.object(pixiv_image_search.saucenao.httpx, "AsyncClient", return_value=client), \
                patch.object(pixiv_image_search, "first_available_proxy", return_value=""):
            candidates = await pixiv_image_search.search_by_image(Mock(), Mock())
        self.assertEqual(candidates, [("12345", 95.0)])
        self.assertEqual(client.post.call_args.kwargs["data"]["db"], "5")

    async def test_pixiv_image_rejects_untrusted_local_path_and_url(self):
        with patch.object(pixiv_image_search.saucenao.httpx, "AsyncClient") as client:
            self.assertIsNone(await pixiv_image_search._resolve_ref("file:///private/key.txt"))
            self.assertIsNone(await pixiv_image_search._resolve_ref("https://example.invalid/image.jpg"))
            client.assert_not_called()

    async def test_pixivai_image_verifies_work_before_sending(self):
        event = group_event(text="/pixivai")
        event.message += MessageSegment.image("https://example.invalid/image.jpg")
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        info = {"id": "12345", "title": "公开作品", "images": []}
        with patch.object(pixiv_image_search, "search_by_image", new_callable=AsyncMock,
                          return_value=[("99999", 99.0), ("12345", 94.0)]), \
                patch.object(parser, "fetch_illust", new_callable=AsyncMock,
                             side_effect=[ValueError("受限"), info]) as fetch, \
                patch.object(parser, "send_forward", new_callable=AsyncMock) as send:
            with self.assertRaises(FinishedException):
                await search_handlers.handle_pixivai(Mock(), event, matcher, Message())
        self.assertEqual(fetch.await_count, 2)
        matcher.send.assert_not_awaited()
        send.assert_awaited_once()

    async def test_pixiv_request_encodes_tags_and_forces_safe_search(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        resp = Mock(status_code=200)
        resp.json.return_value = {"error": False, "body": {"illustManga": {"data": [{"id": "12345", "xRestrict": 0}]}}}
        client.get.return_value = resp
        with patch.object(search.httpx, "AsyncClient", return_value=client), patch.object(parser, "_proxy_kwargs", return_value={}):
            works = await search.search_artworks("初音ミク 風景", exclude_ai=True)
        self.assertEqual(works[0]["id"], "12345")
        self.assertNotIn(" ", client.get.call_args.args[0])
        params = client.get.call_args.kwargs["params"]
        self.assertEqual(params["mode"], "safe")
        self.assertEqual(params["ai_type"], "1")

    async def test_invalid_search_params_never_reach_network(self):
        with patch.object(search.httpx, "AsyncClient") as client:
            for kwargs in ({"page": 0}, {"page": True}, {"order": "popular"}, {"match_mode": "all"}, {"exclude_ai": "yes"}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    await search.search_artworks("風景", **kwargs)
            client.assert_not_called()

    async def test_search_format_error_is_reported(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = Mock(status_code=200)
        client.get.return_value.json.return_value = {"body": {"unexpected": []}}
        with patch.object(search.httpx, "AsyncClient", return_value=client), patch.object(parser, "_proxy_kwargs", return_value={}):
            with self.assertRaisesRegex(ValueError, "格式异常"):
                await search.search_artworks("風景")

    async def test_model_tool_results_are_real_and_no_extra_model_request(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = response(tool_call({"query": "初音ミク", "exclude_ai": True}))
        with patch.object(llm, "load_search_models", return_value=[MODEL]), patch.object(llm.httpx, "AsyncClient", return_value=client), patch.object(search, "search_artworks", new_callable=AsyncMock, return_value=[WORK]) as search_api:
            explanation, works = await llm.run_search("找初音的图，不要 AI")
        self.assertEqual(works, [WORK])
        self.assertIn("初音ミク", explanation)
        self.assertIn("排除 AI", explanation)
        self.assertEqual(client.post.await_count, 1)
        search_api.assert_awaited_once_with(query="初音ミク", exclude_ai=True)

    async def test_empty_search_can_retry_with_broader_tag(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.side_effect = [response(tool_call({"query": "rare tag"})), response(tool_call({"query": "風景"}))]
        with patch.object(llm, "load_search_models", return_value=[MODEL]), patch.object(llm.httpx, "AsyncClient", return_value=client), patch.object(search, "search_artworks", new_callable=AsyncMock, side_effect=[[], [WORK]]):
            explanation, works = await llm.run_search("找稀有风景")
        self.assertEqual(works, [WORK])
        self.assertIn("風景", explanation)
        self.assertEqual(client.post.await_count, 2)

    async def test_model_without_tool_call_cannot_invent_a_list(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = response({"content": "1. 虚构作品 #999999"})
        with patch.object(llm, "load_search_models", return_value=[MODEL]), patch.object(llm.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ValueError, "没有调用搜索工具"):
                await llm.run_search("找风景")

    async def test_unknown_tool_is_not_executed_and_rounds_are_bounded(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = response(tool_call({}, name="download_anything"))
        with patch.object(llm, "load_search_models", return_value=[MODEL]), patch.object(llm.httpx, "AsyncClient", return_value=client), patch.object(search, "search_artworks", new_callable=AsyncMock) as search_api:
            with self.assertRaises(ValueError):
                await llm.run_search("找风景")
        search_api.assert_not_awaited()
        self.assertEqual(client.post.await_count, llm.config.MAX_SEARCH_ROUNDS)

    async def test_model_error_body_is_not_exposed(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = Mock(status_code=401, text="sensitive fragment")
        with patch.object(llm, "load_search_models", return_value=[MODEL]), patch.object(llm.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(ValueError) as caught:
                await llm.run_search("找风景")
        self.assertNotIn("sensitive", str(caught.exception))

    async def test_selected_restricted_work_never_sends_images(self):
        event = group_event()
        search.remember(event, [WORK])
        matcher = Mock(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        try:
            with patch.object(parser, "fetch_illust", new_callable=AsyncMock, side_effect=ValueError("该作品受限")), patch.object(parser, "send_forward", new_callable=AsyncMock) as send:
                with self.assertRaises(FinishedException):
                    await search_handlers._show_work(Mock(), event, matcher, "1")
                send.assert_not_awaited()
                matcher.send.assert_not_awaited()
                matcher.finish.assert_awaited_once()
                self.assertTrue(matcher.finish.await_args.args[0].startswith("该作品受限\n"))
        finally:
            search._pending.clear()

    async def test_failed_new_search_discards_old_selection(self):
        event = group_event()
        search.remember(event, [WORK])
        matcher = Mock(finish=AsyncMock(side_effect=FinishedException))
        with patch.object(search, "search_artworks", new_callable=AsyncMock, side_effect=ValueError("访问限制")):
            with self.assertRaises(FinishedException):
                await search_handlers._run_search(event, matcher, "風景", use_ai=False)
        self.assertNotIn(search.chat_key(event), search._pending)

    async def test_newer_query_started_during_delivery_keeps_its_selection(self):
        event = group_event()
        newer = {**WORK, "id": "77"}
        async def before_sent(*args):
            ticket = search.new_request(event)
            await ticket.finish(Mock(finish=AsyncMock()), "后发清单", lambda: search.remember(event, [newer]))
            raise FinishedException
        with patch.object(search, "_pending", {}), patch.object(search, "search_artworks", return_value=[WORK]):
            matcher = Mock(finish=AsyncMock(side_effect=before_sent))
            with self.assertRaises(FinishedException):
                await search_handlers._run_search(event, matcher, "示例", use_ai=False)
            self.assertEqual(search.select(event, "1"), newer)

    async def test_failed_delivery_never_leaves_invisible_selection(self):
        event = group_event()
        matcher = Mock(finish=AsyncMock(side_effect=OSError))
        with (
            patch.object(search, "_pending", {}),
            patch.object(search, "search_artworks", return_value=[WORK]),
        ):
            with self.assertRaises(OSError):
                await search_handlers._run_search(event, matcher, "示例", use_ai=False)
            self.assertFalse(search._pending)


if __name__ == "__main__":
    unittest.main()
