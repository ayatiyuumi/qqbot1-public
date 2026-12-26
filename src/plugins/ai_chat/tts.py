"""文字转语音（/voice 用到）：把 AI 回复合成语音文件。

支持两种引擎：edge（edge-tts，免费通用音色）和 gptsovits（本地 GPT-SoVITS 角色音色）。

数据流：回复文字 → 清理朗读字符 → 请求选定引擎 → 写临时音频 → 返回 Path。
本模块不发送 QQ 语音。发送由 handlers.py 完成，成功后再安排 cleanup_voice 延迟删除；
合成失败会抛给处理器，由处理器保留已发送的文字并提示语音失败。
"""

import asyncio
import re
import uuid
from pathlib import Path

import httpx

from . import config


# 运行时当前引擎：/ttsmode 指令会改它；重启后回到 config.TTS_MODE 默认值。
_tts_mode: str = config.TTS_MODE

# 语音临时文件目录：生成的音频先放这里，发出去后会自动清理。
_VOICE_DIR = Path(__file__).resolve().parent / "voice_tmp"


def get_tts_mode() -> str:
    """返回当前语音引擎名（edge / gptsovits）。"""
    return _tts_mode


def set_tts_mode(mode: str) -> None:
    """切换当前语音引擎（只改内存，重启后回到默认值）。"""
    global _tts_mode
    _tts_mode = mode


def _clean_for_tts(text: str) -> str:
    """去掉 AI 回复里 TTS 读不了、或会让 GPT-SoVITS 报错的东西：
    emoji、颜文字、Markdown 符号。只保留能正常朗读的字符。
    """
    # 1) 先删颜文字（括号里全是「符号」的短串）
    text = re.sub(
        r"[\(（【\[][^\u4e00-\u9fff\u3040-\u30ffA-Za-z0-9\s]{1,12}[\)）】\]]",
        " ",
        text,
    )
    # 2) Markdown 符号 → 空格
    text = re.sub(r"[*#`>~\[\]]+", " ", text)
    # 3) 逐个字符：只留「可朗读」的，其余换空格
    keep = []
    for ch in text:
        o = ord(ch)
        speakable = (
            0x4E00 <= o <= 0x9FFF
            or 0x3040 <= o <= 0x30FF
            or 0x41 <= o <= 0x5A or 0x61 <= o <= 0x7A
            or 0x30 <= o <= 0x39
            or 0xFF10 <= o <= 0xFF19 or 0xFF21 <= o <= 0xFF3A or 0xFF41 <= o <= 0xFF5A
            or ch.isspace()
            or ch in "，。！？、；：,.!?;:（）()《》·—-…\"'“”‘’～〜"
        )
        keep.append(ch if speakable else " ")
    return " ".join("".join(keep).split())


async def text_to_speech(text: str) -> Path:
    """清理文字并调用当前语音引擎，返回临时音频 Path（.mp3 或 .wav）。

            这里会写文件，不发送消息、不自动删除；调用方负责上传成功后安排 cleanup_voice。
            合成失败向调用方抛异常。
    """
    _VOICE_DIR.mkdir(parents=True, exist_ok=True)
    text = _clean_for_tts(text)

    if _tts_mode == "gptsovits":
        return await _text_to_speech_gptsovits(text)
    return await _text_to_speech_edge(text)


async def _text_to_speech_edge(text: str) -> Path:
    """edge-tts：免费通用音色。"""
    import edge_tts  # 用到才导入：没装 edge-tts 时，其它功能照常可用

    out = _VOICE_DIR / f"tts_{uuid.uuid4().hex}.mp3"
    communicate = edge_tts.Communicate(text, config.TTS_VOICE)
    try:
        await communicate.save(str(out))
    except BaseException:
        # save 可能先写入部分音频，再遇到网络故障或取消；此时调用方尚未拿到路径。
        # 本层清理自己创建的文件，随后原样传播故障或取消，避免长期留下半成品。
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return out


async def _text_to_speech_gptsovits(text: str) -> Path:
    """GPT-SoVITS: POST local /tts, write wav. Always pass configured ref audio."""
    ref_audio_path = config.get_tts_ref_audio_path()
    if not ref_audio_path:
        raise RuntimeError(
            "未配置参考音频：请在 .env.prod 设置 GPT_SOVITS_REF_AUDIO_PATH"
        )
    if not Path(ref_audio_path).is_file():
        raise RuntimeError(f"参考音频不存在：{ref_audio_path}")

    payload = {
        "text": text,
        "text_lang": config.TTS_TEXT_LANG,
        "ref_audio_path": ref_audio_path,
        "prompt_text": config.get_tts_prompt_text(),
        "prompt_lang": config.get_tts_prompt_lang(),
        "media_type": "wav",
        "streaming_mode": False,
    }

    try:
        # timeout 放宽一点：CPU 推理时一句话可能几十秒。连接留给下一次 /voice 复用。
        from . import llm

        client, close_after = llm.borrow_http_client(180.0)
        try:
            resp = await client.post(config.TTS_API_URL, json=payload, timeout=180.0)
        finally:
            if close_after:
                await client.aclose()
    except httpx.HTTPError as exc:
        raise RuntimeError(f"连接 GPT-SoVITS 失败：{exc}") from exc

    if resp.status_code != 200:
        raise RuntimeError(f"GPT-SoVITS 返回错误（{resp.status_code}）：{resp.text[:200]}")

    out = _VOICE_DIR / f"tts_{uuid.uuid4().hex}.wav"
    out.write_bytes(resp.content)
    return out


async def cleanup_voice(path: Path, delay: float = 5.0) -> None:
    """发送后过几秒再删临时语音文件，给 NapCat 留出上传时间。"""
    await asyncio.sleep(delay)
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
