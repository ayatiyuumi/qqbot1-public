"""本机 ChatGPT 套餐连接。只使用此应用自己的 OAuth 凭据。"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import tempfile
import time

import httpx

from src.bot_core.json_store import load_json
from src.proxy_access import first_available_proxy

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
PLAN_SCOPE = "chatgpt.tokens.use.direct"


class PlusError(RuntimeError):
    """可以显示给用户的错误，内容中不包含凭据和请求详情。"""


def configured_owner() -> str:
    """沿用本机唯一的 AI 记忆维护者，授权记录还会绑定当时的 QQ。"""
    try:
        path = Path(__file__).resolve().parents[1] / "admin_roles.json"
        owners = load_json(path)["roles"]["ai_memory"]
        if isinstance(owners, list) and len(owners) == 1:
            owner = str(owners[0]).strip()
            if owner.isascii() and owner.isdigit():
                return owner
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return ""


def profile_dir() -> Path:
    local = os.getenv("LOCALAPPDATA")
    if os.name != "nt" or not local:
        raise PlusError("此连接使用 Windows 的当前用户凭据存储。")
    return Path(local) / "qqbot1" / "chatgpt-plus"


def read_profile() -> dict:
    from win32crypt import CryptUnprotectData

    try:
        encrypted = (profile_dir() / "connection.dpapi").read_bytes()
    except FileNotFoundError:
        return {}
    try:
        _, raw = CryptUnprotectData(encrypted, None, None, None, 1)
        profile = json.loads(raw)
        if not isinstance(profile, dict):
            raise ValueError("invalid profile")
    except Exception:
        raise PlusError("无法读取本机 ChatGPT 连接，请在同一 Windows 用户下重新授权。") from None
    return profile


def save_profile(profile: dict) -> None:
    from win32crypt import CryptProtectData

    directory = profile_dir()
    directory.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(profile, ensure_ascii=False).encode("utf-8")
    encrypted = CryptProtectData(raw, "qqbot1 ChatGPT plan", None, None, None, 1)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".connection-", delete=False) as file:
        staged = Path(file.name)
        file.write(encrypted)
    try:
        os.replace(staged, directory / "connection.dpapi")
    finally:
        staged.unlink(missing_ok=True)


def proxy_address() -> str | None:
    """沿用项目出站代理，避免把本机 OAuth 回调送进代理。"""
    return first_available_proxy() or None


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def request_tokens(client: httpx.Client, fields: dict, *, refresh: bool = False) -> dict:
    try:
        response = client.post(TOKEN_URL, data={**fields, "resource": RESOURCE})
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise PlusError("连接 OpenAI 授权服务失败，请检查网络后重试。") from None
    if response.status_code != 200 or not isinstance(data, dict):
        if refresh and isinstance(data, dict) and data.get("error") == "invalid_grant":
            raise PlusError("ChatGPT 授权已过期或被撤销，请重新连接。")
        raise PlusError(f"OpenAI 未接受授权请求（HTTP {response.status_code}）。")
    return data


def token_fields(data: dict, previous_scope: str = "") -> dict:
    scope = data.get("scope", previous_scope)
    if not isinstance(scope, str) or PLAN_SCOPE not in scope.split():
        raise PlusError("授权没有包含 ChatGPT 套餐使用权限，请重新连接并允许使用套餐。")
    try:
        access = data["access_token"]
        refresh = data["refresh_token"]
        expires_in = int(data["expires_in"])
        if not isinstance(access, str) or not isinstance(refresh, str) or not access or not refresh or expires_in < 1:
            raise ValueError("invalid token response")
    except (KeyError, TypeError, ValueError):
        raise PlusError("OpenAI 返回的授权缺少续期所需信息，请重新连接。") from None
    return {"access_token": access, "refresh_token": refresh, "scope": scope, "expires_at": time.time() + expires_in}


def active_profile(owner_qq: str) -> dict:
    """校验凭据所属 QQ，并串行刷新旋转的 refresh token。"""
    from filelock import FileLock, Timeout

    profile = read_profile()
    if owner_qq != profile.get("owner_qq") or PLAN_SCOPE not in profile.get("scope", "").split():
        raise PlusError("这个 QQ 尚未连接 ChatGPT 套餐。请在电脑上运行本地授权脚本。")
    if profile["expires_at"] > time.time() + 90:
        return profile
    try:
        with FileLock(profile_dir() / "connection.lock", timeout=20):
            profile = read_profile()
            if owner_qq != profile.get("owner_qq") or PLAN_SCOPE not in profile.get("scope", "").split():
                raise PlusError("ChatGPT 连接已变更，请重新授权。")
            if profile["expires_at"] <= time.time() + 90:
                with httpx.Client(proxy=proxy_address(), timeout=15, trust_env=False) as client:
                    data = request_tokens(client, {
                        "grant_type": "refresh_token",
                        "client_id": profile["client_id"],
                        "refresh_token": profile["refresh_token"],
                    }, refresh=True)
                profile.update(token_fields(data, profile["scope"]))
                save_profile(profile)
            return profile
    except Timeout:
        raise PlusError("ChatGPT 连接正在更新，稍后再试。") from None


def model_catalog(token: str) -> dict[str, str]:
    """读取已授权账号的模型，不进行推理。"""
    try:
        response = httpx.get(
            f"{RESOURCE}/models", headers=bearer(token), proxy=proxy_address(),
            timeout=15, trust_env=False,
        )
        response.raise_for_status()
        items = response.json()["models"]
        models = {
            item["slug"]: item.get("display_name") or item["slug"]
            for item in items if item.get("visibility") == "list" and item.get("slug")
        }
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        raise PlusError("已授权，但暂时无法读取此账号的 ChatGPT 套餐模型。") from None
    if not models:
        raise PlusError("当前授权账号没有可选的套餐模型。")
    return models


def _response_error(code: str = "", status: int = 0) -> PlusError:
    if code == "subscription_sharing_usage_limit_exceeded" or status == 429:
        return PlusError("ChatGPT 套餐额度已达上限。可以在 ChatGPT 的「设置 → 用量」查看恢复时间。")
    if code == "subscription_sharing_usage_unavailable" or status in (401, 403):
        return PlusError("当前 ChatGPT 套餐授权不可用，请在 ChatGPT 的「设置 → 用量」核对这项连接。")
    return PlusError("GPT 暂时无法完成这次请求，请稍后再试。")


async def ask(owner_qq: str, prompt: str, *, images: list[tuple[bytes, str]] | None = None) -> str:
    """一次独立问答，可带本轮选定的图片；只返回完整文字，不继承会话。"""
    profile = await asyncio.to_thread(active_profile, owner_qq)
    if not profile.get("model"):
        raise PlusError("ChatGPT 已授权。请在本机运行连接脚本的 status 子命令来选择可用模型。")
    proxy = await asyncio.to_thread(proxy_address)
    content = prompt if not images else [
        {"type": "input_text", "text": prompt},
        *({"type": "input_image", "image_url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"}
          for raw, mime in images[:3] if raw),
    ]
    payload = {
        "model": profile["model"],
        "input": [{"role": "user", "content": content}],
        "store": False,
        "stream": True,
    }
    try:
        async with asyncio.timeout(105), httpx.AsyncClient(
            proxy=proxy, trust_env=False, timeout=httpx.Timeout(65, connect=10),
        ) as client:
            async with client.stream(
                "POST", f"{RESOURCE}/responses",
                headers={**bearer(profile["access_token"]), "Accept": "text/event-stream"},
                json=payload,
            ) as response:
                if response.status_code != 200:
                    raise _response_error(status=response.status_code)
                return await read_text_response(response)
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise PlusError("GPT 请求没有完整返回，请稍后再试。") from None


async def read_text_response(response: httpx.Response) -> str:
    chunks = []
    fields = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            fields.append(line[5:].lstrip(" "))
        if line or not fields:
            continue
        raw = "\n".join(fields)
        fields.clear()
        if raw == "[DONE]":
            break
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise PlusError("GPT 返回的响应格式有误，请稍后再试。")
        kind = event.get("type")
        if kind == "response.output_text.delta" and isinstance(event.get("delta"), str):
            chunks.append(event["delta"])
        elif kind == "response.completed":
            answer = "".join(chunks).strip()
            if answer:
                return answer
            raise PlusError("GPT 完成了请求，但没有返回文字。")
        elif kind in {"response.failed", "error"}:
            detail = event.get("response")
            error = detail.get("error") if isinstance(detail, dict) else event.get("error")
            raise _response_error(code=(error if isinstance(error, dict) else event).get("code", ""))
        elif kind == "response.incomplete":
            break
    raise PlusError("GPT 请求没有完整返回，请稍后再试。")
