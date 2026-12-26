"""语音命令的音频发送、临时文件清理和当前进程的引擎切换。"""

import asyncio
from pathlib import Path

from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.log import logger
from nonebot.matcher import Matcher

from src.bot_core.interaction_text import cute_reply
from src.bot_core.qq_mentions import speech_text_from_mention_text

from . import config, tts


async def _upload(matcher: Matcher, path: Path, *, reply_message: bool) -> None:
    """先让 NapCat 读取本地文件。文件地址被拒时改为直接发送音频内容。"""
    try:
        await matcher.send(MessageSegment.record(file=path.resolve().as_uri()), reply_message=reply_message)
    except Exception as exc:
        logger.warning(f"[ai-chat] 语音文件地址发送失败，改发音频内容：{exc}")
        data = await asyncio.to_thread(path.read_bytes)
        await matcher.send(MessageSegment.record(file=data), reply_message=reply_message)


async def send_voice(matcher: Matcher, reply: str, *, reply_message: bool) -> None:
    """文字已经发送。合成或上传失败时保留文字，取消任务时仍安排清理。"""
    path = None
    try:
        path = await tts.text_to_speech(speech_text_from_mention_text(reply))
        await _upload(matcher, path, reply_message=reply_message)
    except Exception as exc:
        logger.warning(f"[ai-chat] 语音合成/发送失败：{exc}")
        await matcher.send(
            cute_reply("（语音合成失败，只发了文字）", "error"), reply_message=reply_message,
        )
    finally:
        if path is not None:
            # NapCat 可能还在读取文件，沿用合成模块设置的延迟清理时间。
            asyncio.create_task(tts.cleanup_voice(path))


def mode_reply(raw: str) -> str:
    """仅修改当前进程的引擎，重启时仍采用配置中的默认值。"""
    mode = raw.strip().lower()
    if not mode:
        return cute_reply(
            f"当前语音引擎：{tts.get_tts_mode()}（edge=免费通用音色，gptsovits=千花本音）", "info",
        )
    if mode not in ("edge", "gptsovits"):
        return cute_reply("用法：/ttsmode 查看当前；/ttsmode edge 或 /ttsmode gptsovits 切换", "usage")
    tts.set_tts_mode(mode)
    if mode == config.TTS_MODE:
        return cute_reply(f"已切换到 {mode}，这是默认引擎，重启后继续使用。", "success")
    return cute_reply(f"已切换到 {mode}，重启后会恢复默认引擎 {config.TTS_MODE}。", "success")
