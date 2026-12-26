"""维护者私聊的独立 GPT 问答和 Codex 原生 GPT 图片。"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent, MessageSegment, PrivateMessageEvent
from nonebot.params import CommandArg
from nonebot.rule import Rule

from src.bot_core import chatgpt_plus, codex_images, debug_trace, health
from src.bot_core.interaction_text import literal_message
from . import command_images, group_context, message_parser


def _private_owner(event: MessageEvent) -> bool:
    return isinstance(event, PrivateMessageEvent) and str(event.user_id) == chatgpt_plus.configured_owner()


gpt = on_command("gpt", priority=5, block=True, rule=Rule(_private_owner))


@gpt.handle()
async def handle_gpt(bot: Bot, event: PrivateMessageEvent, args: Message = CommandArg()) -> None:
    reply_message = event.reply.message if event.reply is not None else None
    collected = await message_parser.collect_model_command_input(bot, args, reply_message=reply_message)
    prompt = collected.text.strip()
    if collected.has_image_input and not collected.images:
        health.record("ai_chat", "gpt.image_input", ok=False, error="图片下载或预处理失败")
        await gpt.finish("这张图读取失败。请重新附上图片再试。")
    if not prompt and not collected.images:
        await gpt.finish("私聊发送 /gpt 问题，或 /gpt 画面描述。可以直接附图，也可以引用要看的图片。")
    if len(prompt) > 4000:
        await gpt.finish("这次问题超过 4000 个字符，请精简后再试。")
    with group_context.skip_outbound_context():
        request = command_images.drawing_request(prompt, collected.images)
        if request is not None:
            if request[0] is None:
                await gpt.finish("这次想画什么？请在本条命令里写上主体、附上参考图或引用要改的图。")
            try:
                raw, _mime = await codex_images.generate_image(str(event.user_id), prompt, collected.images)
            except chatgpt_plus.PlusError as exc:
                debug_trace.failure("gpt.image.native", exc)
                health.record("ai_chat", "gpt.image", ok=False, error=exc)
                await gpt.finish(str(exc))
                return
            except Exception as exc:
                health.record("ai_chat", "gpt.image", ok=False, error=exc)
                await gpt.finish("GPT 这次没能生成图片，稍后再试。")
                return
            health.record("ai_chat", "gpt.image")
            await gpt.finish(MessageSegment.image(raw))
            return
        try:
            if collected.images:
                answer = await chatgpt_plus.ask(str(event.user_id), prompt, images=collected.images)
            else:
                answer = await chatgpt_plus.ask(str(event.user_id), prompt)
        except chatgpt_plus.PlusError as exc:
            health.record("ai_chat", "gpt.model", ok=False, error=exc)
            await gpt.finish(str(exc))
            return
        except (ImportError, OSError) as exc:
            health.record("ai_chat", "gpt.model", ok=False, error=exc)
            await gpt.finish("本机 ChatGPT 连接组件暂时不可用，请在电脑上检查连接脚本。")
            return

        if len(answer) > 3500:
            answer = f"{answer[:3500].rstrip()}…\n回复较长，可以让 GPT 分段回答。"
        await gpt.finish(literal_message(answer))
