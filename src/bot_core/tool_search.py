"""两个搜索插件共用的模型消息格式。只解析调用，是否执行由各插件的白名单决定。"""

import json

import httpx


async def request_turn(
    client: httpx.AsyncClient, model: dict, messages: list[dict], tools: list[dict],
    *, temperature: float, http_error: str,
) -> tuple[str, list[dict]]:
    url = str(model["base_url"]).rstrip("/") + "/chat/completions"
    key = str(model.get("api_key") or "").strip()
    response = await client.post(
        url, headers={"Authorization": f"Bearer {key}"},
        json={"model": model["model"], "messages": messages, "temperature": temperature, "tools": tools},
    )
    if response.status_code != 200:
        raise ValueError(http_error.format(status=response.status_code))
    try:
        message = response.json()["choices"][0]["message"]
        content = message.get("content") or ""
        calls = message.get("tool_calls") or []
        if not isinstance(content, str) or not isinstance(calls, list):
            raise ValueError
        if any(not isinstance(call, dict) or not isinstance(call.get("function"), dict) for call in calls):
            raise ValueError
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ValueError("搜索模型返回的数据格式异常。") from None
    if calls:
        messages.append({"role": "assistant", "content": content, "tool_calls": calls})
    return content.strip(), calls


def arguments(call: dict) -> dict:
    """工具参数是 JSON 对象。不把无法解析的文本当成空搜索交给上游。"""
    try:
        data = json.loads(call["function"].get("arguments") or "{}")
    except (TypeError, ValueError):
        raise ValueError("搜索模型返回了无效的工具参数。") from None
    if not isinstance(data, dict):
        raise ValueError("搜索模型的工具参数应为 JSON 对象。")
    return data


def tool_result(call: dict, result, *, name: str | None = None) -> dict:
    message = {"role": "tool", "tool_call_id": call.get("id")}
    if name is not None:
        message["name"] = name
    message["content"] = json.dumps(result, ensure_ascii=False)
    return message
