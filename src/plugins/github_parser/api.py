"""github_parser 的 GitHub API 调用。

集中放：拉取仓库信息、拉取 README 原文，以及把仓库信息拼成中文介绍。

调用顺序由 handlers.py 安排：先调用 _fetch_repo_info，内部用 _format_repo 将仓库资料整理成文字；
再独立调用 _fetch_readme 读取并限制 README 长度，供 summary.py 总结。
这里只负责平台HTTP接口，不注册命令；总结与截图分别在 summary.py、screenshot.py。
"""

# httpx：调 GitHub API
import httpx

from nonebot.log import logger

from . import config


# 拉取仓库信息（GitHub 官方 API）

def _format_repo(d: dict) -> str:
    """把 API 返回的仓库信息拼成一段简短的中文介绍。"""
    full = d.get("full_name") or ""
    desc = (d.get("description") or "").strip()
    star = d.get("stargazers_count") or 0
    fork = d.get("forks_count") or 0
    lang = d.get("language") or "—"
    lic = (d.get("license") or {}).get("spdx_id") or "—"
    topics = d.get("topics") or []
    html = d.get("html_url") or ""

    lines = [f"GitHub 仓库：{full}"]
    if desc:
        lines.append(f"简介：{desc}")
    lines.append(f"星标：{star}  Fork：{fork}")
    lines.append(f"语言：{lang}  许可证：{lic}")
    if topics:
        lines.append("标签：" + " / ".join(topics[:5]))
    if html:
        lines.append(f"链接：{html}")
    return "\n".join(lines)


async def _fetch_repo_info(owner: str, repo: str):
    """拉取仓库信息，成功返回文字，失败返回 None（截图仍会照常进行）。"""
    token = config._cfg("github_token")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "qqbot1-github-parser",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = f"https://api.github.com/repos/{owner}/{repo}"
    try:
        async with httpx.AsyncClient(
            timeout=config._API_TIMEOUT, follow_redirects=True
        ) as client:
            resp = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning(f"[github] 请求仓库信息失败：{exc}")
        return None

    if resp.status_code == 404:
        return f"仓库 {owner}/{repo} 不存在，或为私有仓库"
    if resp.status_code == 403:
        logger.warning("[github] GitHub API 返回 403（多半触发了未登录限流，可配 GITHUB_TOKEN）")
        return None
    if resp.status_code != 200:
        return None

    try:
        return _format_repo(resp.json())
    except (ValueError, TypeError) as exc:
        logger.warning(f"[github] 解析仓库信息失败：{exc}")
        return None


async def _fetch_readme(owner: str, repo: str) -> str | None:
    """拉取仓库 README 原文（截断到 README_MAX_CHARS）；没有 README 时返回 None。"""
    token = config._cfg("github_token")
    headers = {
        "Accept": "application/vnd.github.raw+json",
        "User-Agent": "qqbot1-github-parser",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = f"https://api.github.com/repos/{owner}/{repo}/readme"
    try:
        async with httpx.AsyncClient(
            timeout=config._API_TIMEOUT, follow_redirects=True
        ) as client:
            resp = await client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        logger.warning(f"[github] 拉取 README 失败：{exc}")
        return None

    if resp.status_code != 200:
        return None

    text = resp.text.strip()
    if not text:
        return None
    return text[:config.README_MAX_CHARS]
