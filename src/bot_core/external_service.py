"""检查并按需启动本机 RSSHub / GPT-SoVITS，持续向监控台报告状态。

先读 probe_service 了解“端口可连”与“服务身份正确”的区别，再读 ExternalService._run
的启动和观测流程。启动器只在端口明确未被占用时提交独立 service_runner 进程；
未知或冲突状态不会当成“服务不存在”。停止机器人只停止观测，已启动的服务继续运行。
调用 start 后会联网探测本机端口，并可能创建进程、状态文件和服务日志。
"""
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import httpx
from src.bot_core import health
from src.bot_core.background import BackgroundTask, run_startup_worker
from src.bot_core.launcher_utils import RUNTIME_DIR, new_status_path, read_status


@dataclass(frozen=True)
class ServiceProbe:
    """一次只读探测的结果；error_type 保存异常类型，legacy 表示兼容旧服务。"""
    state: str
    error_type: str = ""
    legacy: bool = False


async def _json_or_text(client, url):
    """读取最多 512 KiB 的身份信息，返回 HTTP 状态码与文本，不假定一定是 JSON。"""
    async with client.stream("GET", url) as response:
        chunks = bytearray()
        async for chunk in response.aiter_bytes():
            chunks.extend(chunk)
            if len(chunks) > 512 * 1024:
                raise ValueError("服务身份响应过大")
        return response.status_code, chunks.decode("utf-8", errors="replace")


def _object(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _not_ready(code: int) -> ServiceProbe:
    if code >= 500:
        return ServiceProbe("loading", "ServiceUnavailable")
    return ServiceProbe("conflict", "ServiceIdentityMismatch")


async def probe_gptsovits_api(client, base: str) -> ServiceProbe:
    """启动器和状态命令只读同一份接口定义，不调用语音合成或模型切换接口。"""
    code, text = await _json_or_text(client, base + "/openapi.json")
    paths = _object(text).get("paths")
    required = {"/tts", "/set_gpt_weights", "/set_sovits_weights"}
    if code == 200 and isinstance(paths, dict) and required.issubset(paths):
        return ServiceProbe("ready")
    return _not_ready(code)


async def _probe_rsshub(client, base: str) -> ServiceProbe:
    """先查专用健康端点。旧版没有此端点，兼容首页的 RSSHub 标识。"""
    code, text = await _json_or_text(client, base + "/_qqbot1/health")
    data = _object(text)
    if data.get("service") == "qqbot1-rsshub":
        if code == 200 and data.get("status") == "ready":
            return ServiceProbe("ready")
        return ServiceProbe("loading", "ServiceUnavailable")
    if code >= 500:
        return _not_ready(code)
    code, text = await _json_or_text(client, base + "/")
    if code == 200 and re.search(r"<title>[^<]*RSSHub[^<]*</title>", text, re.I):
        return ServiceProbe("ready", legacy=True)
    return _not_ready(code)


async def probe_service(port, kind):
    """只有明确拒绝 TCP 连接才允许后续启动。超时、响应异常和身份冲突均保留现有实例。"""
    try:
        # Windows 关闭端口可能约两秒才返回拒绝，预留五秒。
        _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 5)
    except ConnectionRefusedError:
        return ServiceProbe("absent")
    except Exception as exc:
        return ServiceProbe("unknown", type(exc).__name__)

    try:
        writer.close()
        await writer.wait_closed()
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(timeout=2, trust_env=False, follow_redirects=False) as client:
            if kind == "rsshub":
                return await _probe_rsshub(client, base)
            return await probe_gptsovits_api(client, base)
    except Exception as exc:
        return ServiceProbe("unknown", type(exc).__name__)


class ExternalService:
    """持有启动参数和一个观测任务，不拥有已脱离机器人运行的服务生命周期。"""
    def __init__(self, name, *, kind, port, command, cwd, log_path, logger, env_factory=None, ready_timeout=120):
        self.name, self.kind, self.port = name, kind, port
        self.command, self.cwd, self.log_path = command, Path(cwd), Path(log_path)
        self.logger, self.env_factory = logger, env_factory
        self.ready_timeout = ready_timeout
        self.task = BackgroundTask(name + "-service", logger)
        self.runner = None
        self.status_path = None
        self.stopping = threading.Event()

    def start(self):
        # 停机仍在等待工作线程时，观测任务仍算运行中；重复 start 不得清掉停止标记。
        # 这段没有 await，同一事件循环中检查与启动之间不会被另一个协程插入。
        if self.task.running:
            return False
        self.stopping.clear()
        return self.task.start(self._run)

    async def stop(self):
        # 只取消观测；服务和独立的日志转发器继续运行，供下次启动复用。
        self.stopping.set()
        await self.task.stop()

    def _spawn(self):
        """在线程中创建独立日志转发进程，由它持锁并启动真正的服务。"""
        self.status_path = new_status_path(RUNTIME_DIR, self.name)
        command = [sys.executable, str(Path(__file__).with_name("service_runner.py")),
            "--cwd", str(self.cwd), "--log", str(self.log_path),
            "--lock", str(RUNTIME_DIR / f"{self.name}.lock"), "--status", str(self.status_path),
            "--", *self.command]
        env = self.env_factory() if self.env_factory else os.environ.copy()
        env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        if self.stopping.is_set():
            return
        self.runner = subprocess.Popen(command, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0))

    def _observe(self, result):
        health.service_state(self.name, result.state, error_type=result.error_type, legacy_probe=result.legacy)
        health.record(self.name, "service_probe", ok=result.state == "ready",
            error=RuntimeError() if result.state != "ready" else None)

    async def _start_missing(self) -> None:
        """线程无法立即取消，关停时先禁止迟到的进程创建，再等启动线程退出。"""
        health.service_state(self.name, "starting")
        await run_startup_worker(self._spawn, self.stopping)
        if self.stopping.is_set():
            return
        self.logger.info(f"[{self.kind}] 后台启动已提交，等待服务就绪；日志：{self.log_path}")


    async def _wait_ready(self) -> ServiceProbe | None:
        """等到服务身份确认、启动进程退出或达到本次就绪期限。"""
        deadline = time.monotonic() + self.ready_timeout
        while time.monotonic() < deadline:
            status = read_status(self.status_path)
            if status.get("state") in ("failed", "exited"):
                health.service_state(self.name, "failed", error_type=status.get("error_type") or "ProcessExited",
                    exit_code=status.get("exit_code"), pid=status.get("pid"))
                health.record(self.name, "service_start", ok=False, error=RuntimeError())
                self.logger.warning(f"[{self.kind}] 服务启动后退出，请查看启动日志。")
                return
            if self.runner.poll() not in (None, 0) and not status:
                raise RuntimeError("独立启动进程退出")
            result = await probe_service(self.port, self.kind)
            if result.state in ("ready", "conflict"):
                return result
            health.service_state(self.name, "loading" if self.kind == "gptsovits" else "starting",
                pid=status.get("pid"))
            await asyncio.sleep(2)
        return ServiceProbe("unknown", "ReadinessTimeout")

    async def _monitor(self, previous: str) -> None:
        """已运行后只做观察，即使服务消失也不自动重启。"""
        while True:
            await asyncio.sleep(30)
            result = await probe_service(self.port, self.kind)
            if result.state == "absent":
                result = ServiceProbe("disconnected", "ServiceStopped")
            self._observe(result)
            if previous != result.state:
                self.logger.info(f"[{self.kind}] 服务状态：{result.state}")
            previous = result.state


    async def _run(self):
        try:
            result = await probe_service(self.port, self.kind)
            if result.state == "absent":
                await self._start_missing()
                if self.stopping.is_set():
                    return
                result = await self._wait_ready()
                if result is None:
                    return
            self._observe(result)
            if result.state == "ready":
                self.logger.info(f"[{self.kind}] 服务身份检查通过，API 已就绪。")
            else:
                self.logger.warning(f"[{self.kind}] 服务未就绪（{result.error_type or result.state}），不会重复启动或接管占用端口的程序。")
            await self._monitor(result.state)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            health.service_state(self.name, "failed", error_type=type(exc).__name__)
            health.record(self.name, "service_start", ok=False, error=exc)
            self.logger.warning(f"[{self.kind}] 启动检查失败：{type(exc).__name__}")
