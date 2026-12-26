"""各插件共用的调用记录：按请求隔离、脱敏保存，普通回复与调试报告分开。"""

from __future__ import annotations

from collections import deque
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from functools import wraps
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import traceback
from uuid import uuid4


ROOT = Path(os.environ.get("QQBOT_DEBUG_DIR") or (Path(__file__).resolve().parents[2] / ".runtime" / "debug"))
MAX_RECORDS = 1000
MAX_BYTES = 512 * 1024
RETENTION = 7 * 24 * 3600
_enabled: set[str] = set()
_active: ContextVar[Trace | None] = ContextVar("debug_trace", default=None)
_muted = ContextVar("debug_trace_muted", default=False)
_lock = threading.RLock()
_background: dict[str, Trace] = {}
_known_secrets: deque[str] = deque(maxlen=128)
_SECRET = re.compile(r"(?i)^(?:.*[_-])?(?:key|api[_-]?key|token|secret|password|passwd|cookie|authorization|credential|access[_-]?token|refresh[_-]?token)$")
_PAIR = re.compile(r'''(?ix)(["']?(?:key|token|api[_-]?key|x-api-key|access[_-]?token|refresh[_-]?token|password|secret|cookie|authorization)["']?\s*[:=]\s*)(?:["'][^"'\r\n]*["']|[^\s,;&}\r\n]+)''')
_TECH = re.compile(r"Traceback|\b\w*(?:Error|Exception)\b|status(?:_code)?\s*[=:]|retcode\s*[=:]|HTTP/[\d.]|api_key|base_url|models\.json|File \".*\.py\"", re.I)
_FAIL = re.compile(r"失败|出错|异常|错误|未完成|无法|Traceback|\berror\b", re.I)


def register_secret(value):
    if isinstance(value, str) and len(value) >= 8 and value not in _known_secrets:
        _known_secrets.append(value)


def redact(value, *, _depth=0):
    """只保存可读的文本/结构；不保存凭据、原始媒体和模型内部推理。"""
    if _depth > 12:
        return "[层级已截断]"
    if isinstance(value, bytes):
        return f"[二进制 {len(value)} bytes]"
    if isinstance(value, dict):
        kind = value.get("type")
        if isinstance(kind, str) and kind in {"image", "image_url", "input_image", "base64", "thinking", "reasoning"}:
            return {"type": kind, "content": "[媒体或内部推理已省略]"}
        for key, item in value.items():
            if _SECRET.search(str(key)):
                register_secret(item)
        return {str(key): "[已隐藏]" if _SECRET.search(str(key)) or str(key) in {"reasoning_content", "signature"}
                else redact(item, _depth=_depth + 1) for key, item in list(value.items())[:100]}
    if isinstance(value, (list, tuple, deque)):
        result = [redact(item, _depth=_depth + 1) for item in list(value)[:100]]
        if len(value) > 100:
            result.append("[其余项目已截断]")
        return result
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    for secret in tuple(_known_secrets):
        text = text.replace(secret, "[已隐藏]")
    text = re.sub(r"(?i)(?:data:[^;,\s]+;base64,|base64://)[A-Za-z0-9+/=\r\n]+", "[媒体编码已省略]", text)
    text = re.sub(r"(?i)\bBearer\s+[^\s,;\"']+", "Bearer [已隐藏]", text)
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[已隐藏]", text)
    text = _PAIR.sub(lambda match: match[1] + "[已隐藏]", text)
    text = re.sub(r"(https?://)[^/\s:@]+:[^/\s@]+@", r"\1[已隐藏]@", text)
    text = re.sub(r"(/tools/)[A-Za-z0-9_-]{16,}", r"\1[已隐藏]", text)
    text = re.sub(r'''(?i)(["'](?:data|base64|b64_json)["']\s*:\s*["'])[A-Za-z0-9+/=]{128,}(["'])''',
                  r"\1[媒体编码已省略]\2", text)
    return text if len(text) <= 16000 else text[:16000] + "\n[此项超过 16000 字，已截断]"


@dataclass
class Trace:
    plugin: str
    user_id: str = ""
    bot_id: str = ""
    group_id: str = ""
    message_id: str = ""
    kind: str = "request"
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    started: float = field(default_factory=time.time)
    started_mono: float = field(default_factory=time.monotonic)
    entries: deque = field(default_factory=deque)
    size: int = 0
    omitted: int = 0
    sends: int = 0
    stages: dict = field(default_factory=dict)
    closed: bool = False
    executed: bool = False
    observer: bool = False
    exception: BaseException | None = None
    last_saved: float = 0
    state: str = "running"
    ended_mono: float | None = None
    duration_known: bool = True
    guard: threading.RLock = field(default_factory=threading.RLock, repr=False)
    metadata_only: bool = False

    def _detail(self, stage: str, detail):
        """撤回和登录配置只留阶段、接口名和状态，原消息可能出现在请求、回包、日志或异常中。"""
        if not self.metadata_only:
            return redact(detail)
        if isinstance(detail, dict):
            if stage in {"qq.request", "qq.response"}:
                return {"api": detail.get("api")}
            if stage == "execution.start":
                return {"event": detail.get("event")}
            if stage == "execution.end":
                return {"status": self.state}
        return "[敏感事件详情已省略]"

    def add(self, stage: str, detail=None, *, level="INFO"):
        if self.closed:
            return
        row = {"time": datetime.now().isoformat(timespec="milliseconds"), "stage": stage,
               "level": level, "detail": self._detail(stage, detail)}
        length = len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
        with self.guard:
            if self.closed:
                return
            self.entries.append(row)
            self.size += length
            while len(self.entries) > 600 or self.size > MAX_BYTES:
                self.size -= len(json.dumps(self.entries.popleft(), ensure_ascii=False).encode("utf-8"))
                self.omitted += 1
        if self.kind == "background" and time.monotonic() - self.last_saved >= 5:
            save(self)


def current() -> Trace | None:
    if _muted.get():
        return None
    trace = _active.get()
    if trace is None:
        try:
            from nonebot.matcher import current_matcher
            trace = getattr(current_matcher.get(), "_debug_trace", None)
        except (LookupError, ImportError):
            return None
    return trace if trace is not None and not trace.closed else None


def note(stage: str, detail=None, *, level="INFO", trace: Trace | None = None):
    trace = trace or current()
    if trace is not None:
        trace.add(stage, detail, level=level)


def failure(stage: str, error: BaseException | str, *, trace: Trace | None = None):
    trace = trace or current()
    if trace is None:
        return
    trace.stages[stage] = False
    detail = {"error": str(error), "type": type(error).__name__}
    if isinstance(error, BaseException):
        detail["traceback"] = "".join(traceback.format_exception(type(error), error, error.__traceback__))
        if getattr(error, "detail", ""):
            detail["detail"] = error.detail
    trace.add(stage, detail, level="ERROR")


def business(plugin: str, stage: str, *, ok=True, error=None, **details):
    """既接住被插件自行处理的错误，也记录没有用户事件的后台阶段。"""
    trace = current()
    if trace is None:
        trace = _background.get(plugin)
        if trace is None or trace.closed or time.time() - trace.started > 60:
            trace = _background[plugin] = Trace(plugin, kind="background")
    trace.stages[stage] = bool(ok)
    if error is not None:
        details.update(error=str(error), error_type=type(error).__name__)
        if not ok and isinstance(error, BaseException):
            details["traceback"] = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    trace.add(stage, {"ok": ok, **details}, level="INFO" if ok else "ERROR")
    if trace.kind == "background":
        trace.state = "running" if ok else "failed"
        if not ok:
            save(trace)


def is_enabled(user_id) -> bool:
    return str(user_id) in _enabled


def parse_arg(raw: str) -> str | None:
    key = (raw or "").strip().casefold()
    if not key:
        return "status"
    if key in {"开", "开启", "打开", "on", "enable", "enabled"}:
        return "on"
    if key in {"关", "关闭", "off", "disable", "disabled"}:
        return "off"
    if key in {"最近", "日志", "recent", "last"}:
        return "recent"
    if key.split(maxsplit=1)[0] in {"后台", "background"}:
        return "background"
    return "record" if re.fullmatch(r"[0-9a-f]{12}", key) else None


def set_enabled(user_id, enabled: bool) -> bool:
    if enabled:
        _enabled.add(str(user_id))
    else:
        _enabled.discard(str(user_id))
    return enabled


@contextmanager
def suppress():
    token = _muted.set(True)
    try:
        yield
    finally:
        _muted.reset(token)


@contextmanager
def bind(trace: Trace):
    token = _active.set(trace)
    try:
        yield trace
    finally:
        _active.reset(token)


def public_failure(text: str) -> str:
    """错误详情进日志，发到会话的只保留一句结果。"""
    trace = current()
    if trace is not None:
        import sys
        caught = sys.exc_info()[1]
        if caught is not None:
            failure("business.exception", caught, trace=trace)
        trace.stages["result"] = False
        trace.add("business.failure", text, level="ERROR")
    body = str(text).split("【调试】", 1)[0].rstrip()
    if not _TECH.search(body) and not re.search(r"(?:失败|出错|异常|错误)[：:]", body):
        return str(redact(body or "这次操作没有完成，请稍后再试。"))
    first = body.splitlines()[0] if body else "这次操作没有完成，请稍后再试。"
    # 两种冒号后都可能跟着原始异常。保留结果，不能把异常正文发进群。
    prefix = re.split(r"[：:]", first, maxsplit=1)[0]
    if _FAIL.search(prefix):
        first = prefix
    if _TECH.search(first):
        prefix = re.split(r"[：:]", first, maxsplit=1)[0]
        first = prefix if len(prefix) >= 4 and not _TECH.search(prefix) else "这次操作没有完成，请稍后再试。"
    return str(redact(first))


def public_text(text: str) -> str:
    # 对第三方直接发送的技术错误兜底；普通正文、模型回答和用法不按关键词删改。
    first = text.splitlines()[0] if text else ""
    if re.match(r"^(?:Traceback|\w*(?:Error|Exception)\b|ActionFailed\b|(?:Client|Server) error\b)", first) or ("【调试】" in text) or (
        re.search(r"(?:失败|出错|异常|错误)[：:]", first) and _TECH.search(text) and len(text) < 4000
    ):
        return public_failure(text)
    return text


def _connect():
    ROOT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ROOT / "traces.sqlite3", timeout=3)
    conn.execute("CREATE TABLE IF NOT EXISTS traces (id TEXT PRIMARY KEY, started REAL, bot TEXT, user TEXT, room TEXT, kind TEXT, plugin TEXT, body TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS trace_owner ON traces(bot,user,started)")
    return conn


def snapshot(trace: Trace) -> dict:
    with trace.guard:
        return {"id": trace.id, "plugin": trace.plugin, "kind": trace.kind, "user": trace.user_id,
                "bot": trace.bot_id, "group": trace.group_id, "message": trace.message_id,
                "started": trace.started, "elapsed_ms": round(((trace.ended_mono or time.monotonic()) - trace.started_mono) * 1000)
                if trace.duration_known else None,
                "status": trace.state, "sent": trace.sends, "stages": trace.stages.copy(),
                "omitted_entries": trace.omitted, "entries": list(trace.entries)}


def save(trace: Trace):
    try:
        if trace.closed and trace.ended_mono is None:
            trace.ended_mono = time.monotonic()
        body = json.dumps(snapshot(trace), ensure_ascii=False)
        with _lock, closing(_connect()) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO traces VALUES (?,?,?,?,?,?,?,?)",
                         (trace.id, trace.started, trace.bot_id, trace.user_id, trace.group_id, trace.kind, trace.plugin, body))
            conn.execute("DELETE FROM traces WHERE started<? OR id NOT IN (SELECT id FROM traces ORDER BY started DESC LIMIT ?)",
                         (time.time() - RETENTION, MAX_RECORDS))
            # 上限约 64 MiB，单份最多 512 KiB；SQLite 会复用已释放的页。
            total = conn.execute("SELECT coalesce(sum(length(CAST(body AS BLOB))),0) FROM traces").fetchone()[0]
            while total > 64 * 1024 * 1024:
                oldest = conn.execute("SELECT id,length(CAST(body AS BLOB)) FROM traces ORDER BY started LIMIT 1").fetchone()
                conn.execute("DELETE FROM traces WHERE id=?", (oldest[0],))
                total -= oldest[1]
        trace.last_saved = time.monotonic()
    except (OSError, sqlite3.Error):
        # 调试存储出错不能影响原插件；不在日志 sink 内再次调用 logger。
        return


def lookup(*, bot_id, user_id, group_id="", trace_id="", background_plugin=None):
    if background_plugin is not None and not group_id:
        for live in list(_background.values()):
            if (not background_plugin or live.plugin == background_plugin) and (not trace_id or live.id == trace_id):
                save(live)
    if not (ROOT / "traces.sqlite3").is_file():
        return None
    with _lock, closing(_connect()) as conn:
        query = "SELECT body FROM traces WHERE started>=?"
        params: list = [time.time() - RETENTION]
        if trace_id:
            if not re.fullmatch(r"[0-9a-f]{12}", trace_id):
                return None
            query += " AND id=?"
            params.append(trace_id)
        if background_plugin is not None:
            if group_id:
                return None
            query += " AND kind='background'"
            if background_plugin:
                query += " AND plugin=?"
                params.append(background_plugin)
        else:
            query += " AND bot=? AND user=?"
            params.extend((str(bot_id), str(user_id)))
            if group_id:
                query += " AND room=?"
                params.append(str(group_id))
        row = conn.execute(query + " ORDER BY started DESC LIMIT 1", params).fetchone()
        return json.loads(row[0]) if row else None


def render(record: dict) -> str:
    states = {"success": "成功", "failed": "失败", "partial": "部分失败", "skipped": "已跳过",
              "cancelled": "已取消", "running": "运行中", "completed": "执行结束，业务结果未标记"}
    duration = f"{record['elapsed_ms']} ms" if record['elapsed_ms'] is not None else "未采集"
    head = (f"调试记录 {record['id']}\n插件：{record['plugin']}\n结果：{states.get(record['status'], record['status'])}"
            f"\n来源：{'群 ' + record['group'] if record['group'] else '后台任务' if record['kind'] == 'background' else '私聊'}"
            f"\n消息编号：{record.get('message') or '无'}"
            f"\n时间：{datetime.fromtimestamp(record['started']).isoformat(timespec='seconds')}"
            f"\n耗时：{duration}\n发送结果：{record['sent']} 次")
    if record.get("omitted_entries"):
        head += f"\n较早日志超过保留上限，已省略 {record['omitted_entries']} 条。"
    lines = [head]
    for row in record["entries"]:
        detail = row["detail"] if isinstance(row["detail"], str) else json.dumps(row["detail"], ensure_ascii=False, indent=2)
        lines.append(f"\n[{row['time']}] {row['level']} {row['stage']}\n{detail}")
    return "\n".join(lines)


async def deliver(bot, event, record: dict):
    """报告发回原会话，长记录上传文本文件；发送本身不递归生成记录。"""
    text = render(record)
    from nonebot.adapters.onebot.v11 import Message, MessageSegment
    def literal(value):
        return Message(MessageSegment.text(value))
    target = {"group_id": int(event.group_id)} if getattr(event, "group_id", None) is not None else {"user_id": int(event.user_id)}
    with suppress():
        if len(text) <= 2800:
            await bot.call_api("send_group_msg" if "group_id" in target else "send_private_msg", **target, message=literal(text))
            return
        folder = ROOT / "exports"
        folder.mkdir(parents=True, exist_ok=True)
        exports = sorted((path for path in folder.glob("*.txt") if re.fullmatch(r"[0-9a-f]{12}\.txt", path.name)),
                         key=lambda item: item.stat().st_mtime, reverse=True)
        for index, old in enumerate(exports):
            if index >= 29 or time.time() - old.stat().st_mtime > 3600:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass  # 上传中的文件等待下一轮清理。
        path = folder / f"{record['id']}.txt"
        path.write_text(text, encoding="utf-8")
        try:
            await bot.call_api("upload_group_file" if "group_id" in target else "upload_private_file",
                               **target, file=path.resolve().as_posix(), name=f"debug-{record['id']}.txt")
            summary = text.split("\n\n", 1)[0] + "\n完整记录已作为文本文件发送。"
        except Exception:
            summary = text[:1600] + f"\n[文件发送失败；完整记录已保存在本机，可用 /debug {record['id']} 重试。]"
        await bot.call_api("send_group_msg" if "group_id" in target else "send_private_msg", **target, message=literal(summary))


def instrument_model(func):
    """记录最终模型输出和请求参数；不记录凭据或内部推理字段。"""
    @wraps(func)
    async def wrapped(model, messages, **kwargs):
        register_secret(model.get("api_key"))
        note("model.request", {"model": model.get("model"), "command": model.get("command"),
                               "messages": messages, "options": kwargs})
        try:
            result = await func(model, messages, **kwargs)
        except Exception as exc:
            failure("model", exc)
            raise
        failed = bool(getattr(result, "failed", False))
        note("model.response", {"failed": failed, "content": getattr(result, "content", str(result))},
             level="ERROR" if failed else "INFO")
        trace = current()
        if trace is not None:
            trace.stages["model"] = not failed
            if not failed:
                # 备用模型恢复后，准备主模型错误文案不代表本轮最终失败。
                trace.stages.pop("result", None)
        return result
    return wrapped


@contextmanager
def background_task(name: str):
    trace = Trace(name, kind="background")
    _background[name] = trace
    with bind(trace):
        trace.add("task.start", {"task": name})
        try:
            yield trace
        except BaseException as exc:
            trace.state = "cancelled" if type(exc).__name__ == "CancelledError" else "failed"
            if trace.state == "failed":
                failure("task", exc)
            raise
        else:
            trace.state = "failed" if any(value is False for value in trace.stages.values()) else "success"
        finally:
            trace.add("task.end", {"status": trace.state})
            trace.closed = True
            save(trace)
