"""独立模型命令只提交本条文字和附图，不使用自然聊天的历史、人设或备用模型。"""

from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.matcher import Matcher

from src.bot_core import health
from src.command_catalog import split_help_text

from . import command_images, config, group_context, llm, model_turn
from .chat_imagine import imagine_user_error
from .chat_prompt import _multimodal_user_content
from .message_parser import CollectedChat


async def _answer_text(model: dict, collected: CollectedChat) -> str:
    content = _multimodal_user_content(collected.text, collected.images)
    with model_turn.track_model_call():
        result = llm.as_model_reply(await llm.call_model(
            model, [{"role": "user", "content": content}],
            thinking=config.THINKING_DEFAULT,
        ))
    return result.content or "模型没有返回文字。"


async def answer(matcher: Matcher, model: dict, collected: CollectedChat, *, reply_message: bool) -> None:
    """先判断是否为绘图请求。所有发送都跳过旁听，取消或抛错也会恢复。"""
    with group_context.skip_outbound_context():
        if not collected.text and not collected.images:
            await matcher.finish(f"用法：/{model['command']} 你想说的话", reply_message=reply_message)
            return

        try:
            generated = await command_images.generate(model, collected.text, collected.images)
        except Exception as exc:
            health.record("ai_chat", "command.image", ok=False, error=exc)
            message = imagine_user_error(exc) if isinstance(exc, llm.ImagineError) else "这次没能生成图片，稍后再试。"
            await matcher.finish(MessageSegment.text(message), reply_message=reply_message)
            return

        if generated is not None:
            health.record("ai_chat", "command.image")
            await matcher.send(MessageSegment.image(generated[0]), reply_message=reply_message)
        else:
            text = await _answer_text(model, collected)
            # CQ 码保持为纯文本。长回复只在群聊的首段引用用户。
            for index, part in enumerate(split_help_text(text)):
                await matcher.send(MessageSegment.text(part), reply_message=reply_message and index == 0)
        await matcher.finish()
