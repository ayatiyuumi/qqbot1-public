"""用 RSSHub 已配置的登录凭据搜索 X 用户，返回用于挑选订阅的公开资料。

RSS 时间线没有用户搜索及粉丝数，因此这里请求 X 的用户搜索接口。接口编号与功能
参数从公开的接口元数据读取并缓存；Cookie 只发送到 x.com，不写日志或候选结果。

search_people 是公开入口：取得现有登录态和接口元数据 → 建会话 →
搜索一页用户 → 补查已知同名账号 → 按完整同名和粉丝数排序。
这里只给候选，不写订阅；用户选择账号后的持久化操作在 handlers。
"""

import asyncio
import json
import re
import secrets

import httpx

from src.bot_core.shared_cache import TTLCache
from src.bot_core.x_login import twitter_auth_token
from src.bot_core.x_metadata import load_metadata

from . import config


_metadata = TTLCache(capacity=1, ttl=3600)


class UserSearchError(ValueError):
    """可直接展示的搜索错误；禁止携带 Cookie 或请求头。"""


def _auth_token() -> str:
    """复用 RSSHub / 浏览器保存的 TWITTER_AUTH_TOKEN，只读取这一项。"""
    token = twitter_auth_token()
    if not token:
        raise UserSearchError("未找到 X 登录态；请运行 scripts/login_cookies.py 登录 X，或检查 RSSHub 配置。")
    return token


async def _api_metadata(client: httpx.AsyncClient) -> dict:
    """缓存一小时，避免每次昵称搜索都下载接口元数据。"""
    return await load_metadata(
        client, _metadata, error=UserSearchError,
        unavailable="无法读取 X 搜索接口参数，请稍后重试。",
        invalid="X 搜索接口参数格式不兼容。",
        missing_auth="X 搜索接口缺少公开的客户端认证参数。",
    )


def _profile(user: dict) -> dict | None:
    """兼容新版分区资料和旧版 legacy 资料；缺失计数显示未知，不冒充零。"""
    core = user.get("core") or {}
    legacy = user.get("legacy") or {}
    account = core.get("screen_name") or legacy.get("screen_name") or ""
    if not _valid_account(account):
        return None
    counts = user.get("relationship_counts") or {}
    tweets = user.get("tweet_counts") or {}
    bio = user.get("profile_bio") or {}
    location = user.get("location") or {}

    def count(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    return {
        "screen_name": account,
        "name": core.get("name") or legacy.get("name") or account,
        "followers": count(counts.get("followers", legacy.get("followers_count"))),
        "following": count(counts.get("following", legacy.get("friends_count"))),
        "posts": count(tweets.get("tweets", legacy.get("statuses_count"))),
        "description": bio.get("description") or legacy.get("description") or "",
        "location": location.get("location", "") if isinstance(location, dict) else str(location),
        "created_at": core.get("created_at") or legacy.get("created_at") or "",
        "protected": bool((user.get("privacy") or {}).get("protected", legacy.get("protected", False))),
        "verified": bool(user.get("is_blue_verified") or (user.get("verification") or {}).get("verified") or legacy.get("verified")),
    }


def _valid_account(account: object) -> bool:
    """公开资料中的账号名也要检查，避免拼出无效的订阅命令。"""
    return isinstance(account, str) and bool(re.fullmatch(r"[A-Za-z0-9_]{1,15}", account))


def _users(data: object) -> list[dict]:
    """只提取用户条目，不把搜索结果里其它嵌套数据当作账号。"""
    result: dict[str, dict] = {}

    def visit(value):
        if isinstance(value, dict):
            if value.get("__typename") == "User":
                profile = _profile(value)
                if profile:
                    result[profile["screen_name"].casefold()] = profile
                return
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(data)
    return list(result.values())


async def _query(client: httpx.AsyncClient, metadata: dict, operation: str, variables: dict, headers: dict) -> dict:
    """固定请求 x.com，仅从元数据取编号，避免凭据被发送到其它域名。"""
    spec = metadata["graphql"].get(operation) or {}
    query_id = spec.get("queryId", "")
    if not isinstance(query_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", query_id):
        raise UserSearchError("X 搜索接口编号不可用。")
    url = f"https://x.com/i/api/graphql/{query_id}/{operation}"
    features = spec.get("features") or {}
    if operation == "SearchTimeline":
        response = await client.post(url, headers=headers, json={"variables": variables, "features": features, "queryId": query_id})
    else:
        response = await client.get(url, headers=headers, params={"variables": json.dumps(variables), "features": json.dumps(features)})
    if response.status_code in {401, 403}:
        raise UserSearchError("X 用户搜索被拒绝，请检查登录 Cookie 是否失效或账号受限。")
    if response.status_code == 429:
        raise UserSearchError("X 用户搜索已限流，请稍后再试。")
    if response.status_code != 200:
        raise UserSearchError(f"X 用户搜索失败（HTTP {response.status_code}）。")
    data = response.json()
    if not isinstance(data, dict):
        raise UserSearchError("X 用户搜索返回了不兼容的数据。")
    errors = data.get("errors")
    if errors:
        codes = {item.get("code") for item in errors if isinstance(item, dict)} if isinstance(errors, list) else set()
        if codes & {32, 89, 215}:
            raise UserSearchError("X 用户搜索登录态失效，请更新 RSSHub 的 Cookie。")
        if 88 in codes:
            raise UserSearchError("X 用户搜索已限流，请稍后再试。")
        raise UserSearchError("X 用户搜索返回错误，请稍后重试。")
    if not isinstance(data.get("data"), dict):
        raise UserSearchError("X 用户搜索没有返回完整数据，请稍后重试。")
    return data


async def search_people(nickname: str, known_accounts: list[str] | None = None) -> list[dict]:
    """搜索一页候选；补上本地已知同名订阅的资料，再将完整同名者排在前面。"""
    token = _auth_token()
    cfg = config._load_config()
    kwargs = {"timeout": config._TIMEOUT, "trust_env": False, "follow_redirects": False}
    proxy = config._proxy(cfg)
    if proxy:
        kwargs["proxy"] = proxy
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            metadata = await _api_metadata(client)
            csrf = secrets.token_hex(16)
            client.cookies.set("auth_token", token, domain=".x.com", path="/")
            client.cookies.set("ct0", csrf, domain=".x.com", path="/")
            # 登录主页会刷新 Cookie；不用输出或持久化任何响应 Cookie。
            await client.get("https://x.com", follow_redirects=True)
            csrf = next((cookie.value for cookie in client.cookies.jar if cookie.name == "ct0"), csrf)
            headers = {
                "authorization": metadata["header"]["authorization"],
                "x-csrf-token": csrf,
                "x-twitter-auth-type": "OAuth2Session",
                "x-twitter-active-user": "yes",
                "content-type": "application/json",
                "referer": "https://x.com/",
                "user-agent": "Mozilla/5.0",
            }
            data = await _query(client, metadata, "SearchTimeline", {"rawQuery": nickname, "count": 20, "querySource": "typed_query", "product": "People"}, headers)
            profiles = {user["screen_name"].casefold(): user for user in _users(data)}
            semaphore = asyncio.Semaphore(3)

            async def supplement(account: str):
                if account.casefold() in profiles or not _valid_account(account):
                    return
                async with semaphore:
                    try:
                        data = await _query(client, metadata, "UserByScreenName", {"screen_name": account, "withSafetyModeUserFields": True}, headers)
                    except UserSearchError:
                        return
                for user in _users(data):
                    profiles[user["screen_name"].casefold()] = user

            await asyncio.gather(*(supplement(account) for account in (known_accounts or [])[:8]))
        return sorted(profiles.values(), key=lambda user: (user["name"].casefold() != nickname.casefold(), -(user["followers"] or 0)))
    except UserSearchError:
        raise
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise UserSearchError("X 用户搜索暂时不可用，请检查代理连接后重试。") from None
