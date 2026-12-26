"""Pixiv 公开标签搜索与选号状态，只保存网站实际返回的作品。

这里把网页搜索结果整理为 id/title/author/tags/url 字典，并过滤不适合展示的条目。
_pending 只保存每位搜索者短期可选的真实清单；select 不会把任意数字当作新作品请求。
搜索会访问网站，清单管理只改内存；作品详情和图片发送仍由 parser.py 完成。
"""

import time
from urllib.parse import quote

import httpx
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageEvent

from src.bot_core.selection import SelectionRequest, candidate_id, selected_item

from . import config, parser


async def search_artworks(
    query: str,
    *,
    page: int = 1,
    order: str = "date_d",
    match_mode: str = "s_tag",
    exclude_ai: bool = False,
) -> list[dict]:
    """请求网页搜索接口；参数限定为公开免费搜索支持的选项。"""
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        raise ValueError("搜索标签应为 1～200 字。")
    if type(page) is not int or not 1 <= page <= 100:
        raise ValueError("搜索页码应为 1～100 的整数。")
    if order not in {"date_d", "date"} or match_mode not in {"s_tag", "s_tag_full", "s_tc"}:
        raise ValueError("搜索排序或匹配方式无效。")
    if type(exclude_ai) is not bool:
        raise ValueError("排除 AI 作品选项应为布尔值。")
    query = query.strip()
    params = {
        "word": query,
        "p": page,
        "order": order,
        "s_mode": match_mode,
        "mode": "safe",
        "type": "all",
        "lang": "zh",
        "dgw": "0",
    }
    if exclude_ai:
        params["ai_type"] = "1"
    url = "https://www.pixiv.net/ajax/search/artworks/" + quote(query, safe="")
    async with httpx.AsyncClient(
        timeout=config.TIMEOUT,
        follow_redirects=True,
        trust_env=False,
        **parser._proxy_kwargs(),
    ) as client:
        response = await client.get(url, params=params, headers=config.HEADERS)
    if response.status_code in {401, 403}:
        raise ValueError("Pixiv 搜索需要登录或被限制，当前插件仅使用公开接口。")
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        raise ValueError("Pixiv 未返回搜索数据，可能触发了访问限制。") from None
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError("Pixiv 拒绝了搜索请求，请稍后重试。")
    body = payload.get("body")
    section = body.get("illustManga") if isinstance(body, dict) else None
    items = section.get("data") if isinstance(section, dict) else None
    if not isinstance(items, list):
        raise ValueError("Pixiv 搜索数据格式异常，接口可能已变更。")
    return public_results(items, exclude_ai=exclude_ai)


# 网页返回条目还可能含广告、重复、受限或缺失评级的作品，先筛到可显示的公开结果。
# 编号和标题来自网站，不接受模型自行编造的作品 ID。
def public_results(items: list, *, exclude_ai: bool = False) -> list[dict]:
    """过滤广告、重复、屏蔽、受限作品；缺少评级时也不加入清单。"""
    results = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        work_id = candidate_id(item.get("id"))
        if not work_id or work_id in seen or not parser.is_public_work(item):
            continue
        if exclude_ai and str(item.get("aiType")) == "2":
            continue
        seen.add(work_id)
        tags = item.get("tags")
        results.append({
            "id": work_id,
            "title": parser._plain_text(item.get("title")) or "未命名作品",
            "author": parser._plain_text(item.get("userName")) or "未知作者",
            "tags": [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [],
            "url": f"https://www.pixiv.net/artworks/{work_id}",
        })
        if len(results) >= config.SEARCH_LIST_LIMIT:
            break
    return results


# 一个群里的每个用户各有清单，避免 A 的选号取到 B 刚搜的作品。
_pending: dict[str, dict] = {}


def chat_key(event: MessageEvent) -> str:
    """生成聊天范围与搜索者共同决定的键，避免群内成员互相覆盖选号清单。"""
    if isinstance(event, GroupMessageEvent):
        return f"group:{event.group_id}:user:{event.user_id}"
    return f"user:{event.user_id}"


def new_request(event: MessageEvent) -> SelectionRequest:
    return SelectionRequest("pixiv_parser", chat_key(event), _pending)


def clear(event: MessageEvent) -> None:
    """只清当前用户在本聊天范围内的内存清单，不删除作品或图片。"""
    _pending.pop(chat_key(event), None)


def remember(event: MessageEvent, works: list[dict]) -> None:
    """先清过期条目并控制清单数量，再保存当前用户的真实搜索结果和过期时间。"""
    now = time.monotonic()
    for key, value in list(_pending.items()):
        if value["expires"] <= now:
            _pending.pop(key, None)
    clear(event)
    if len(_pending) >= 500:
        _pending.pop(next(iter(_pending)))
    _pending[chat_key(event)] = {
        "works": works[:config.SEARCH_LIST_LIMIT],
        "expires": now + config.PICK_TIMEOUT,
    }


# 输入 number 先匹配候选的实际作品 ID，再作为 1 开始的列表序号；二者不能与 Python 下标混用。
# 只读取当前用户当前聊天的清单，并检查有效期；选中后处理器仍重新取作品详情核验。
def select(event: MessageEvent, number: str) -> dict:
    """实际 ID 优先，再尝试列表序号；过期的清单不能选号。"""
    pending = _pending.get(chat_key(event))
    if not pending or pending["expires"] <= time.monotonic():
        clear(event)
        raise ValueError("还没有有效搜索清单，请先发 /pixivai 描述，或 /pixivtag 标签。")
    works = pending["works"]
    work = selected_item(works, number)
    if work is not None:
        return work
    raise ValueError(f"请选择序号 1～{len(works)}，或清单中的实际作品 ID。")


def format_list(works: list[dict], explanation: str = "") -> str:
    """把真实候选格式化为序号、作品 ID、作者与标签，附上选号期限和用法。"""
    lines = ["Pixiv 搜索结果（公开普通作品）："]
    if explanation:
        lines.append(explanation)
    for index, work in enumerate(works[:config.SEARCH_LIST_LIMIT], 1):
        lines.append(f"{index}. {work['title'][:60]}｜{work['author']} [#{work['id']}]")
        if work["tags"]:
            lines.append("   标签：" + "、".join(work["tags"][:6]))
    lines.append(f"{config.PICK_TIMEOUT // 60} 分钟内发 /pixivai 序号（或实际 ID）获取作品图片。")
    return "\n".join(lines)
