"""自然语言 → Pixiv 搜索工具。模型不生成作品编号，清单来自真实搜索。

输入是自然语言需求；输出为 (可验证的搜索条件说明, 真实作品清单)。
模型只提交 search_pixiv 的参数，本模块调用 search.search_artworks 再把结果喂回模型。
模型循环轮数和累计工具调用数分别受限；拿到清单后直接返回，避免再请求模型润色。
"""

from dataclasses import dataclass, field

import httpx

from src.bot_core import tool_search
from src.bot_core.search_model import load_search_models

from . import config, search


SYSTEM_PROMPT = (
    "你是 Pixiv 公开插画搜索助手。把用户描述转换为 Pixiv 常用标签，"
    "角色名和作品名尽量使用日文原名。调用 search_pixiv 查找真实作品；"
    "若结果为空可换更宽泛或同义的标签，最多四轮。多个标签用空格分隔。"
    "只搜索普通公开作品，不请求 R-18/R-18G 内容。"
    "免费接口仅支持按日期新旧排序，不支持全站收藏/热度排行；用户要求热门时说明限制。"
    "最后简短说明搜索条件，不编造作品、编号、链接，不自己列清单。"
)

SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_pixiv",
        "description": "搜索 Pixiv 公开普通作品的真实列表。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "常用标签，多个标签用空格分隔",
                },
                "page": {"type": "integer", "minimum": 1, "maximum": 100},
                "order": {"type": "string", "enum": ["date_d", "date"]},
                "match_mode": {
                    "type": "string",
                    "enum": ["s_tag", "s_tag_full", "s_tc"],
                },
                "exclude_ai": {"type": "boolean"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


async def run_search(query: str) -> tuple[str, list[dict]]:
    """在固定轮数内执行搜索；仅允许这个搜索工具，不执行任意模型指令。"""
    last_error = None
    for model in load_search_models(config.LLM_MODEL_COMMAND):
        try:
            return await _run_search(model, query)
        except (httpx.HTTPError, ValueError) as exc:
            last_error = exc
    if isinstance(last_error, ValueError):
        raise last_error
    raise ValueError("搜索模型暂时不可用，请稍后重试。") from last_error


_NO_WORKS = "没有找到相关公开作品，试试减少标签或换一种描述。"


def _explain_search(arguments: dict) -> str:
    explanation = f"搜索标签：{arguments['query']}（第 {arguments.get('page', 1)} 页）"
    explanation += "；按日期" + ("从旧到新" if arguments.get("order") == "date" else "从新到旧")
    if arguments.get("exclude_ai"):
        explanation += "；排除 AI 作品"
    return explanation


@dataclass
class _SearchResults:
    """记录本次实际执行的工具次数、最近一份非空清单与相应条件。"""

    calls_used: int = 0
    last_error: str = ""
    explanation: str = ""
    works: list[dict] = field(default_factory=list)

    async def execute(self, call: dict) -> dict:
        try:
            if self.calls_used >= config.MAX_SEARCH_ROUNDS:
                raise ValueError("已达到本次搜索次数上限。")
            self.calls_used += 1
            if call["function"].get("name") != "search_pixiv":
                raise ValueError("只允许调用 search_pixiv 搜索工具。")
            arguments = tool_search.arguments(call)
            found = await search.search_artworks(**arguments)
            self.last_error = ""
            if found:
                self.explanation = _explain_search(arguments)
                self.works = found
            return {"works": found}
        except httpx.HTTPError:
            self.last_error = "请求 Pixiv 搜索失败，请检查网络和代理后重试。"
        except (ValueError, TypeError, KeyError):
            self.last_error = "Pixiv 搜索失败或参数无效，可用 /pixivtag 标签重试；网站也可能限制了公开访问。"
        return {"error": self.last_error}

    def finish(self) -> tuple[str, list[dict]]:
        if self.works:
            return self.explanation, self.works
        if self.last_error:
            raise ValueError(self.last_error)
        if not self.calls_used:
            raise ValueError("模型没有调用搜索工具，请使用支持函数调用的模型，或用 /pixivtag 标签直接搜索。")
        return _NO_WORKS, []


async def _run_search(model: dict, query: str) -> tuple[str, list[dict]]:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]
    results = _SearchResults()
    async with httpx.AsyncClient(timeout=config.LLM_TIMEOUT) as client:
        for _ in range(config.MAX_SEARCH_ROUNDS):
            _, calls = await tool_search.request_turn(
                client, model, messages, [SEARCH_TOOL], temperature=0.2,
                http_error="搜索模型返回 HTTP {status}，请检查模型配置或稍后重试。",
            )
            for call in calls:
                result = await results.execute(call)
                messages.append(tool_search.tool_result(call, result))
            # 已拿到真实清单就返回，避免为了润色说明再请求模型。
            if results.works or not calls:
                break
    return results.finish()
