"""向 Google 公开翻译接口译一段文字，收成短卡片。

不经 ai_chat，不配密钥。命令触发，不做定时推送。
"""

from __future__ import annotations

import re
import time

import httpx

from src.bot_core import debug_trace, health
from src.bot_core.command_args import is_usage_request

API = "https://clients5.google.com/translate_a/t"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
)
TIMEOUT_SECONDS = 10.0
MAX_TEXT = 500

LABELS = {
    "zh-CN": "中文",
    "zh-TW": "繁体中文",
    "zh": "中文",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "ru": "俄语",
    "it": "意大利语",
    "pt": "葡萄牙语",
}

ALIASES = {
    "中文": "zh-CN", "汉语": "zh-CN", "简体": "zh-CN", "zh": "zh-CN", "cn": "zh-CN",
    "zh-cn": "zh-CN", "chinese": "zh-CN", "简体中文": "zh-CN",
    "zh-tw": "zh-TW", "繁体": "zh-TW", "繁体中文": "zh-TW", "繁體中文": "zh-TW",
    "英语": "en", "英文": "en", "en": "en", "eng": "en", "english": "en",
    "日语": "ja", "日文": "ja", "ja": "ja", "jp": "ja", "japanese": "ja",
    "韩语": "ko", "韩文": "ko", "朝鲜语": "ko", "ko": "ko", "kr": "ko", "korean": "ko",
    "法语": "fr", "法文": "fr", "fr": "fr", "french": "fr",
    "德语": "de", "德文": "de", "de": "de", "german": "de",
    "西语": "es", "西班牙语": "es", "es": "es", "spanish": "es",
    "俄语": "ru", "俄文": "ru", "ru": "ru", "russian": "ru",
    "意大利语": "it", "意语": "it", "italian": "it",
    "葡萄牙语": "pt", "葡语": "pt", "portuguese": "pt",
}

_LANG_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2})?$")


def resolve_lang(raw: str) -> str | None:
    name = (raw or "").strip().casefold()
    return ALIASES.get(name) or (name if name in LABELS else None)


def clip_text(raw: str) -> str:
    text = " ".join((raw or "").split())
    if len(text) <= MAX_TEXT:
        return text
    return text[: MAX_TEXT - 1].rstrip() + "…"


def guess_target(text: str) -> str:
    """汉字为主译成英语，其它默认译成中文。"""
    han = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    latin = sum(1 for ch in text if ("A" <= ch <= "Z") or ("a" <= ch <= "z"))
    kana = sum(1 for ch in text if "\u3040" <= ch <= "\u30ff")
    hangul = sum(1 for ch in text if "\uac00" <= ch <= "\ud7af")
    if kana or hangul:
        return "zh-CN"
    if han > latin:
        return "en"
    return "zh-CN"


def parse_request(raw: str, *, quoted: str = "") -> dict:
    """空参数用引用正文；开头语言名是目标，两个语言名则是源和目标。"""
    tokens = (raw or "").split()
    quoted_text = clip_text(quoted)
    if is_usage_request(raw):
        return {"mode": "usage"}
    source = "auto"
    target = ""
    index = 0
    first = resolve_lang(tokens[0]) if tokens else None
    if first:
        index = 1
        second = resolve_lang(tokens[1]) if len(tokens) > 1 else None
        if second:
            source, target = first, second
            index = 2
        else:
            target = first
    # 语言代码也可能是原文的首词，例如英语中的 it。-- 后全部按正文处理。
    if index < len(tokens) and tokens[index] == "--":
        index += 1
    body = clip_text(" ".join(tokens[index:]))
    if not body:
        body = quoted_text
    if not body:
        return {"mode": "usage"}
    if not target:
        target = guess_target(body)
    if source != "auto" and source == target:
        return {"mode": "usage"}
    return {"mode": "translate", "source": source, "target": target, "text": body}


def _looks_lang(code: str) -> bool:
    return bool(_LANG_RE.fullmatch((code or "").strip()))


def parse_payload(payload: object) -> dict | None:
    """clients5 可能是 [[译文, 源语言]] 或 [译文]。"""
    if isinstance(payload, str):
        text = " ".join(payload.split())
        return {"text": clip_text(text), "source": ""} if text else None
    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    if isinstance(first, str):
        text = " ".join(first.split())
        source = ""
        if len(payload) > 1 and isinstance(payload[1], str) and _looks_lang(payload[1].strip()):
            source = payload[1].strip()
        return {"text": clip_text(text), "source": source} if text else None
    if not isinstance(first, list):
        return None
    parts: list[str] = []
    source = ""
    for item in payload:
        if not isinstance(item, list) or not item or not isinstance(item[0], str):
            continue
        # 分段自带的空格在合并后统一处理，避免把两个英文单词连起来。
        piece = item[0]
        if piece:
            parts.append(piece)
        if not source and len(item) > 1 and isinstance(item[1], str) and _looks_lang(item[1].strip()):
            source = item[1].strip()
    text = "".join(parts)
    text = " ".join(text.split())
    return {"text": clip_text(text), "source": source} if text else None


def language_label(code: str) -> str:
    if not code or code == "auto":
        return ""
    return LABELS.get(code) or LABELS.get(code.split("-", 1)[0]) or code


def format_card(text: str, *, source: str = "", target: str = "") -> str:
    src = language_label(source)
    dst = language_label(target)
    if src and dst:
        title = f"【翻译 · {src}→{dst}】"
    elif dst:
        title = f"【翻译 · {dst}】"
    else:
        title = "【翻译】"
    return f"{title}\n{text}"


def usage_text() -> str:
    return "发 /翻译 文本，或引用一条消息再 /翻译。也可以 /翻译 日语 文本，或 /翻译 英语 日语 文本。用 -- 标明正文，如 /翻译 -- it is fine。"


async def fetch_card(parsed: dict, *, http: httpx.AsyncClient | None = None) -> str:
    if parsed.get("mode") != "translate":
        return usage_text()
    started = time.monotonic()

    def failed(message: str, error: Exception) -> str:
        health.record("translate", "api", ok=False, error=error, elapsed=time.monotonic() - started)
        return message

    source = parsed["source"]
    target = parsed["target"]
    text = parsed["text"]
    debug_trace.note("translate.request", {
        "endpoint": API, "source": source, "target": target, "text_chars": len(text),
    })
    params = {"client": "dict-chrome-ex", "sl": source, "tl": target, "q": text}
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Referer": "https://translate.google.com/",
    }
    own_client = http is None
    client = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=True)
    try:
        resp = await client.get(API, headers=headers, params=params)
    except httpx.TimeoutException as exc:
        return failed("翻译接口超时，稍后再试。", exc)
    except httpx.HTTPError as exc:
        return failed("翻译暂时连不上，稍后再试。", exc)
    finally:
        if own_client:
            await client.aclose()
    if resp.status_code == 429:
        return failed("翻译接口忙，稍后再试。", RuntimeError("Translation HTTP 429"))
    if resp.status_code >= 400:
        return failed("翻译暂时不可用，稍后再试。", RuntimeError(f"Translation HTTP {resp.status_code}"))
    try:
        payload = resp.json()
    except Exception as exc:
        return failed("没看懂翻译返回的数据。", exc)
    row = parse_payload(payload)
    if row is None:
        return failed("这次没译出来。", ValueError("Translation response contained no translation"))
    detected = row["source"] or ("" if source == "auto" else source)
    health.record("translate", "api", elapsed=time.monotonic() - started)
    return format_card(row["text"], source=detected, target=target)
