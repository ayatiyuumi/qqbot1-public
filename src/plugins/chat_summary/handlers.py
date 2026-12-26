"""chat_summary 的命令注册与总结逻辑。

集中放：调用 AI 模型做总结、触发规则，以及「旁听记录」「他们在聊什么」「/总结」
三个响应器的注册。

数据流：旁听器记录文字 → 触发问句或 /总结 → 选取记录 → 模型总结 → QQ 回复。
导入时注册三个响应器，旁听器不拦消息，总结入口接管命中的问句。
_call_llm 返回总结或可读的失败提示，_get_summary 负责样本数量和字符上限。
"""
from src.bot_core.interaction_text import cute_reply, literal_message

from src.bot_core.content_summary import chat_complete

# on_command / on_message：注册命令 / 消息响应器
# GroupMessageEvent：群消息事件（判断是否群聊、取群号）
from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent
from nonebot.matcher import Matcher

from . import config, context


# 调用 AI 模型做总结

async def _call_llm(chat_text: str) -> str:
    """把群聊记录发给模型，返回总结文本。"""
    result = await chat_complete(
        [
            {"role": "system", "content": config.SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": chat_text},
        ],
        model_command=config.DEFAULT_MODEL_COMMAND,
        models_file=config._MODELS_FILE,
        log_tag="chat-summary",
    )
    return result or cute_reply("总结失败：暂时没有可用的 AI 模型，稍后再试。", "error")


# 第一部分：旁听记录（对每条群消息都跑，但不拦截、不影响其它插件）

# priority=1：尽量排在最前面，先把消息记下来（其它插件再处理也不受影响）。
# block=False：本插件只「旁听」，处理完不拦住后续插件。
recorder = on_message(priority=1, block=False)


@recorder.handle()
async def handle_record(event: MessageEvent):
    # 机器人自己的消息不记（总结的是「群友」在聊什么）
    if event.user_id == event.self_id:
        return
    # 只在群聊里旁听
    if not isinstance(event, GroupMessageEvent):
        return
    context._record(event)


# 第二部分：总结触发
# 群里无需 @ 机器人，直接说「他们在聊什么 / 说些什么」即可；
# 私聊里说同样的话会拦下来给一句引导，避免普通 AI 对话瞎编。

def _rule_trigger(event: MessageEvent) -> bool:
    """触发规则：消息文字匹配「询问群聊内容」的问句即可。"""
    return context._is_trigger_text(event.get_plaintext().strip())


# priority=9：排在旁听(1)之后、AI 自然对话(20)和链接解析(10)之前；
# block=True：命中后拦住后续插件，避免这条问话又被普通 AI 对话重复处理。
summary = on_message(rule=_rule_trigger, priority=9, block=True)


async def _get_summary(group_id: int) -> str:
    """把某个群最近的消息交给 AI，返回总结文本。"""
    lines = context.recent_lines(group_id)
    if lines is None:
        return cute_reply("大家最近还没怎么聊天呢～", "info")
    if len(lines) < config.MIN_MESSAGES:
        return cute_reply("最近的群聊消息还不够，等大家多聊几句再来总结。", "info")

    return await _call_llm("\n".join(lines))


@summary.handle()
async def handle_summary(event: MessageEvent, matcher: Matcher):
    if isinstance(event, GroupMessageEvent):
        await matcher.finish(literal_message(await _get_summary(event.group_id)))

    # 私聊里没有「当前群」这个上下文，给一句引导，避免普通 AI 对话瞎编
    await matcher.finish(
        cute_reply("群聊总结只能在群里使用。发送 /总结，或直接问“他们在聊什么”。", "usage")
    )


# 第三部分：显式命令 /总结（和「他们在聊什么」等价，方便喜欢用命令的人）

summary_cmd = on_command(
    "总结",
    aliases={"summary", "群聊总结", "说什么", "聊什么"},
    priority=5,
    block=True,
)


@summary_cmd.handle()
async def handle_summary_cmd(event: MessageEvent, matcher: Matcher):
    """私聊也要接到此命令，才能说明为何没有群聊总结。"""
    await handle_summary(event, matcher)
