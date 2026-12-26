# -*- coding: utf-8 -*-
"""软性健康检查：NapCat/OneBot、DeepSeek、GPT-SoVITS、SQLite。

供 /botstatus 与启动时非阻塞日志复用。不把 API Key 写进日志或回复。
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from nonebot.log import logger

from .external_service import probe_gptsovits_api
from .search_model import load_search_models


@dataclass
class CheckItem:
    name: str
    ok: bool
    detail: str


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def deepseek_endpoint() -> tuple[str, bool]:
    """优先环境变量。使用配置文件时只选明确指定的 DeepSeek，不尝试其他模型。"""
    base = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    if _env("DEEPSEEK_API_KEY"):
        return base, True
    try:
        model = load_search_models("deepseek")[0]
    except (ValueError, IndexError):
        return base, False
    return str(model["base_url"]).strip().rstrip("/") or base, bool(str(model["api_key"]).strip())


async def check_onebot(bot: Any | None = None) -> CheckItem:
    """已连接的 OneBot 适配器即视为 NapCat 通路可用。"""
    try:
        if bot is not None:
            start = time.perf_counter()
            try:
                await bot.get_login_info()
            except Exception:
                try:
                    await bot.get_status()
                except Exception as exc:
                    return CheckItem("NapCat/OneBot", False, f"已连接但探测失败：{type(exc).__name__}")
            ms = (time.perf_counter() - start) * 1000
            return CheckItem("NapCat/OneBot", True, f"已连接，往返约 {ms:.0f} ms")
        from nonebot import get_bots

        bots = get_bots()
        if not bots:
            return CheckItem("NapCat/OneBot", False, "当前没有已连接的 Bot")
        first = next(iter(bots.values()))
        return await check_onebot(first)
    except Exception as exc:
        return CheckItem("NapCat/OneBot", False, f"探测异常：{type(exc).__name__}")


async def check_deepseek(*, timeout: float = 5.0) -> CheckItem:
    base, has_key = deepseek_endpoint()
    if not has_key:
        return CheckItem("DeepSeek", False, "未配置 API Key（.env 或 models.json）")
    url = base + "/"
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url)
        # 任意 HTTP 响应都说明网络通；401/404 也算通。
        return CheckItem("DeepSeek", True, f"服务地址可达（HTTP {resp.status_code}），未验证模型调用")
    except httpx.TransportError as exc:
        return CheckItem("DeepSeek", False, f"无法连接服务地址（{type(exc).__name__}）")
    except Exception as exc:
        return CheckItem("DeepSeek", False, f"探测异常：{type(exc).__name__}")


async def check_gptsovits(*, timeout: float = 3.0) -> CheckItem:
    """未配置本地语音时标为跳过（不算失败）。"""
    mode = _env("TTS_MODE") or _env("AI_CHAT_TTS_MODE")
    try:
        from src.plugins.ai_chat import config as ai_cfg

        if not mode:
            mode = str(getattr(ai_cfg, "TTS_MODE", "") or "")
        api = str(getattr(ai_cfg, "TTS_API_URL", "") or "http://127.0.0.1:9880/tts")
    except Exception:
        api = "http://127.0.0.1:9880/tts"
    if (mode or "gptsovits").lower() not in {"gptsovits", "gpt-sovits", "sovits"}:
        return CheckItem("GPT-SoVITS", True, f"当前语音模式为 {mode or 'edge'}，跳过本地探测")
    try:
        parsed = urlsplit(api)
        path = parsed.path.rstrip("/").removesuffix("/tts")
        base = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
        async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            probe = await probe_gptsovits_api(client, base)
        if probe.state == "ready":
            return CheckItem("GPT-SoVITS", True, "语音接口定义已确认，未调用合成")
        reason = "服务尚未就绪" if probe.state == "loading" else "返回的接口定义与语音服务不符"
    except Exception as exc:
        reason = f"无法确认语音服务（{type(exc).__name__}）"
    sovits_dir = _env("GPT_SOVITS_DIR")
    if sovits_dir and Path(sovits_dir).is_dir():
        reason += "，目录已配置，请检查启动状态"
    return CheckItem("GPT-SoVITS", False, reason)


def check_sqlite() -> CheckItem:
    """单独打开只读连接。状态检查不会创建缺失的数据库、补建表或修改日志模式。"""
    from src.bot_core import sqlite_store as store

    path = Path(store.DEFAULT_DB)
    if not path.is_file():
        return CheckItem("SQLite", False, "尚未找到聊天数据库")
    try:
        with store.readonly(path, timeout=3) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        missing = sorted({"topics", "stickers", "chat_sessions", "meta"} - tables)
        if missing:
            return CheckItem("SQLite", False, f"库可读但缺表：{', '.join(missing)}")
        return CheckItem("SQLite", True, f"可读 {path.name}（约 {path.stat().st_size // 1024} KB）")
    except (OSError, sqlite3.Error) as exc:
        return CheckItem("SQLite", False, f"不可用：{type(exc).__name__}")


async def run_checks(bot: Any | None = None) -> list[CheckItem]:
    """并行检查，报告顺序固定。调用者取消时同时取消仍在等待的协程。"""
    return list(await asyncio.gather(
        check_onebot(bot), check_deepseek(), check_gptsovits(), asyncio.to_thread(check_sqlite),
    ))


def format_chinese_summary(items: list[CheckItem], *, title: str = "【机器人状态】") -> str:
    lines = [title]
    for it in items:
        mark = "正常" if it.ok else "异常"
        lines.append(f"· {it.name}：{mark} — {it.detail}")
    bad = sum(1 for it in items if not it.ok)
    if bad:
        lines.append(f"共 {bad} 项需要留意。")
    else:
        lines.append("全部检查通过。")
    return "\n".join(lines)


async def soft_startup_check() -> None:
    """启动时非阻塞软检查：只写日志，不发消息。"""
    try:
        items = await run_checks(None)
        summary = format_chinese_summary(items, title="[health] 启动软检查")
        if all(i.ok for i in items):
            logger.info(summary.replace("\n", " | "))
        else:
            logger.warning(summary.replace("\n", " | "))
    except Exception as exc:
        logger.warning(f"[health] 启动软检查失败：{type(exc).__name__}: {exc}")
