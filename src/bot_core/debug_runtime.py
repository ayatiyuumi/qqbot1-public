"""NoneBot 全局调试接入：响应器、日志、QQ API 与事件收尾。"""

from contextlib import suppress
import logging
import re
import traceback

from . import debug_trace as trace

_installed = False
_events: dict[int, list[trace.Trace]] = {}
_scheduler_installed = False
_job_starts = {}


def install_scheduler():
    """只接入已经加载的 APScheduler，不为调试主动启用额外插件。"""
    global _scheduler_installed
    import sys
    module = sys.modules.get("nonebot_plugin_apscheduler")
    scheduler = getattr(module, "scheduler", None)
    if scheduler is None or _scheduler_installed:
        return
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_MISSED, EVENT_JOB_SUBMITTED

    def finished(event):
        if event.code == EVENT_JOB_SUBMITTED:
            for stamp in event.scheduled_run_times:
                _job_starts[(event.job_id, str(stamp))] = (trace.time.time(), trace.time.monotonic())
            while len(_job_starts) > 2048:
                _job_starts.pop(next(iter(_job_starts)))
            return
        job = scheduler.get_job(event.job_id)
        name = getattr(getattr(job, "func", None), "__module__", "")
        match = re.search(r"(?:src\.)?plugins\.([\w]+)|^(nonebot_plugin_[\w]+)", name)
        plugin = (match[1] or match[2]) if match else event.job_id
        record = trace.Trace(plugin, kind="background")
        started = _job_starts.pop((event.job_id, str(event.scheduled_run_time)), None)
        if started:
            record.started, record.started_mono = started
        else:
            record.duration_known = False
        record.add("scheduler.job", {"job_id": event.job_id, "scheduled": str(event.scheduled_run_time),
                                     "timing": "提交到结束（含排队）" if started else "未采集开始时间"})
        error = getattr(event, "exception", None)
        if error is not None:
            trace.failure("scheduler", error, trace=record)
            record.add("scheduler.traceback", getattr(event, "traceback", ""), level="ERROR")
            record.state = "failed"
        else:
            record.state = "skipped" if event.code == EVENT_JOB_MISSED else "success"
            record.add("scheduler.result", {"status": record.state})
        record.closed = True
        trace.save(record)

    scheduler.add_listener(finished, EVENT_JOB_ERROR | EVENT_JOB_EXECUTED | EVENT_JOB_MISSED | EVENT_JOB_SUBMITTED)
    _scheduler_installed = True


def begin(bot, event, matcher):
    if hasattr(matcher, "_debug_trace"):
        return matcher._debug_trace
    names = [getattr(handler.call, "__name__", "") for handler in matcher.handlers]
    if "handle_debug" in names:
        matcher._debug_trace = None
        return None
    from src.community_plugins import local_plugin_name
    from .message_privacy import is_login_message
    record = trace.Trace(local_plugin_name(matcher.plugin_name or "builtin"),
                         str(getattr(event, "user_id", "")), str(bot.self_id),
                         str(getattr(event, "group_id", "")), str(getattr(event, "message_id", "")))
    record.observer = getattr(matcher, "priority", 100) <= 1 and not getattr(matcher, "block", False)
    event_name = event.get_event_name()
    record.metadata_only = getattr(event, "notice_type", None) == "group_recall" or is_login_message(event)
    event_input = None
    if not record.metadata_only and event.get_type() == "message":
        event_input = _message_data(event.get_message())
    record.add("execution.start", {"handlers": names, "event": event_name, "input": event_input})
    matcher._debug_trace = record
    _events.setdefault(id(event), []).append(record)
    return record


def _log(level, name, message, exc=None):
    if trace._muted.get():
        return
    current = trace.current()
    if current is None:
        match = re.search(r"(?:src\.)?plugins\.([\w]+)|^(nonebot_plugin_[\w]+)", name or "")
        if not match:
            return
        plugin = match[1] or match[2]
        current = trace._background.get(plugin)
        if current is None or current.closed or trace.time.time() - current.started > 60:
            current = trace._background[plugin] = trace.Trace(plugin, kind="background")
    detail = {"logger": name, "message": message}
    if exc is None and level in {"WARNING", "ERROR", "CRITICAL"}:
        import sys
        caught = sys.exc_info()
        exc = caught if caught[1] is not None else None
    if exc:
        detail["traceback"] = "".join(traceback.format_exception(*exc))
    current.add("log", detail, level=level)
    if level in {"ERROR", "CRITICAL"}:
        current.stages["logged_error"] = False


def _loguru_sink(message):
    record = message.record
    error = record["exception"]
    _log(record["level"].name, record["name"], record["message"], tuple(error) if error else None)


class _LoggingCapture(logging.Handler):
    def emit(self, record):
        try:
            _log(record.levelname, record.name, record.getMessage(), record.exc_info)
        except Exception:
            pass


def _message_data(message):
    if isinstance(message, str):
        return message
    try:
        return [{"type": getattr(part, "type", ""), "data": getattr(part, "data", {})} for part in message]
    except TypeError:
        return str(message)


_SEND_APIS = {"send_msg", "send_group_msg", "send_private_msg"}
_FAILURE_REPLY = re.compile(
    r"^(?:【[^】]+】\s*)?(?:.{0,15})?(?:查询|获取|解析|下载|生成|发送|请求|操作|识别|翻译|连接|加载|处理|上传|转换)失败[，,。！!：:\s]"
)


def _public_message(message, current: trace.Trace):
    from nonebot.adapters.onebot.v11 import Message, MessageSegment

    cleaned = Message()
    for segment in Message(message):
        if segment.type != "text":
            cleaned += segment
            continue
        text = str(segment.data.get("text") or "")
        if current.stages.get("model") is not True:
            if _FAILURE_REPLY.match(text):
                current.stages["result"] = False
                current.add("business.failure_reply", text, level="ERROR")
            text = trace.public_text(text)
        cleaned += MessageSegment.text(text)
    return cleaned


async def api_calling(bot, api, data):
    current = trace.current()
    if current is None:
        return
    safe_data = dict(data)
    if "message" in data and not current.metadata_only:
        safe_data["message"] = _message_data(data["message"])
    current.add("qq.request", {"api": api, "parameters": safe_data})
    if api in _SEND_APIS and "message" in data:
        data["message"] = _public_message(data["message"], current)


async def api_called(bot, exception, api, data, result):
    current = trace.current()
    if current is None:
        return
    if exception is not None:
        trace.failure("qq." + api, exception, trace=current)
    else:
        current.stages["qq." + api] = True
        current.add("qq.response", {"api": api, "result": result})
        if api.startswith(("send_", "upload_")):
            current.sends += 1


def _has_activity(record: trace.Trace) -> bool:
    """被跳过的响应器、旁听以及真正执行过的业务需要分开判断。"""
    if record.exception is not None or record.sends or record.stages:
        return True
    return any(row["level"] in {"WARNING", "ERROR", "CRITICAL"} for row in record.entries)


def _outcome(record: trace.Trace) -> str:
    if record.exception is not None:
        return "failed"
    if not record.executed:
        return "skipped"
    if record.stages.get("result") is False:
        return "failed"
    if any(value is False for value in record.stages.values()):
        return "partial" if record.sends else "failed"
    return "success" if record.sends or record.stages else "completed"


async def _finish_record(bot, event, record: trace.Trace) -> None:
    active = _has_activity(record)
    if not active and (record.observer or record.executed):
        record.closed = True
        return

    if record.exception is not None:
        trace.failure("execution.exception", record.exception, trace=record)
        if not record.sends and not record.observer:
            # 提示发送失败不能掩盖插件自己的异常，也不把提示算进业务发送次数。
            with trace.suppress(), suppress(Exception):
                await bot.send(event, f"这次操作没有完成，请稍后再试。\n记录编号：{record.id}")

    record.state = _outcome(record)
    record.add("execution.end", {"status": record.state, "business_stages": record.stages})
    record.closed = True
    trace.save(record)
    if active and trace.is_enabled(record.user_id):
        with suppress(Exception):
            await trace.deliver(bot, event, trace.snapshot(record))


async def finish_event(bot, event):
    for record in _events.pop(id(event), []):
        if not record.closed:
            await _finish_record(bot, event, record)


def install():
    global _installed
    if _installed:
        return
    _installed = True
    from . import message_privacy
    from . import debug_commands  # 注册全局入口，即使 ai_chat 没有加载也可查询。
    from nonebot.adapters import Event
    from nonebot.adapters.onebot.v11 import Bot
    from nonebot.log import logger
    from nonebot.matcher import Matcher
    from nonebot.message import event_postprocessor, run_preprocessor, run_postprocessor
    message_privacy.install()
    logger.add(_loguru_sink, level="DEBUG", catch=True, backtrace=False, diagnose=False)
    logging.getLogger().addHandler(_LoggingCapture())
    Bot.on_calling_api(api_calling)
    Bot.on_called_api(api_called)

    @run_preprocessor
    async def debug_before(bot: Bot, event: Event, matcher: Matcher):
        begin(bot, event, matcher)

    @run_postprocessor
    async def debug_after(matcher: Matcher, exception: Exception | None):
        current = getattr(matcher, "_debug_trace", None)
        if current is not None:
            current.executed = True
            current.exception = exception

    @event_postprocessor
    async def debug_end(bot: Bot, event: Event):
        await finish_event(bot, event)

    from nonebot import get_driver
    get_driver().on_startup(install_scheduler)
