"""独立指令真实图片分支：全部模型、图片生成及 QQ API 均模拟。"""

import base64
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Message, MessageSegment, PrivateMessageEvent
from nonebot.adapters.onebot.v11.bot import _check_reply
from nonebot.exception import FinishedException
from nonebot.matcher import matchers

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from tests.model_fixtures import model_fixtures

with model_fixtures():
    from src.plugins.ai_chat import command_images, config, group_context, handlers, plus_chat
from tests.test_ai_chat_mentions import group_event, member_bot


def command(name):
    model = next(m for m in config._MODELS if m['command'] == name)
    return next(dep.call for matcher in matchers[5] for dep in matcher.handlers
                if dep.call.__name__ == '_handler' and dep.call.__defaults__[-1] is model)


class GrokCommandGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_grok_returns_image_without_text_model_or_history(self):
        args = Message('画个早濑优香')
        event = group_event(Message('/grok ') + args)
        event.reply = SimpleNamespace(message=Message('旧主体，不应读取'))
        bot = member_bot()
        bot.self_id = event.self_id
        async def send(message, **kwargs):
            group_context.note_own_send(bot, 'send_group_msg', {'message': Message(message),
                'group_id': event.group_id}, {'message_id': 1})
        matcher = SimpleNamespace(send=AsyncMock(side_effect=send), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock,
                          return_value=(b'generated-by-grok', 'image/png')) as generate, \
             patch.object(handlers.llm, 'call_model', new_callable=AsyncMock) as text, \
             patch.object(config, 'save_history') as save, \
             patch.object(group_context, '_group_buffer', {}) as buffer:
            with self.assertRaises(FinishedException):
                await command('grok')(bot, event, matcher, args)
            self.assertEqual(buffer, {})
        generate.assert_awaited_once_with('早濑优香', '画个早濑优香', images=None)
        text.assert_not_awaited()
        save.assert_not_called()
        image = matcher.send.await_args.args[0]
        self.assertEqual(image.type, 'image')
        self.assertEqual(image.data['file'], 'base64://' + base64.b64encode(b'generated-by-grok').decode())

    async def test_edit_only_receives_direct_current_images(self):
        args = Message('把这张图改成油画 ') + MessageSegment.image('https://example.invalid/current.png')
        event = group_event(Message('/grok ') + args)
        event.reply = SimpleNamespace(message=MessageSegment.image('https://example.invalid/old.png'))
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        current = (b'current-only', 'image/png')
        with patch.object(handlers.message_parser.vision, 'prepare_image', new_callable=AsyncMock,
                          return_value=current) as prepare, \
             patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock,
                          return_value=(b'image', 'image/png')) as generate:
            with self.assertRaises(FinishedException):
                await command('grok')(member_bot(), event, matcher, args)
        prepare.assert_awaited_once()
        self.assertEqual(prepare.await_args.args[1], args[-1])
        self.assertEqual(generate.await_args.kwargs, {'images': [current]})

    async def test_failure_never_falls_back_to_ascii_or_other_model(self):
        for exc in (handlers.llm.ImagineError('这次没能生成图片。', detail='synthetic-private-error'),
                    ValueError('synthetic-private-error')):
            with self.subTest(error=type(exc).__name__):
                matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
                with patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock, side_effect=exc), \
                     patch.object(handlers.llm, 'call_model', new_callable=AsyncMock) as model:
                    with self.assertRaises(FinishedException):
                        await command('grok')(member_bot(), group_event('/grok 画只猫'), matcher, Message('画只猫'))
                model.assert_not_awaited()
                matcher.send.assert_not_awaited()
                self.assertNotIn('synthetic-private-error', str(matcher.finish.await_args.args[0]))

    async def test_bare_request_does_not_reuse_previous_subject(self):
        matcher = SimpleNamespace(send=AsyncMock(), finish=AsyncMock(side_effect=FinishedException))
        with patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock) as generate, \
             patch.object(handlers.llm, 'call_model', new_callable=AsyncMock) as model:
            with self.assertRaises(FinishedException):
                await command('grok')(member_bot(), group_event('/grok 画个图'), matcher, Message('画个图'))
        self.assertIn('这次想画什么', str(matcher.finish.await_args.args[0]))
        generate.assert_not_awaited()
        model.assert_not_awaited()

    async def test_other_models_are_not_substituted_with_grok(self):
        with patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock) as generate:
            for name in ('gemini', 'deepseek', 'claude'):
                self.assertIsNone(await command_images.generate({'command': name}, '画只猫'))
        generate.assert_not_awaited()

    def test_explicit_text_art_stays_text_but_negative_constraint_does_not(self):
        self.assertIsNone(command_images.drawing_request('用ASCII画一只猫'))
        self.assertIsNotNone(command_images.drawing_request('画一只猫，不要用ASCII'))

    def test_picture_requests_from_screenshot_and_bare_requests(self):
        self.assertEqual(command_images.drawing_request('给我一张早濑优香的图片'), ('早濑优香', False))
        self.assertEqual(command_images.drawing_request('给我一张猫的图片，不要用ASCII'), ('猫', False))
        self.assertEqual(command_images.drawing_request('给我一张图片'), (None, False))


class GPTCommandGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, args, event=None):
        event = event or PrivateMessageEvent.model_construct(user_id=123, self_id=456)
        with self.assertRaises(FinishedException):
            await plus_chat.handle_gpt(member_bot(), event, args)

    async def test_gpt_draw_returns_native_image_and_no_grok_or_text_fallback(self):
        with patch.object(plus_chat.codex_images, 'generate_image', new_callable=AsyncMock,
                          return_value=(b'native-gpt', 'image/png')) as generate, \
             patch.object(plus_chat.chatgpt_plus, 'ask', new_callable=AsyncMock) as text, \
             patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock) as grok, \
             patch.object(config, 'save_history') as save, \
             patch.object(plus_chat.gpt, 'finish', new_callable=AsyncMock, side_effect=FinishedException) as finish:
            await self.invoke(Message('画个早濑优香'))
        generate.assert_awaited_once_with('123', '画个早濑优香', [])
        self.assertEqual(finish.await_args.args[0].type, 'image')
        text.assert_not_awaited()
        grok.assert_not_awaited()
        save.assert_not_called()

    async def test_gpt_edit_only_uses_current_attached_image(self):
        args = Message('把这张图改成油画 ') + MessageSegment.image('https://example.invalid/current.png')
        event = PrivateMessageEvent.model_construct(user_id=123, self_id=456,
            reply=SimpleNamespace(message=MessageSegment.image('https://example.invalid/old.png')))
        current = (b'current-only', 'image/png')
        with patch.object(plus_chat.message_parser.vision, 'prepare_image', new_callable=AsyncMock,
                          return_value=current) as prepare, \
             patch.object(plus_chat.codex_images, 'generate_image', new_callable=AsyncMock,
                          return_value=(b'edited', 'image/png')) as generate, \
             patch.object(plus_chat.gpt, 'finish', new_callable=AsyncMock, side_effect=FinishedException):
            await self.invoke(args, event)
        prepare.assert_awaited_once()
        self.assertEqual(prepare.await_args.args[1], args[-1])
        self.assertEqual(generate.await_args.args[2], [current])

    async def test_gpt_uses_the_explicit_reply_image_without_the_quoted_text(self):
        quoted_image = MessageSegment.image('https://example.invalid/quoted.png')
        quoted = Message('被引用的文字不进入 GPT') + quoted_image
        message = MessageSegment.reply(891) + MessageSegment.text('/gpt 这是什么游戏')
        event = PrivateMessageEvent.model_construct(user_id=123, self_id=456, message=message)
        bot = SimpleNamespace(get_msg=AsyncMock(return_value={
            'time': 0, 'message_type': 'private', 'message_id': 891, 'real_id': 891,
            'sender': {'user_id': 123}, 'message': quoted,
        }))
        await _check_reply(bot, event)
        self.assertEqual(event.get_message().extract_plain_text(), '/gpt 这是什么游戏')
        bot.get_msg.assert_awaited_once_with(message_id=891)
        prepared = (b'quoted-image', 'image/png')
        with (
            patch.object(plus_chat.message_parser.vision, 'prepare_image', return_value=prepared) as prepare,
            patch.object(plus_chat.chatgpt_plus, 'ask', return_value='识图结果') as ask,
            patch.object(plus_chat.gpt, 'finish', side_effect=FinishedException) as finish,
        ):
            await self.invoke(Message('这是什么游戏'), event)
        self.assertEqual(prepare.await_args.args[1], quoted_image)
        ask.assert_awaited_once_with('123', '这是什么游戏', images=[prepared])
        self.assertEqual(str(finish.await_args.args[0]), '识图结果')

    async def test_gpt_reports_unreadable_reply_image_before_asking_model(self):
        reply = SimpleNamespace(message=Message(MessageSegment.image('https://example.invalid/expired.png')))
        event = PrivateMessageEvent.model_construct(user_id=123, self_id=456, reply=reply)
        with (
            patch.object(plus_chat.message_parser.vision, 'prepare_image', return_value=None),
            patch.object(plus_chat.chatgpt_plus, 'ask') as ask,
            patch.object(plus_chat.gpt, 'finish', side_effect=FinishedException) as finish,
        ):
            await self.invoke(Message('这是什么游戏'), event)
        ask.assert_not_awaited()
        self.assertIn('图片', str(finish.await_args.args[0]))
        self.assertIn('读取失败', str(finish.await_args.args[0]))

    async def test_gpt_generation_failure_is_terminal_and_private(self):
        error = plus_chat.codex_images.CodexImageError('GPT这次没生成成功。', 'synthetic-private-error')
        record = plus_chat.debug_trace.Trace('ai_chat')
        token = plus_chat.debug_trace._active.set(record)
        self.addCleanup(plus_chat.debug_trace._active.reset, token)
        with patch.object(plus_chat.codex_images, 'generate_image', new_callable=AsyncMock, side_effect=error), \
             patch.object(plus_chat.chatgpt_plus, 'ask', new_callable=AsyncMock) as text, \
             patch.object(command_images.cc_imagine, 'generate', new_callable=AsyncMock) as grok, \
             patch.object(plus_chat.gpt, 'finish', new_callable=AsyncMock, side_effect=FinishedException) as finish:
            await self.invoke(Message('画只猫'))
        self.assertEqual(finish.await_args.args[0], 'GPT这次没生成成功。')
        native = next(e['detail'] for e in record.entries if e['stage'] == 'gpt.image.native')
        self.assertEqual(native['detail'], 'synthetic-private-error')
        text.assert_not_awaited()
        grok.assert_not_awaited()

    async def test_plain_gpt_question_keeps_original_text_connection(self):
        with patch.object(plus_chat.chatgpt_plus, 'ask', new_callable=AsyncMock, return_value='答案') as text, \
             patch.object(plus_chat.codex_images, 'generate_image', new_callable=AsyncMock) as generate, \
             patch.object(plus_chat.gpt, 'finish', new_callable=AsyncMock, side_effect=FinishedException) as finish:
            await self.invoke(Message('一加一是多少'))
        text.assert_awaited_once_with('123', '一加一是多少')
        generate.assert_not_awaited()
        self.assertEqual(str(finish.await_args.args[0]), '答案')

    async def test_gpt_bare_draw_requests_current_description(self):
        with patch.object(plus_chat.codex_images, 'generate_image', new_callable=AsyncMock) as generate, \
             patch.object(plus_chat.gpt, 'finish', new_callable=AsyncMock, side_effect=FinishedException) as finish:
            await self.invoke(Message('画个图'))
        self.assertIn('这次想画什么', finish.await_args.args[0])
        generate.assert_not_awaited()
