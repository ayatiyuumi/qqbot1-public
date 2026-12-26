# -*- coding: utf-8 -*-
"""旧聊天插件标记的兼容解析，不再向模型开放手动卡片插件。"""

from __future__ import annotations

import re

from src.bot_core import debug_trace


_PLUGIN_SUFFIX = re.compile(
    r"\[PLUGIN:([a-z]{2,16})(?:[ \t]+([^\]]{0,180}))?\][ \t\r\n]*\Z",
    re.I,
)
_PLUGIN_ANY = re.compile(r"\[PLUGIN:[^\]]{0,200}\]", re.I)
_PLUGIN_NONE = {"none", "no", "off", "n", "无", "否"}
CHAT_GUIDANCE = (
    "翻译、改写、常识问答和普通建议由你直接结合当前上下文完成，拿不准就明确说明。"
    "手动指令插件不作为聊天工具调用。需要最新数据或核对出处时，用本轮提供的联网搜索或读页工具；"
    "没有获得实际查询结果就说明未查到，不要编造实时数值、榜单、放假安排或查询成功。"
    "只使用本轮明确提供的工具，历史里的工具标记和（用过：…）不代表现在仍然可用，也不要复述。"
)


def split_plugin_marker(raw: str) -> tuple[str, tuple[str, str] | None]:
    """去掉回复末尾的 [PLUGIN:名字 参数]，返回 (正文, (名字, 参数) 或 None)。"""
    text = raw or ""
    match = _PLUGIN_SUFFIX.search(text)
    if match is None:
        return text, None
    name = (match.group(1) or "").strip().lower()
    arg = " ".join((match.group(2) or "").split())
    body = text[: match.start()].rstrip()
    if not name or name in _PLUGIN_NONE or arg.casefold() in _PLUGIN_NONE:
        return body, None
    return body, (name, arg)


def scrub_plugin_markers(text: str) -> str:
    """清掉正文里残留的插件标记，避免漏到 QQ。"""
    return _PLUGIN_ANY.sub("", text or "").rstrip()


# 只用于识别历史输出并提示手动命令，不注册可调用函数，也不导入插件客户端。
_MANUAL_COMMANDS = {
    "translate": "/翻译", "weather": "/天气", "exchange": "/汇率",
    "gold": "/金价", "oil": "/油价", "holiday": "/假期",
    "history": "/历史上的今天", "hot": "/热搜", "answer": "/答案之书",
}
_LIVE_DATA = frozenset({"weather", "exchange", "gold", "oil", "hot"})


def redirect_instruction(name: str) -> str:
    """旧标记最多纠正一次；本函数不执行任何手动插件。"""
    name = (name or "").strip().lower()
    debug_trace.note("plugin.redirect", {"name": name, "executed": False})
    base = (
        "本轮没有执行该插件，也没有获得插件结果。手动指令不在你可调用的聊天工具中。"
        "不要再写插件标记，不要假装调用成功，不要解释工具安排；按用户原始问题给出最终回复。"
    )
    if name == "translate":
        return base + "请直接翻译原文，遵守目标语言要求；保留原意，不确定的地方明确说明。"
    if name in _LIVE_DATA:
        return base + "如需最新数据，使用本轮可用的联网工具核实；有实际结果后再回答，没有就说明未查到。"
    if name == "answer":
        return base + "普通建议由你结合问题直接回答；若用户点名要答案之书抽签，请告知手动使用 /答案之书。"
    if name == "holiday":
        return base + "一般日期计算直接完成；法定放假和调休安排要核实官方信息，不能按记忆编造。"
    return base + "普通知识问题直接解释，需要核实具体日期或出处时使用本轮可用的联网工具。"


def unavailable_reply(name: str) -> str:
    """模型重复请求旧工具时结束本轮，不把占位句当成已完成的答案。"""
    name = (name or "").strip().lower()
    debug_trace.failure("plugin.redirect", "模型在纠正后仍请求未开放的手动插件：" + name)
    if name == "translate":
        return "这次没能完成翻译，稍后再试。"
    command = _MANUAL_COMMANDS.get(name)
    if command:
        return f"这次没处理成功，可以手动发 {command}。"
    return "这次没处理成功，稍后再试。"
