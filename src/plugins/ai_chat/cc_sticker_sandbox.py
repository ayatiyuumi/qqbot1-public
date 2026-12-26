"""CC 图像工具的 Windows 进程隔离和宿主机模型转接。"""

import asyncio
import hmac
import importlib.util
import json
import os
import secrets
import socket
import subprocess
from contextlib import contextmanager, suppress
from pathlib import Path

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from scripts.cc_sticker_tool import search_catalog

from . import config


_TOOL_DIR = config._env_setting("QQBOT_CLAUDE_CODE_DIR")
ROOT = (Path(_TOOL_DIR) if _TOOL_DIR else Path.home() / ".qqbot-tools" / "ClaudeCode") / "group-sandbox"
EXECUTOR = ROOT / "package" / "bin" / "x64" / "wxc-exec.exe"
JOBS = ROOT / "jobs"
BRIDGE = ROOT.parent / "grok_bridge.py"
MODEL = "grok-4.7"
_GROK_URL = "http://127.0.0.1:18787/v1"
_SEARCH = "mcp__qq_stickers__search"
_MAX_REQUEST_BYTES = 256 * 1024


def _credential() -> str:
    for model in config.load_models():
        if model.get("command") == "grok" and model.get("model") == MODEL:
            key = str(model.get("api_key") or "").strip()
            if str(model.get("base_url", "")).rstrip("/") == _GROK_URL and key:
                return key
    raise ValueError("Local Grok routing or credential unavailable.")


def _image_allowed(block: dict, image_data: dict[str, bool]) -> bool:
    source = block.get("source") or {}
    return (block.get("type") == "image" and source.get("type") == "base64"
            and source.get("media_type") in ("image/jpeg", "image/png", "image/webp")
            and source.get("data") in image_data)


def _validate_model_content(body: dict, allowed_tools=(_SEARCH,), image_data: dict[str, bool] | None = None) -> set[str]:
    """仅通过本轮工具提供的文字和图片；图片 URL 无法进入上游。"""
    images = image_data or {}
    seen: set[str] = set()
    for message in body["messages"]:
        if message["role"] not in ("system", "user", "assistant"):
            raise ValueError("Unsupported message role.")
        content = message["content"]
        if isinstance(content, str):
            continue
        for block in content:
            if block["type"] == "text":
                continue
            if _image_allowed(block, images):
                seen.add(block["source"]["data"])
                continue
            if block["type"] == "tool_use" and block["name"] in allowed_tools:
                continue
            if block["type"] == "tool_result":
                result = block["content"]
                if isinstance(result, str) or all(item["type"] == "text" or _image_allowed(item, images) for item in result):
                    if isinstance(result, list):
                        seen.update(item["source"]["data"] for item in result if item["type"] == "image")
                    continue
            raise ValueError("Unsupported content or tool.")
    return seen


def _add_model_route(
    mcp: FastMCP, session_key: str, allowed_tools: tuple[str, ...],
    model_turns: int, output_tokens: int, image_data: dict[str, bool] | None,
) -> None:
    from src.bot_core import debug_trace
    trace = debug_trace.current()
    debug_trace.register_secret(session_key)
    spec = importlib.util.spec_from_file_location("cc_grok_bridge", BRIDGE)
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    upstream_key = _credential()
    debug_trace.register_secret(upstream_key)
    remaining = model_turns
    max_body = 8 * 1024 * 1024 if image_data is not None else _MAX_REQUEST_BYTES

    @mcp.custom_route("/v1/messages", methods=["POST"])
    async def messages(request: Request) -> Response:
        nonlocal remaining
        key = request.headers.get("x-api-key") or request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(key.encode(), session_key.encode()):
            return JSONResponse({"error": "Invalid session key."}, status_code=401)
        try:
            length = int(request.headers.get("Content-Length", "0"))
            if not 0 < length <= max_body:
                raise ValueError("Invalid request size.")
            body = await request.json()
            if body["model"] != MODEL or any(tool["name"] not in allowed_tools for tool in body.get("tools", [])):
                raise ValueError("Unsupported model or tool.")
            seen = _validate_model_content(body, allowed_tools, image_data)
            body["max_tokens"] = min(int(body["max_tokens"]), output_tokens)
            payload = bridge.to_openai(body)
        except (AttributeError, TypeError, ValueError, KeyError):
            return JSONResponse({"error": "Invalid model request."}, status_code=400)
        if not remaining:
            return JSONResponse({"error": "Model request limit reached."}, status_code=429)
        remaining -= 1
        debug_trace.note("cc.model.request", {"remaining": remaining, "model": payload.get("model"),
                                              "messages": payload.get("messages"), "tools": allowed_tools}, trace=trace)
        try:
            async with httpx.AsyncClient(timeout=25, trust_env=False, follow_redirects=False) as client:
                result = await client.post(
                    f"{_GROK_URL}/chat/completions", json=payload,
                    headers={"Authorization": f"Bearer {upstream_key}"},
                )
                result.raise_for_status()
                reply = bridge.to_anthropic(result.json())
                debug_trace.note("cc.model.response", {"content": reply.get("content"),
                                                       "usage": reply.get("usage"), "stop_reason": reply.get("stop_reason")}, trace=trace)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
            debug_trace.note("cc.model.error", {"type": type(exc).__name__, "error": str(exc)}, level="WARNING", trace=trace)
            return JSONResponse({"error": "Grok could not complete the request."}, status_code=502)
        if image_data is not None:
            image_data.update((data, True) for data in seen)
        if not body.get("stream"):
            return JSONResponse(reply)
        events = b"".join(b"event: " + event["type"].encode() + b"\ndata: " + bridge.json_bytes(event) + b"\n\n"
                          for event in bridge.sse_events(reply))
        return Response(events, media_type="text/event-stream")


class _LocalServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # NoneBot owns the process signal handlers.
        yield


def available() -> bool:
    return os.name == "nt" and EXECUTOR.is_file() and BRIDGE.is_file() and JOBS.is_dir()


async def run(command: list[str], text: str, inputs: Path, work: Path, catalog: list[dict]) -> tuple[bytes, set[str]]:
    """启动选表情包的低权限容器。"""
    offered: set[str] = set()
    mcp = FastMCP("qq_stickers", stateless_http=True, json_response=True)

    @mcp.tool()
    def search(query: str) -> str:
        """搜表情包候选。传简短中文关键词，多个关键词用空格分开。"""
        matches = search_catalog(catalog, query)
        offered.update(row["id"] for row in matches)
        return json.dumps(matches, ensure_ascii=False)

    output = await run_agent(command, text, inputs, work, mcp, allowed_tools=(_SEARCH,))
    return output, offered


async def run_agent(
    command: list[str], text: str, inputs: Path, work: Path, mcp: FastMCP, *,
    allowed_tools: tuple[str, ...], timeout: float = 14, model_turns: int = 3,
    output_tokens: int = 512, image_data: dict[str, bool] | None = None,
) -> bytes:
    """运行工具白名单固定的 CC，模型凭据和工具执行保留在宿主机。"""
    session_key = secrets.token_urlsafe(24)
    mcp.settings.streamable_http_path = f"/tools/{session_key}"
    _add_model_route(mcp, session_key, allowed_tools, model_turns, output_tokens, image_data)
    app = mcp.streamable_http_app()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
        (inputs / "mcp.json").write_text(json.dumps({"mcpServers": {mcp.name: {
            "type": "http", "url": f"{endpoint}/tools/{session_key}",
        }}}), encoding="utf-8")
        policy = _policy(command, inputs, work, endpoint, session_key, timeout=timeout, output_tokens=output_tokens)
        config_path = inputs.parent / "container.json"
        config_path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        server = _LocalServer(uvicorn.Config(app, log_config=None, access_log=False,
                                            lifespan="on", timeout_graceful_shutdown=1))
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    if serving.done():
                        raise RuntimeError("Isolated Claude Code model relay did not start.")
                    await asyncio.sleep(0.01)
            return await _execute(config_path, text, timeout=timeout + 2)
        finally:
            server.should_exit = True
            await serving


def _policy(
    command: list[str], inputs: Path, work: Path, endpoint: str, session_key: str, *,
    timeout: float = 14, output_tokens: int = 512,
) -> dict:
    system_root = os.environ["SystemRoot"]
    env = {
        "SystemRoot": system_root, "PATH": str(Path(system_root) / "System32"),
        "LOCALAPPDATA": str(work), "APPDATA": str(work), "USERPROFILE": str(work),
        "HOME": str(work), "TEMP": str(work), "TMP": str(work),
        "CLAUDE_CONFIG_DIR": str(work), "CLAUDE_CODE_TMPDIR": str(work),
        "ANTHROPIC_BASE_URL": endpoint, "ANTHROPIC_API_KEY": session_key,
        "ANTHROPIC_MODEL": MODEL, "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL,
        "NO_PROXY": "127.0.0.1", "ENABLE_TOOL_SEARCH": "false", "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(output_tokens),
        "API_TIMEOUT_MS": "25000", "CLAUDE_CODE_MAX_RETRIES": "0",
    }
    return {
        "version": "1.0.0", "containment": "processcontainer",
        "process": {"commandLine": subprocess.list2cmdline(command), "cwd": str(work),
                    "env": [f"{key}={value}" for key, value in env.items()], "timeout": int(timeout * 1000)},
        "filesystem": {"readonlyPaths": [str(inputs), str(Path(command[0]).parent)],
                       "readwritePaths": [str(work)]},
        # MXC requires this ingress policy for an unpackaged host proxy. WFP scopes outbound traffic to endpoint.
        "network": {"egress": {"default": "deny"}, "ingress": {"default": "allow", "hostLoopback": "allow"}},
        "runtimeConfig": {"networkProxy": endpoint},
        "ui": {"disable": True, "clipboard": "none", "injection": False},
    }


async def _execute(config_path: Path, text: str, *, timeout: float = 16) -> bytes:
    from src.bot_core import debug_trace
    process = await asyncio.create_subprocess_exec(
        str(EXECUTOR), str(config_path), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(text.encode("utf-8")), timeout=timeout)
        debug_trace.note("cc.process", {"exit_code": process.returncode, "stderr": stderr.decode("utf-8", errors="replace")})
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        raise RuntimeError("Isolated Claude Code exited unsuccessfully.")
    return stdout
