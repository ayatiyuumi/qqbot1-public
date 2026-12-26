"""一轮聊天中的模型请求与工具调用。不写聊天历史，也不发送 QQ 消息。"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from src.bot_core import health

from . import chat_plugins, config, image_event, llm
from .reply_format import _is_placeholder_reply, _scrub_tool_echo, _split_outbound_reply, _tool_memory_line


@contextmanager
def track_model_call() -> Iterator[None]:
    """只计模型调用的耗时，后续 QQ 发送失败或取消不计为模型故障。"""
    started = time.monotonic()
    try:
        yield
    except Exception as exc:
        health.record("ai_chat", "model", ok=False, error=exc, elapsed=time.monotonic() - started)
        raise
    else:
        health.record("ai_chat", "model", elapsed=time.monotonic() - started)


@dataclass
class ModelAnswer:
    reply: str
    face_id: str | None = None
    sticker_query: str | None = None
    think_line: str | None = None
    tool_notes: list[str] = field(default_factory=list)
    placeholder: bool = False
    plugin_unavailable: bool = False
    failed: bool = False


def resolve_thinking(text: str, thinking: bool | None, *, use_persona: bool) -> bool:
    """显式开关优先。只有跟随默认设置的人设闲聊可以跳过思考。"""
    if thinking is not None:
        return thinking
    if not config.THINKING_DEFAULT:
        return False
    return not (use_persona and config.THINKING_SKIP_IDLE and config.should_skip_thinking(text))


def _reasoning_effort(model: dict, text: str, thinking: bool, override: str | None) -> str | None:
    effort = config.thinking_effort_for(text) if thinking else None
    if not llm.supports_reasoning_effort(model):
        return effort
    if override:
        return override
    if config.is_hard_question(text):
        return "xhigh"
    if effort == "low":
        return effort
    return str(model.get("reasoning_effort") or "high").strip() or "high"


async def try_web_tool(models, supports, run, *args, **kwargs) -> str:
    result = ""
    for model in models:
        if supports(model):
            result = await run(model, *args, **kwargs)
            if llm.web_has_result(result):
                break
    return result


async def _lookup_image_event(
    model: dict, tools: list[dict], question: str, content: list[dict], run_tool: Callable[..., Awaitable[str]],
) -> tuple[str, str]:
    """额外耗时有上限。取词失败或没有来源仍能就原图回答。"""
    from src.bot_core.debug_trace import note

    if image_event.skip_lookup(question) or not any(map(llm.supports_web_search, tools)):
        note("image_event.lookup", {"status": "skipped"})
        return "", ""
    try:
        async with asyncio.timeout(50):
            query = await image_event.extract_query(model, content)
            if not query:
                note("image_event.lookup", {"status": "no_public_clues"})
                return "", ""
            results = await run_tool(
                tools, llm.supports_web_search, llm.search_web, query, for_event=True,
            )
            if llm.web_has_result(results):
                note("image_event.lookup", {"status": "results", "query": query})
                return query, results
            note("image_event.lookup", {"status": "no_results"})
    except Exception as exc:
        note("image_event.lookup", {"status": "error", "type": type(exc).__name__})
    return "", ""


@dataclass(repr=False)
class _TurnTools:
    """每轮单独记录已用工具，不把模型返回的标记当作下一轮的指令。"""

    models: list[dict]
    run_tool: Callable[..., Awaitable[str]]
    notes: list[str] = field(default_factory=list)
    used_search: bool = False
    used_fetch: bool = False

    async def check_image(self, model: dict, question: str, content: list[dict]) -> None:
        # 截图即使没有查到资料，也不再执行回答中的搜索和读页标记。
        self.used_search = self.used_fetch = True
        query, evidence = await _lookup_image_event(model, self.models, question, content, self.run_tool)
        if evidence:
            self.notes.append(f"（查过：{query}）")
        content.append({
            "type": "text", "text": "【截图核对资料】\n" + (evidence or image_event.NO_EVIDENCE),
        })

    async def followup(self, search: str | None, url: str | None, text: str) -> list[dict]:
        messages = []
        if search and not self.used_search and any(map(llm.supports_web_search, self.models)):
            self.used_search = True
            results = await self.run_tool(
                self.models, llm.supports_web_search, llm.search_web, search, ori_question=text,
            )
            self.notes.append(_tool_memory_line("查过", search, results))
            messages.append({"role": "assistant", "content": f"[SEARCH:{search}]"})
            messages.append({"role": "system", "content": results})
        if url and not self.used_fetch and any(map(llm.supports_web_fetch, self.models)):
            self.used_fetch = True
            results = await self.run_tool(self.models, llm.supports_web_fetch, llm.fetch_url, url)
            self.notes.append(_tool_memory_line("读过", url, results))
            messages.append({"role": "assistant", "content": f"[FETCH:{url}]"})
            messages.append({"role": "system", "content": results})
        return messages


async def run(
    model: dict,
    messages: list[dict],
    text: str,
    *,
    thinking: bool,
    effort_override: str | None,
    fallbacks: list[dict],
    tool_models: list[dict],
    run_tool: Callable[..., Awaitable[str]],
    use_persona: bool,
    image_question: str | None,
) -> ModelAnswer:
    """工具资料只追加到本轮请求。搜索、读页和纠正旧插件标记各限一次。"""
    tools = _TurnTools(tool_models, run_tool)
    if image_question is not None:
        await tools.check_image(model, image_question, messages[-1]["content"])

    effort = _reasoning_effort(model, text, thinking, effort_override)
    redirected_plugin = False
    for tool_round in range(4):
        first = tool_round == 0
        answer = await llm.call_model(
            model, messages, thinking=bool(thinking) and first, effort=effort,
            fallbacks=fallbacks if first else None,
        )
        response = llm.as_model_reply(answer)
        raw = response.content
        reply, face, sticker, search, thought, url, plugin = _split_outbound_reply(raw)
        reply = _scrub_tool_echo(reply)
        # 接口失败提示也可能带标记。只返回清理后的提示，不启动工具或保存本轮资料。
        if llm.is_unavailable(response):
            return ModelAnswer(reply=reply or config.LLM_SERVER_FAIL_REPLY, failed=True)
        followup = await tools.followup(search, url, text)
        if plugin and use_persona:
            name, _ = plugin
            if redirected_plugin or tool_round == 3:
                return ModelAnswer(chat_plugins.unavailable_reply(name), plugin_unavailable=True)
            redirected_plugin = True
            followup.append({"role": "system", "content": chat_plugins.redirect_instruction(name)})
        if not followup:
            break
        if first and response.source_command:
            # 首选模型失败后，搜索结果应交回提出搜索请求的备用模型。
            model = next((item for item in (fallbacks or []) if isinstance(item, dict)
                          and item.get("command") == response.source_command), model)
            effort = _reasoning_effort(model, text, False, effort_override)
        messages.extend(followup)

    return ModelAnswer(
        reply=reply or "嗯，我在听。", face_id=face, sticker_query=sticker, think_line=thought,
        tool_notes=tools.notes, placeholder=not reply or _is_placeholder_reply(raw, reply),
    )
