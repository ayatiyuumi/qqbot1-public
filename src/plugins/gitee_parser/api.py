"""Gitee API：仓库信息、README 解码，以及中文介绍。

Gitee 的 README 接口返回 JSON，content 通常是 Base64，不能直接当正文使用。

调用顺序由 handlers.py 安排：先调用 _fetch_repo_info，内部用 _format_repo 将仓库资料整理成文字；
再独立调用 _fetch_readme 读取并限制 README 长度，供 summary.py 总结。
这里只负责平台HTTP接口，不注册命令；总结与截图分别在 summary.py、screenshot.py。
"""

import base64
import binascii

import httpx
from nonebot.log import logger

from . import config


def _format_repo(d: dict) -> str:
    """兼容 Gitee 的字符串 license，以及部分接口中的对象形式。"""
    license_value = d.get("license") or "—"
    if isinstance(license_value, dict):
        license_value = license_value.get("spdx_id") or license_value.get("name") or "—"
    lines = [f"Gitee 仓库：{d.get('full_name') or d.get('name') or ''}"]
    if d.get("description"):
        lines.append(f"简介：{str(d['description']).strip()}")
    lines.append(
        f"星标：{d.get('stargazers_count') or 0}  Fork：{d.get('forks_count') or 0}"
    )
    lines.append(f"语言：{d.get('language') or '未知'}  许可证：{license_value}")
    topics = d.get("topics") or []
    if isinstance(topics, list) and topics:
        lines.append("标签：" + " / ".join(str(t) for t in topics[:5]))
    if d.get("html_url"):
        lines.append(f"链接：{d['html_url']}")
    return "\n".join(lines)


async def _request(owner: str, repo: str, suffix: str = "") -> httpx.Response | None:
    """请求固定的官方 API；不记录带 token 的请求 URL，也不携带它跟随跳转。"""
    token = config._cfg("gitee_token")
    params = {"access_token": token} if token else {}
    try:
        async with httpx.AsyncClient(timeout=config._API_TIMEOUT) as client:
            return await client.get(
                f"https://gitee.com/api/v5/repos/{owner}/{repo}{suffix}",
                params=params,
                headers={"Accept": "application/json", "User-Agent": "qqbot1-gitee-parser"},
            )
    except httpx.HTTPError as exc:
        logger.warning(f"[gitee] API 请求失败：{type(exc).__name__}")
        return None


async def _fetch_repo_info(owner: str, repo: str) -> str | None:
    """信息不可用时返回 None，让截图仍有机会返回结果。"""
    resp = await _request(owner, repo)
    if resp is None:
        return None
    if resp.status_code == 404:
        return f"仓库 {owner}/{repo} 不存在，或为私有仓库"
    if resp.status_code != 200:
        logger.warning(f"[gitee] 仓库 API 返回 {resp.status_code}")
        return None
    try:
        data = resp.json()
        return _format_repo(data) if isinstance(data, dict) else None
    except (ValueError, TypeError):
        logger.warning("[gitee] 仓库信息格式无效")
        return None


async def _fetch_readme(owner: str, repo: str) -> str | None:
    """解码 README 并限制长度；空文件、错误响应和未知编码均跳过。"""
    resp = await _request(owner, repo, "/readme")
    if resp is None or resp.status_code != 200:
        return None
    try:
        data = resp.json()
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            return None
        content = data["content"]
        encoding = data.get("encoding", "base64")
        if encoding == "base64":
            content = base64.b64decode("".join(content.split()), validate=True).decode("utf-8", errors="replace")
        elif encoding not in ("utf-8", "text"):
            return None
        return content.strip()[:config.README_MAX_CHARS] or None
    except (ValueError, TypeError, binascii.Error):
        logger.warning("[gitee] README 格式无效，跳过总结正文")
        return None
