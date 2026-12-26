"""CC 生图的工具边界、需求传递、看图核对和有限重试，全部使用合成图片。"""

import asyncio
import json
import os
import unittest
from io import BytesIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import nonebot
from mcp.server.fastmcp import FastMCP
from nonebot.adapters.onebot.v11 import Adapter, Message
from nonebot.exception import FinishedException
from PIL import Image

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.plugins.ai_chat import cc_imagine, cc_sticker_sandbox as sandbox, handlers, llm
from tests.test_ai_chat_mentions import group_event
from tests.test_cc_sticker import private_event


def image(color):
    output = BytesIO()
    Image.new("RGB", (32, 32), color).save(output, format="PNG")
    return output.getvalue(), "image/png"


def selection(image_id="1", matches=True):
    return json.dumps({"subtype": "success", "result": json.dumps({
        "image_id": image_id, "matches": matches, "issues": "",
    })}).encode()


class CCImagineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        review = patch.object(cc_imagine, "_review_image", return_value={"matches": True, "observed": "合成图片", "issues": ""})
        review.start()
        self.addCleanup(review.stop)

    async def test_original_references_previous_image_and_two_attempt_limit(self):
        reference, first, second = image("red"), image("blue"), image("green")
        job = cc_imagine._ImageJob([reference], scene="一只猫", request="画一只猫")
        with patch.object(llm, "imagine_image", side_effect=[first, second]) as draw:
            await job.generate("一只猫在左边")
            await job.generate("保留猫，把背景改白", base="previous")
            with self.assertRaises(ValueError):
                await job.generate("第三次")
        self.assertEqual(draw.await_count, 2)
        self.assertEqual(draw.await_args_list[0].kwargs["images"], [reference])
        self.assertEqual(draw.await_args_list[1].kwargs["images"], [first])
        with self.assertRaises(ValueError):
            job.selected_image(selection("2"))
        job.image_data[job.previews["2"]] = True
        self.assertEqual(job.selected_image(selection("2")), second)
        job.reviews["2"]["matches"] = False
        with self.assertRaises(llm.ImagineError):
            job.selected_image(selection("2", matches=True))
        with self.assertRaises(ValueError):
            job.selected_image(selection("invented"))
        with self.assertRaises(llm.ImagineError):
            job.selected_image(selection("2", matches=False))

    async def test_failed_generation_is_counted_towards_limit(self):
        job = cc_imagine._ImageJob([], scene="一只猫", request="画一只猫")
        with patch.object(llm, "imagine_image", side_effect=llm.ImagineError("上游超时")) as draw:
            for _ in range(3):
                with self.assertRaises(ValueError):
                    await job.generate("一只猫")
        self.assertEqual(draw.await_count, 2)

    async def test_only_real_seen_and_independently_verified_single_image_can_repair_bad_id(self):
        job = cc_imagine._ImageJob([], scene="一只猫", request="画一只猫")
        actual = image("blue")
        with patch.object(llm, "imagine_image", return_value=actual):
            await job.generate("一只猫")
        with self.assertRaises(ValueError):
            job.selected_image(selection("invented"))
        job.image_data[job.previews["1"]] = True
        self.assertEqual(job.selected_image(selection("invented")), actual)
        with self.assertRaises(ValueError):
            job.selected_image(selection("invented", matches=False))
        job.reviews["1"]["matches"] = False
        with self.assertRaises(ValueError):
            job.selected_image(selection("invented"))

    async def test_cc_receives_original_constraints_and_cannot_trigger_extra_fallback(self):
        request = "画两只猫，左边黑色右边白色，牌子写‘你好’，不要加第三只"
        generated = image("blue")

        async def agent(command, text, inputs, work, mcp, **kwargs):
            self.assertEqual(json.loads(text)["request"], request)
            self.assertEqual(kwargs["allowed_tools"], cc_imagine._TOOLS)
            self.assertIn("--tools", command)
            self.assertNotIn("Bash", command)
            result = await mcp.call_tool("generate", {"prompt": request})
            self.assertIsInstance(result, list)
            text = "".join(block.text for block in result if block.type == "text")
            self.assertLess(len(text), 1000)
            self.assertNotIn('"data"', text)
            raise TimeoutError()

        with (
            TemporaryDirectory() as temp,
            patch.object(sandbox, "JOBS", temp),
            patch.object(sandbox, "available", return_value=True),
            patch.object(sandbox, "run_agent", side_effect=agent),
            patch.object(llm, "imagine_image", return_value=generated) as draw,
        ):
            with self.assertRaises(llm.ImagineError):
                await cc_imagine.generate("两只猫", request)
        draw.assert_awaited_once()

    async def test_unavailable_sandbox_uses_existing_image_endpoint(self):
        reference = image("red")
        with (
            patch.object(sandbox, "available", return_value=False),
            patch.object(llm, "imagine_image", return_value=image("blue")) as draw,
        ):
            await cc_imagine.generate("把文字改成小", "把文字改成小", [reference])
        self.assertIn("把文字改成小", draw.await_args.args[0])
        self.assertEqual(draw.await_args.kwargs["images"], [reference])

    async def test_direct_fallback_rejects_an_image_with_the_wrong_subject(self):
        with (
            patch.object(sandbox, "available", return_value=False),
            patch.object(llm, "imagine_image", return_value=image("blue")),
            patch.object(cc_imagine, "_review_image", return_value={"matches": False, "observed": "秋天湖景", "issues": "没有鸡爪"}),
        ):
            with self.assertRaises(llm.ImagineError):
                await cc_imagine.generate("鸡爪", "那你画个图给我看看")

    async def test_natural_followup_passes_the_conversation_subject_to_cc(self):
        request = "那你画个图给我看看"
        event = private_event(request)
        session = handlers._history_session_id(event, use_persona=True)
        history = {session: {cc_imagine.config.HISTORY_KEY: [
            {"role": "user", "content": "我问你，鸡爪长什么样"},
            {"role": "assistant", "content": "三根趾往前弯，皮皱，熟了发黄发亮"},
        ]}}
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with (
            patch.object(cc_imagine.config, "_history", history),
            patch.object(handlers, "_start_thinking_hint", return_value=None),
            patch.object(handlers, "_get_imagine_pending", return_value=None),
            patch.object(handlers, "_record_imagine_turn", new_callable=AsyncMock),
            patch.object(handlers, "_remember_imagine_prompt"),
            patch.object(handlers, "_generate_reply", return_value=handlers.ChatResult(reply="给你画一张")),
            patch.object(cc_imagine, "generate", return_value=image("blue")) as generate,
        ):
            with self.assertRaises(FinishedException):
                await handlers._chat(object(), event, matcher, {}, request, "")
        self.assertIn("鸡爪", generate.await_args.args[0])
        self.assertEqual(generate.await_args.args[1], request)
        self.assertEqual(generate.await_args.kwargs["context"], history[session][cc_imagine.config.HISTORY_KEY])

    async def test_cc_and_independent_review_receive_context_to_resolve_a_bad_local_hint(self):
        context = [
            {"role": "user", "content": "鸡爪长什么样，画的时候要用线稿"},
            {"role": "assistant", "content": "表面有鳞片，前面三趾，后面还有一趾"},
        ]

        async def agent(command, text, inputs, work, mcp, **kwargs):
            payload = json.loads(text)
            self.assertEqual(payload["scene_hint"], "图给我")
            self.assertEqual(payload["conversation"], context)
            result = await mcp.call_tool("generate", {"prompt": "鸡爪的黑白线稿"})
            preview = next(block.data for block in result if block.type == "image")
            kwargs["image_data"][preview] = True
            return selection()

        with (
            TemporaryDirectory() as temp,
            patch.object(sandbox, "JOBS", temp),
            patch.object(sandbox, "available", return_value=True),
            patch.object(sandbox, "run_agent", side_effect=agent),
            patch.object(llm, "imagine_image", return_value=image("blue")),
            patch.object(cc_imagine, "_review_image", return_value={"matches": True, "observed": "鸡爪线稿", "issues": ""}) as review,
        ):
            await cc_imagine.generate("图给我", "那你画个图给我看看", context=context)
        self.assertEqual(review.await_args.args[-1], context)

    def test_group_context_marks_the_current_speaker(self):
        event = group_event("那你画个图给我看看", user=101)
        session = handlers._history_session_id(event, use_persona=True)
        history = {session: {cc_imagine.config.HISTORY_KEY: [
            {"role": "user", "content": "我说的是猫", "user_id": "202"},
            {"role": "assistant", "content": "猫有胡须"},
            {"role": "user", "content": "我问的是鸡爪", "user_id": "101"},
        ]}}
        with patch.object(cc_imagine.config, "_history", history):
            context = handlers._recent_imagine_context(event, use_persona=True)
        self.assertEqual(context[0]["speaker"], "other_user")
        self.assertEqual(context[2]["speaker"], "current_user")

    async def test_natural_chat_and_imagine_command_use_cc(self):
        request = "把这张图的背景改成蓝色"
        event = group_event(request)
        reference = image("red")
        for entry in ("natural", "command"):
            with self.subTest(entry=entry):
                matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
                with (
                    patch.multiple(handlers, _start_thinking_hint=Mock(return_value=None),
                                   _get_imagine_pending=Mock(return_value=None),
                                   _recent_imagine_topic=Mock(return_value=None),
                                   _remember_imagine_prompt=Mock(), _record_imagine_turn=AsyncMock()),
                    patch.object(handlers.message_parser, "collect_source_images", return_value=[reference]),
                    patch.object(handlers.cc_imagine, "generate", return_value=image("blue")) as generate,
                ):
                    with self.assertRaises(FinishedException):
                        if entry == "natural":
                            await handlers._chat(object(), event, matcher, {}, request, "", images=[reference])
                        else:
                            await handlers.handle_imagine(object(), event, matcher, Message(request))
                self.assertIn(request, generate.await_args.args)
                self.assertEqual(generate.await_args.kwargs["images"], [reference])
                self.assertEqual(matcher.send.await_count, 1)


class CCImageRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 视觉回复由各用例提供。隔离模型注册表，不依赖私有 models.json。
        models = {"grok": {"command": "grok", "model": "fixture", "base_url": "https://model.invalid/v1"}}
        self.enterContext(patch.object(cc_imagine.model_routing, "available_models", return_value=models))

    async def test_plain_yuuka_request_restarts_after_missing_identity_features(self):
        request = "画个BA的早濑优香"
        job = cc_imagine._ImageJob([], scene="BA的早濑优香", request=request)
        wrong = image("blue")
        correct = image("purple")
        reviews = [
            {"matches": True, "observed": "浅蓝色散发，没有光环", "issues": ""},
            {"matches": True, "observed": "深蓝散发、普通环和深蓝西装", "issues": "",
             "traits": {"hair": False, "halo": True, "uniform": True}},
            {"matches": True, "observed": "深色双马尾、蓝色光环、白袖校服", "issues": "",
             "traits": {"hair": True, "halo": True, "uniform": True}},
        ]
        with (
            patch.object(llm, "imagine_image", side_effect=[wrong, correct]) as draw,
            patch.object(llm, "call_model", side_effect=[llm.ModelReply(content=json.dumps(review))
                                                        for review in reviews]) as compare,
        ):
            old_result = await cc_imagine._review_image(request, request, "fixture", [])
            self.assertFalse(old_result["matches"])
            await job.generate("优香，校服")
            job.image_data[job.previews["1"]] = True
            with self.assertRaisesRegex(llm.ImagineError, "没对上"):
                job.selected_image(selection())
            generation = draw.await_args.args[0]
            self.assertIn("Hayase Yuuka", generation)
            self.assertIn("马尾", generation)
            await job.generate("重新画，脸朝前", base="previous")
            self.assertIsNone(draw.await_args.kwargs["images"])
            job.image_data[job.previews["2"]] = True
            self.assertEqual(job.selected_image(selection("2")), correct)
        review_text = compare.await_args.args[1][-1]["content"][0]["text"]
        self.assertEqual(set(json.loads(review_text)["character_traits"]), {"hair", "halo", "uniform"})
        self.assertFalse(cc_imagine._character_traits("画个运动服版的早濑优香", []))
        self.assertFalse(cc_imagine._character_traits(request, [wrong]))

    async def test_independent_review_compares_actual_image_with_conversation_subject(self):
        reply = llm.ModelReply(content='{"matches":false,"observed":"湖泊和秋天树林","issues":"缺少鸡爪"}')
        with patch.object(llm, "call_model", return_value=reply) as call:
            result = await cc_imagine._review_image("鸡爪", "那你画个图给我看看", "fixture", [])
        self.assertFalse(result["matches"])
        content = call.await_args.args[1][-1]["content"]
        self.assertIn("鸡爪", content[0]["text"])
        self.assertEqual(content[-1]["type"], "image_url")
        self.assertEqual(content[-1]["image_url"]["url"], "data:image/jpeg;base64,fixture")

    async def test_relay_only_allows_host_images_and_marks_successful_review(self):
        preview = cc_imagine._preview(image("blue")[0])
        known = {preview: False}
        body = {"model": sandbox.MODEL, "messages": [{"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": "call1", "content": [{
                "type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": preview},
            }],
        }]}], "tools": [{"name": cc_imagine._TOOLS[1], "input_schema": {"type": "object"}}], "max_tokens": 9999}
        calls = []

        def upstream(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["max_tokens"], 1536)
            self.assertTrue(payload["messages"][-1]["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
            calls.append(payload)
            return httpx.Response(200, json={"id": "mock", "choices": [{"message": {"content": "checked"}}]})

        original_client = httpx.AsyncClient
        mcp = FastMCP("qq_image", stateless_http=True, json_response=True)
        # 本用例验证转发边界。外部转换脚本不随仓库分发，构造最小的测试适配器。
        def convert(request):
            source = request["messages"][0]["content"][0]["content"][0]["source"]
            url = f"data:{source['media_type']};base64,{source['data']}"
            return {"model": request["model"], "max_tokens": request["max_tokens"],
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]}

        bridge = SimpleNamespace(to_openai=convert, to_anthropic=lambda response: response)
        loader = Mock()
        loader.module_from_spec.return_value = bridge
        with (
            patch.object(sandbox, "importlib", SimpleNamespace(util=loader)),
            patch.object(sandbox, "_credential", return_value="synthetic-key"),
        ):
            sandbox._add_model_route(mcp, "session", cc_imagine._TOOLS, 3, 1536, known)
        async with original_client(transport=httpx.ASGITransport(app=mcp.streamable_http_app()), base_url="http://test") as client:
            with patch.object(sandbox.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(upstream), **kwargs)):
                response = await client.post("/v1/messages", json=body, headers={"x-api-key": "session"})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(known[preview])
                body["messages"][0]["content"][0]["content"][0]["source"] = {"type": "url", "url": "http://localhost/secret"}
                response = await client.post("/v1/messages", json=body, headers={"x-api-key": "session"})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(len(calls), 1)


@unittest.skipUnless(os.environ.get("CC_IMAGE_SMOKE") == "1", "需显式启用本机真实 CC 容器，模型和生图仍全部模拟")
class CCImageContainerSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_cc_views_references_generates_reviews_and_corrects(self):
        reference, first, second = image("red"), image("blue"), image("green")
        calls = []
        reviews = []

        def upstream(request):
            payload = json.loads(request.content)
            if not payload.get("tools"):
                reviews.append(payload)
                review = {"matches": len(reviews) == 2, "observed": "合成图", "issues": "" if len(reviews) == 2 else "主体不符"}
                return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(review)}}]})
            names = {tool["function"]["name"] for tool in payload["tools"]}
            self.assertEqual(names, set(cc_imagine._TOOLS))
            step = len(calls)
            calls.append(payload)
            for message in payload["messages"]:
                if message["role"] == "tool":
                    self.assertLess(len(message["content"]), 2000)
                    self.assertNotIn('"mimeType"', message["content"])
            if step:
                image_parts = [
                    part for message in payload["messages"]
                    if isinstance(message.get("content"), list)
                    for part in message["content"] if part["type"] == "image_url"
                ]
                self.assertTrue(image_parts)
            if step < 3:
                name = cc_imagine._TOOLS[0] if step == 0 else cc_imagine._TOOLS[1]
                arguments = {} if step == 0 else {"prompt": "exact test scene", "base": "original" if step == 1 else "previous"}
                message = {"tool_calls": [{"id": f"call{step}", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
            else:
                message = {"content": '{"image_id":"2","matches":true,"issues":""}'}
            return httpx.Response(200, json={"id": f"mock{step}", "choices": [{"message": message}]})

        original_client = httpx.AsyncClient
        with (
            patch.object(sandbox, "_credential", return_value="synthetic-key"),
            patch.object(sandbox.httpx, "AsyncClient", side_effect=lambda **kwargs: original_client(transport=httpx.MockTransport(upstream), **kwargs)),
            patch.object(llm, "imagine_image", side_effect=[first, second]) as draw,
        ):
            result = await asyncio.wait_for(cc_imagine.generate("一只猫", "画一只猫，保持参考图颜色", [reference]), timeout=45)
        self.assertEqual(result, second)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(reviews), 2)
        self.assertEqual(draw.await_args_list[0].kwargs["images"], [reference])
        self.assertEqual(draw.await_args_list[1].kwargs["images"], [first])
