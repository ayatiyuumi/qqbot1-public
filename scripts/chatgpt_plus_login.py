"""通过本机浏览器连接 ChatGPT 套餐。项目根目录执行 python -m scripts.chatgpt_plus_login。"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import secrets
import subprocess
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
import webbrowser

from filelock import FileLock, Timeout
import httpx
import jwt

from src.bot_core import chatgpt_plus as plus

CALLBACK_PATH = "/auth/callback"
DYNAMIC_CLIENT = "dynamic_agent_client"
APP_NAME = "qqbot1"
SCOPES = f"openid profile email offline_access resource.invoke {plus.PLAN_SCOPE}"
MODEL_PREFERENCES = ("gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra")
CALLBACK_WAIT_SECONDS = 600


def authorization_url(profile: dict, callback: str, verifier: str, state: str, nonce: str) -> str:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    issued = profile.get("client_id")
    fields = {
        "response_type": "code",
        "client_id": issued or DYNAMIC_CLIENT,
        "ext_agent_host_id": profile["host_id"],
        "redirect_uri": callback,
        "scope": SCOPES,
        "resource": plus.RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if not issued:
        fields["agent_name_hint"] = APP_NAME
    return f"{plus.ISSUER}/api/accounts/authorize?{urlencode(fields)}"


class LoopbackServer(HTTPServer):
    def get_request(self):
        socket, address = super().get_request()
        socket.settimeout(5)
        return socket, address


class LoopbackCallback(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        # 默认访问日志会带有 OAuth 授权码。
        pass

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        fields = parse_qs(parsed.query)
        states = fields.get("state", [])
        if parsed.path == "/ready":
            self._show(200, "qqbot1 正在等待 ChatGPT 授权。")
            return
        if parsed.path == "/done":
            self._show(200, "已收到授权结果。请返回 Codex 查看连接状态。")
            return
        if (parsed.path != CALLBACK_PATH or len(states) != 1 or not states[0].isascii()
                or not secrets.compare_digest(states[0], self.server.oauth_state)):
            self._show(400, "这不是本次授权发出的回调。请返回授权页面重试。")
            return
        self.server.callback = fields
        self.send_response(303)
        self.send_header("Location", "/done")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _show(self, code: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def open_authorization_browser(url: str, chrome_profile: str | None) -> None:
    if chrome_profile is None:
        if not webbrowser.open_new_tab(url):
            raise plus.PlusError("无法打开浏览器。请在本机桌面终端运行连接脚本。")
        return
    local = os.getenv("LOCALAPPDATA", "")
    user_data = Path(local) / "Google" / "Chrome" / "User Data"
    if not local or Path(chrome_profile).name != chrome_profile or not (user_data / chrome_profile / "Preferences").is_file():
        raise plus.PlusError("找不到指定的 Chrome 用户配置目录。")
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if root := os.getenv(key):
            chrome = Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if chrome.is_file():
                try:
                    subprocess.Popen(
                        [chrome, f"--profile-directory={chrome_profile}", "--new-window", url],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                except OSError:
                    raise plus.PlusError("无法打开指定的 Chrome 配置。") from None
                return
    raise plus.PlusError("未找到本机 Chrome。")


def get_callback(profile: dict, chrome_profile: str | None) -> tuple[dict, str, str, str]:
    verifier, state, nonce = (secrets.token_urlsafe(48) for _ in range(3))
    with LoopbackServer(("127.0.0.1", 0), LoopbackCallback) as server:
        server.oauth_state = state
        server.callback = None
        server.timeout = 0.5
        callback = f"http://127.0.0.1:{server.server_port}{CALLBACK_PATH}"
        open_authorization_browser(authorization_url(profile, callback, verifier, state, nonce), chrome_profile)
        print(f"已打开 OpenAI 授权页，回调监听 127.0.0.1:{server.server_port}，等待 10 分钟。", flush=True)
        deadline = time.monotonic() + CALLBACK_WAIT_SECONDS
        while server.callback is None and time.monotonic() < deadline:
            server.handle_request()
        if server.callback is None:
            raise plus.PlusError("没有收到浏览器授权回调。可重新运行连接脚本。")
        server.timeout = 1.0
        server.handle_request()  # 让浏览器跳转到不含授权码的页面。
        return server.callback, callback, verifier, nonce


def verified_subject(client: httpx.Client, token: str, client_id: str, nonce: str) -> str:
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise ValueError("unexpected signature algorithm")
        response = client.get(f"{plus.ISSUER}/.well-known/jwks.json")
        response.raise_for_status()
        key_data = next(key for key in response.json()["keys"] if key["kid"] == header["kid"])
        signing_key = jwt.PyJWK.from_dict(key_data, algorithm="RS256").key
        claims = jwt.decode(token, signing_key, algorithms=["RS256"], issuer=plus.ISSUER,
                            audience=client_id, options={"require": ["sub", "exp", "iat", "iss", "aud", "nonce"]})
        if not secrets.compare_digest(claims["nonce"], nonce) or not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("invalid identity")
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, TypeError, ValueError, StopIteration):
        raise plus.PlusError("无法核实 OpenAI 返回的账户身份，请重新运行授权。") from None
    return claims["sub"]


def login(owner: str, chrome_profile: str | None) -> None:
    directory = plus.profile_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / "login.lock", timeout=0):
        with FileLock(directory / "connection.lock", timeout=20):
            profile = plus.read_profile()
            if profile.get("owner_qq") not in (None, owner):
                raise plus.PlusError("本机已有绑定其他 QQ 的 ChatGPT 连接。")
            if not profile.get("host_id"):
                profile["host_id"] = uuid4().urn
                plus.save_profile(profile)
        fields, callback, verifier, nonce = get_callback(profile, chrome_profile)
        if fields.get("error"):
            raise plus.PlusError("浏览器没有完成 ChatGPT 套餐授权。")
        codes = fields.get("code", [])
        clients = fields.get("client_id") or [profile.get("client_id")]
        if len(codes) != 1 or len(clients) != 1 or clients[0] in (None, DYNAMIC_CLIENT):
            raise plus.PlusError("授权回调缺少此应用的有效注册信息。")
        client_id = clients[0]
        if profile.get("client_id") not in (None, client_id):
            raise plus.PlusError("OpenAI 返回的应用注册信息与当前连接不一致。")
        with httpx.Client(proxy=plus.proxy_address(), timeout=18, trust_env=False) as client:
            data = plus.request_tokens(client, {
                "grant_type": "authorization_code", "client_id": client_id,
                "code": codes[0], "redirect_uri": callback, "code_verifier": verifier,
            })
            tokens = plus.token_fields(data)
            subject = verified_subject(client, data.get("id_token", ""), client_id, nonce)
        if profile.get("subject") not in (None, subject):
            raise plus.PlusError("本次登录的账号与已绑定的 ChatGPT 账号不一致。")
        profile.update(tokens, client_id=client_id, subject=subject, owner_qq=owner)
        with FileLock(directory / "connection.lock", timeout=20):
            plus.save_profile(profile)
        print("ChatGPT 套餐权限已保存。", flush=True)
        _show_status(owner)


def _show_status(owner: str) -> None:
    profile = plus.active_profile(owner)
    models = plus.model_catalog(profile["access_token"])
    model = profile.get("model")
    if model not in models:
        model = next((name for name in MODEL_PREFERENCES if name in models), next(iter(models)))
        with FileLock(plus.profile_dir() / "connection.lock", timeout=20):
            current = plus.read_profile()
            current["model"] = model
            plus.save_profile(current)
    print(f"连接可用。QQ /gpt 使用 {models[model]}（{model}）。", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("login", "status", "test"), nargs="?", default="login")
    parser.add_argument("--chrome-profile", help="用指定的 Chrome 用户配置目录打开授权页")
    args = parser.parse_args()
    try:
        owner = plus.configured_owner()
        if not owner:
            raise plus.PlusError("请先确认 ai_memory 角色只有你的 QQ。")
        if args.command == "login":
            login(owner, args.chrome_profile)
        elif args.command == "status":
            with FileLock(plus.profile_dir() / "login.lock", timeout=0):
                _show_status(owner)
        else:
            answer = asyncio.run(plus.ask(owner, "只回复这一串字符，不加标点：QQBOT-GPT-OK"))
            if answer.strip() != "QQBOT-GPT-OK":
                raise plus.PlusError("套餐接口返回了文本，但测试回执不符合预期。")
            print("套餐推理实测通过。", flush=True)
    except (plus.PlusError, Timeout) as exc:
        raise SystemExit(str(exc) if isinstance(exc, plus.PlusError) else "有另一个 ChatGPT 连接操作正在运行。") from None


if __name__ == "__main__":
    main()
