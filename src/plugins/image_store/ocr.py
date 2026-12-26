"""image_store 的文字识别（OCR）—— 双后端自动选择。

优先用视觉大模型（配了 Key 时，最准）；没配 Key 或识别失败时自动回退到
本地 rapidocr_onnxruntime。两个都不可用时返回空文字，不影响存图。

输入为图片字节及 MIME；输出为 (识别文字, 实际采用的后端名)。
空文字可能是成功识别到没有文字，不能仅凭空串判断后端失败。引擎仅在第一次本地
识别时创建并复用；这里只识别文字，不写图库、不建立描述或向量索引。
"""

import asyncio
import base64
import json
import re
from io import BytesIO

import httpx
from PIL import Image
from nonebot.log import logger

from . import config


# 等级、时刻、成员编号、聊天记录标题，都不是昵称。
_NOISE_NAME = re.compile(
    r"^(?:LV\d+|NO\.?\s*\d+|\d{1,2}|\d{4}[-/.年]\d{1,2}.*|聊天记录|群聊|私聊|系统|系统消息)$",
    re.IGNORECASE,
)
_TIME_LINE = re.compile(
    r"^(?:"
    r"\d{1,2}[:：]\d{2}(?::\d{2})?"
    r"|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?"
    r"|(?:昨天|今天|前天|星期[一二三四五六日天])(?:\s*\d{1,2}[:：]\d{2}(?::\d{2})?)?"
    r"|(?:上午|下午|凌晨|早上|晚上|中午)\s*\d{1,2}[:：]\d{2}(?::\d{2})?"
    r")$"
)
_MEDIA_ONLY = re.compile(r"^[\[【]?(?:图片|表情|动画表情|表情包|视频|语音|文件|链接)[\]】]?$")
_SYSTEM_MSG = re.compile(r"撤回了一条消息|加入了群聊|退出了群聊|邀请.+加入了|修改群名为|开启了全员禁言")


def _clean_utterance(text: str) -> str:
    """中文发言去掉折行留下的空格；英文句子只把连续空白收成一个空格。"""
    text = text.strip().strip("“”\"'")
    if not text:
        return ""
    compact = re.sub(r"\s+", "", text)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", compact))
    if cjk and cjk * 2 >= len(compact):
        return compact
    return " ".join(text.split())


def _noise_token(text: str) -> bool:
    text = text.strip()
    if not text or text.endswith("的聊天记录") or text in {"聊天记录", "群聊的聊天记录"}:
        return True
    return bool(_NOISE_NAME.fullmatch(text) or _TIME_LINE.fullmatch(text))


def _bad_name(name: str) -> bool:
    name = name.strip()
    return not name or len(name) > 48 or _noise_token(name)


def _skip_utterance(text: str) -> bool:
    return not text or bool(_MEDIA_ONLY.fullmatch(text) or _SYSTEM_MSG.search(text) or _TIME_LINE.fullmatch(text))


def _split_speaker(line: str) -> tuple[str, str] | None:
    """认出「昵称：话」或「昵称:话」。时刻和网址里的冒号不当成发言。"""
    if "：" in line:
        name, msg = line.split("：", 1)
    elif ":" in line and not line.lower().startswith(("http:", "https:")):
        name, msg = line.split(":", 1)
        if msg.strip().startswith("//"):
            return None
    else:
        return None
    name = name.strip()
    msg = msg.strip()
    head = msg.split()[0] if msg else ""
    if re.fullmatch(r"\d{1,2}", name) and re.fullmatch(r"\d{2}(?::\d{2})?", head):
        return None
    return name, msg


def format_chat_ocr(text: str) -> str:
    """把模型输出收成一行一句的「昵称：话」。没有这个格式的行不保留。"""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()

    kept: list[str] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip().strip("`")
        if not line or _TIME_LINE.match(line) or line.endswith("的聊天记录") or line in {"聊天记录", "群聊的聊天记录"}:
            continue
        speaker = _split_speaker(line)
        if speaker is None:
            extra = _clean_utterance(line)
            if _skip_utterance(extra) or _noise_token(extra):
                continue
            if pending:
                kept.append(f"{pending}：{extra}")
                pending = ""
            elif kept:
                name, msg = kept[-1].split("：", 1)
                glue = " " if (
                    msg and extra
                    and msg[-1].isascii() and msg[-1].isalnum()
                    and extra[0].isascii() and extra[0].isalnum()
                ) else ""
                kept[-1] = f"{name}：{msg}{glue}{extra}"
            continue
        name, msg = speaker
        if _bad_name(name):
            continue
        utterance = _clean_utterance(msg)
        if not utterance:
            pending = name
            continue
        pending = ""
        if _skip_utterance(utterance):
            continue
        kept.append(f"{name}：{utterance}")
    return "\n".join(kept)


# 大模型 OCR

def clue_text(value: object, limit: int = 80) -> str:
    """把截图线索中的换行和多余空格收成单行，再限制长度。"""
    return " ".join(str(value or "").split())[:limit]


def vision_fields(text: str) -> dict | None:
    """没有对象时返回 None，可把纯文字当标题。对象损坏时返回空字典，避免搜索乱码。"""
    if "```" in text:
        text = text.split("```", 2)[1]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        fields = json.loads(text[start:end + 1])
    except (ValueError, RecursionError):
        return {}
    return fields if isinstance(fields, dict) else {}


async def request_vision(
    image_bytes: bytes, mime: str, prompt: str, *, timeout: float,
    temperature: float = 0, max_tokens: int | None = None, accept=None,
) -> str:
    """按优先级请求同一张图片，校验失败时尝试下一候选。"""
    b64 = base64.b64encode(image_bytes).decode("ascii")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ],
    }]
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in config.iter_ocr_configs():
            payload = {"model": model["model"], "messages": messages, "temperature": temperature}
            if max_tokens is not None:
                payload["max_tokens"] = max_tokens
            if "api.deepseek.com" in model["base_url"].lower():
                payload["thinking"] = {"type": "disabled"}
            try:
                response = await client.post(
                    f"{model['base_url']}/chat/completions", json=payload,
                    headers={"Authorization": f"Bearer {model['api_key']}"},
                )
                if response.status_code != 200:
                    continue
                text = response.json()["choices"][0]["message"]["content"]
                if isinstance(text, str) and (accept is None or accept(text)):
                    return text
            except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
                continue
    raise ValueError("没有可用的视觉模型响应")


async def _ocr_via_model(image_bytes: bytes, mime: str) -> str:
    text = await request_vision(image_bytes, mime, config.OCR_PROMPT, timeout=60.0, max_tokens=1500)
    return format_chat_ocr(text)


# 本地 OCR（rapidocr，兜底）

# 本地 OCR 引擎：懒加载 + 全局缓存（初始化要几秒，只做一次）
_local_ocr_engine = None


def _get_local_ocr_engine():
    """惰性创建 rapidocr 引擎；没装 rapidocr_onnxruntime 时抛 ImportError。"""
    global _local_ocr_engine
    if _local_ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _local_ocr_engine = RapidOCR()
    return _local_ocr_engine


def _run_local_ocr_sync(image_bytes: bytes) -> str:
    """同步执行本地 OCR（CPU 推理，放线程池里跑，避免阻塞事件循环）。"""
    engine = _get_local_ocr_engine()  # 没装 rapidocr 会在这里抛 ImportError
    import numpy as np

    img = np.array(Image.open(BytesIO(image_bytes)).convert("RGB"))
    result, _ = engine(img)
    if not result:
        return ""
    return "\n".join(t for _, t, _ in result if t and t.strip())


async def _ocr_via_local(image_bytes: bytes) -> str:
    """本地 OCR 的异步包装：把同步推理丢到线程池。"""
    return await asyncio.to_thread(_run_local_ocr_sync, image_bytes)


# 统一入口：大模型优先，本地兜底

async def _ocr_image(image_bytes: bytes, mime: str) -> tuple[str, str]:
    """识别图片文字，返回 (文字, 后端)。

    后端取值：
      "model" —— 用了视觉大模型
      "local" —— 用了本地 rapidocr
      "none"  —— 两个后端都不可用或执行失败；成功识别为空仍标记实际后端
    优先大模型（配了 Key 时）；大模型失败或没配 Key 时自动回退本地。
    """
    cfg = config._get_ocr_config()

    if cfg["api_key"]:
        try:
            text = await _ocr_via_model(image_bytes, mime)
            return (text, "model")
        except Exception as exc:
            logger.warning(f"[image-store] 大模型 OCR 失败，回退本地：{exc}")

    try:
        text = await _ocr_via_local(image_bytes)
        return (text, "local")
    except ImportError:
        logger.warning("[image-store] 未安装 rapidocr_onnxruntime，本地 OCR 不可用")
        return ("", "none")
    except Exception as exc:
        logger.warning(f"[image-store] 本地 OCR 失败：{exc}")
        return ("", "none")
