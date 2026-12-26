"""向 Hitokoto 公开接口抽一句，收成短卡片。

接口不经 ai_chat，不配密钥。参考 nonebot-plugin-hitokoto 的命令形态，不做定时推送。
"""

from __future__ import annotations

import httpx

API = "https://v1.hitokoto.cn/"
USER_AGENT = "qqbot1-hitokoto/1.0 (NoneBot2; sentence card)"
TIMEOUT_SECONDS = 10.0
MAX_TEXT = 120

TYPES = {
    "a": "动画",
    "b": "漫画",
    "c": "游戏",
    "d": "文学",
    "e": "原创",
    "f": "来自网络",
    "g": "其他",
    "h": "影视",
    "i": "诗词",
    "j": "网易云",
    "k": "哲学",
    "l": "抖机灵",
}

_ALIASES = {
    "动漫": "a",
    "动画": "a",
    "漫画": "b",
    "游戏": "c",
    "文学": "d",
    "小说": "d",
    "原创": "e",
    "网络": "f",
    "来自网络": "f",
    "其他": "g",
    "影视": "h",
    "电影": "h",
    "诗词": "i",
    "诗": "i",
    "网易云": "j",
    "哲学": "k",
    "抖机灵": "l",
    "笑话": "l",
}

_USAGE = {"帮助", "help", "?", "类型", "分类"}


def parse_type(raw: str) -> dict:
    """空参数随机；字母或中文类型名指定分类；其它走用法。"""
    text = " ".join((raw or "").split())
    if not text:
        return {"mode": "any"}
    lowered = text.casefold()
    if text in _USAGE or lowered in _USAGE:
        return {"mode": "usage"}
    if lowered in TYPES:
        return {"mode": "type", "code": lowered, "label": TYPES[lowered]}
    if text in _ALIASES:
        code = _ALIASES[text]
        return {"mode": "type", "code": code, "label": TYPES[code]}
    return {"mode": "usage"}


def parse_payload(payload: object) -> dict | None:
    if not isinstance(payload, dict):
        return None
    text = " ".join(str(payload.get("hitokoto") or "").split())
    if not text:
        return None
    source = " ".join(str(payload.get("from") or "").split())
    who = " ".join(str(payload.get("from_who") or "").split())
    kind = str(payload.get("type") or "").casefold()
    return {
        "text": text[:MAX_TEXT],
        "from": source[:40],
        "from_who": who[:40],
        "type": kind if kind in TYPES else "",
    }


def format_card(row: dict) -> str:
    lines = ["【一言】", row["text"]]
    who = row.get("from_who") or ""
    source = row.get("from") or ""
    if who and source:
        lines.append(f"—— {who}《{source}》")
    elif source:
        lines.append(f"—— 《{source}》")
    elif who:
        lines.append(f"—— {who}")
    return "\n".join(lines)


def usage_text() -> str:
    return "发 /一言 随机来一句。也可以 /一言 动画 指定类型。类型：动画 漫画 游戏 文学 影视 诗词 哲学。"


async def fetch_sentence(code: str | None = None, *, http: httpx.AsyncClient | None = None) -> str:
    params = {"c": code} if code else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    own_client = http is None
    client = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await client.get(API, headers=headers, params=params)
    except httpx.TimeoutException:
        return "一言接口超时，稍后再试。"
    except httpx.HTTPError:
        return "一言暂时连不上，稍后再试。"
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code >= 400:
        return "一言暂时不可用，稍后再试。"
    try:
        payload = resp.json()
    except Exception:
        return "没看懂一言返回的数据。"
    row = parse_payload(payload)
    if row is None:
        return "这次没抽到句子，稍后再试。"
    return format_card(row)
