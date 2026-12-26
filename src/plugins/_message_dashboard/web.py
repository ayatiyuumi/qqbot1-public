"""监控台 Web 服务：查询记录、发送文字与查询发送回执。

这是挂到 /message-dashboard 的 FastAPI 子应用，不是另一台独立服务器。
create_dashboard_app 组装查询、插件管理和消息接口，访问控制见 bot_core.private_web。
路由先做访问验证，再调用数据库、发送或附件服务；静态 HTML 只是页面空壳，不含群消息。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Callable, Literal
from uuid import UUID

from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.bot_core.private_web import PageAccess, private_api
from src.bot_core.qq_ids import is_canonical_qq_number

# 插件目录操作放在独立适配层；路由仍在这里统一做访问验证和 HTTP 错误转换。
from .plugin_control import (
    PROTECTED_PLUGINS as _PROTECTED_PLUGINS,
    list_plugins as _list_plugins,
    set_global_plugin as _set_global_plugin,
)


_LOG = logging.getLogger(__name__)
_STATIC = Path(__file__).resolve().parent / "static"


class SendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    bot_id: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    group_id: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("bot_id", "group_id")
    @classmethod
    def valid_target(cls, value: str) -> str:
        if not is_canonical_qq_number(value):
            raise ValueError("目标账号或群号格式不正确。")
        return value

    # Pydantic 会在接口处理函数之前调用校验器；去掉首尾空白后仍为空则拒绝。
    # 请求其它约束由模型字段/接口校验承担；校验不负责实际 QQ 发送。
    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        if not value.strip() or "\x00" in value:
            raise ValueError("消息不能为空或包含空字符。")
        return value


class PluginSwitchRequest(BaseModel):
    """浏览器提交的插件开关请求。"""

    model_config = ConfigDict(extra="forbid")
    plugin_name: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    enabled: bool


_ACCESS = PageAccess(
    post_header="x-dashboard-request", token_setting="MESSAGE_DASHBOARD_TOKEN",
    origin_error="请从监控台自身页面访问接口。", cross_site_error="不允许跨站读取群消息。",
    json_error="发送接口只接受 JSON。", post_error="请通过监控台发送消息。",
    token_error="请输入正确的监控台访问令牌。",
)


async def _read_store(method, **kwargs):
    """同步数据库函数交给线程执行，只在本地记录错误类型。"""
    try:
        # SQLite 工作放到线程，查询较多历史记录时不占住机器人的事件循环。
        return await asyncio.to_thread(method, **kwargs)
    except Exception as exc:
        _LOG.warning("监控台数据库暂不可用：%s", type(exc).__name__)
        raise HTTPException(503, "消息数据库暂不可用，请检查机器人终端的监控台日志。") from None


def _add_queries(
    api: APIRouter, store, *, retention_days: int, max_messages: int,
    bots_provider: Callable, recording_status: Callable, message_sender, message_content,
) -> None:
    @api.get("/overview")
    async def overview():
        """组合保留期内统计和在线Bot状态，返回页面概览；统计不是机器人的全部历史。"""
        data = await _read_store(store.overview)
        connected = {str(bot["bot_id"]): bool(bot.get("online", True)) for bot in bots_provider()}
        for group in data["groups"]:
            connected.setdefault(str(group["bot_id"]), False)
        data.update(
            bots=[{"bot_id": key, "online": value} for key, value in sorted(connected.items())],
            retention_days=retention_days,
            max_messages=max_messages,
            sending_enabled=message_sender is not None,
            content_enabled=message_content is not None,
            **recording_status(),
        )
        return data

    # 分页与筛选参数由 FastAPI/Pydantic 验证后传给数据库，返回已保存摘要，不向 QQ 拉历史。
    @api.get("/messages")
    async def messages(
        bot_id: str = Query(default="", max_length=64),
        group_id: str = Query(default="", max_length=64),
        kind: Literal["all", "command", "message"] = "all",
        q: str = Query(default="", max_length=200),
        before_id: int | None = Query(default=None, ge=1),
        limit: int = Query(default=100, ge=1, le=200),
    ):
        return await _read_store(
            store.messages, bot_id=bot_id, group_id=group_id, kind=kind,
            q=q, before_id=before_id, limit=limit,
        )


def _add_plugin_routes(api: APIRouter, health_provider) -> None:
    @api.get("/plugins")
    async def plugins(group_id: str = Query(default="", max_length=20)):
        """返回全局加载状态，以及选中群的即时开关状态。"""
        if group_id and not is_canonical_qq_number(group_id):
            raise HTTPException(422, "群号格式不正确。")
        items = await asyncio.to_thread(_list_plugins)
        if group_id:
            try:
                from src.plugins.group_settings import config as group_config
                # OPT_IN（如 antirecall）看 enabled_opt_in_plugins；
                # 普通插件看 disabled_plugins。统一走 is_plugin_disabled。
                opt_in = getattr(group_config, "OPT_IN_PLUGINS", set()) or set()
                for item in items:
                    item["opt_in"] = item["name"] in opt_in
                    item["group_enabled"] = not group_config.is_plugin_disabled(
                        group_id, item["name"]
                    )
            except Exception as exc:
                _LOG.warning("读取群插件设置失败：%s", type(exc).__name__)
                raise HTTPException(503, "群级即时开关暂不可用，请确认 group_settings 已正常加载。") from None
        return {"items": items, "group_id": group_id, "global_note": "全局开关将在重启 Bot 后生效。"}

    @api.get("/health")
    async def plugin_health():
        """实际加载状态和操作观测分开显示；不暴露配置/消息内容。"""
        if health_provider is not None:
            return health_provider()
        from src.bot_core import health
        from src.bot_core.workload import gate
        from src.community_plugins import local_plugin_name
        from nonebot import get_loaded_plugins
        loaded = {local_plugin_name(p.name) for p in get_loaded_plugins()}
        observed = health.snapshot()
        items = await asyncio.to_thread(_list_plugins)
        for item in items:
            item["loaded"] = item["name"] in loaded
            item.update(observed["plugins"].get(item["name"], {"stages": {}, "gauges": {}}))
        return {"items": items, "started_at": observed["started_at"],
                "observed_at": observed["observed_at"], "workload": gate.snapshot()}

    @api.post("/plugins/global")
    async def set_global_plugin(payload: PluginSwitchRequest):
        """设置下一次启动的全局加载状态，不尝试危险的运行时卸载。"""
        try:
            return await asyncio.to_thread(_set_global_plugin, payload.plugin_name, payload.enabled)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None
        except OSError as exc:
            _LOG.warning("修改插件目录失败：%s", type(exc).__name__)
            raise HTTPException(503, "无法修改插件目录，请检查终端日志或文件占用。") from None

    @api.post("/plugins/groups/{group_id}")
    async def set_group_plugin(group_id: str, payload: PluginSwitchRequest):
        """按群即时开关。group_settings 的运行前拦截会在下一条消息立刻读取它。"""
        if not is_canonical_qq_number(group_id):
            raise HTTPException(422, "群号格式不正确。")
        try:
            installed = {item["name"] for item in await asyncio.to_thread(_list_plugins)}
            if payload.plugin_name not in installed:
                raise HTTPException(404, f"没有找到插件「{payload.plugin_name}」。")
            if payload.plugin_name in _PROTECTED_PLUGINS:
                raise HTTPException(409, f"「{payload.plugin_name}」是管理/监控插件，不能从控制台关闭。")
            from src.plugins.group_settings import config as group_config
            result = await asyncio.to_thread(
                group_config.enable_plugin if payload.enabled else group_config.disable_plugin,
                group_id, payload.plugin_name,
            )
            return {"message": result}
        except HTTPException:
            raise
        except Exception as exc:
            _LOG.warning("修改群插件设置失败：%s", type(exc).__name__)
            raise HTTPException(503, "群级即时开关暂不可用，请确认 group_settings 已正常加载。") from None


def _add_messages(api: APIRouter, store, message_sender, message_content) -> None:
    # 只接受已验证的同源 JSON 请求；GroupSender 管理持久化编号和真实发送。
    # 接口异常与未知回执分别处理，网页重试查询应保留原编号。
    @api.post("/send")
    async def send_message(payload: SendRequest):
        if message_sender is None:
            raise HTTPException(503, "当前服务未启用消息发送。")
        try:
            return await message_sender.send(
                str(payload.request_id), payload.bot_id, payload.group_id, payload.text,
            )
        except ValueError:
            raise HTTPException(409, "发送编号与之前的内容不一致，请重新编辑消息。") from None
        except Exception as exc:
            _LOG.warning("监控台发送回执不可用：%s", type(exc).__name__)
            raise HTTPException(503, "无法确认发送结果，请查询回执或查看目标群，不要直接重发。") from None

    # 仅查已有编号，找不到返回 HTTP 404；不会为了查询结果再发送一条消息。
    @api.get("/send/{request_id}")
    async def send_receipt(request_id: UUID):
        receipt = await _read_store(store.get_send, request_id=str(request_id))
        if receipt is None:
            raise HTTPException(404, "未找到回执或回执已过期，请先查看目标群再决定是否重发。")
        return receipt

    # record_id 必须属于本地已经记录的群消息，服务端据此确定 Bot 与原消息 ID。
    # 网页不能随意传 QQ 消息 ID 读取机器人未记录的任意聊天内容。
    @api.get("/messages/{record_id}/content")
    async def message_content_detail(record_id: int):
        if message_content is None:
            raise HTTPException(503, "当前服务未启用附件预览。")
        return await message_content.content(record_id)

    # 按短期随机编号读取受限图片代理，返回图片字节与经过检查的 MIME 类型。
    @api.get("/images/{key}")
    async def message_image(key: str):
        if message_content is None:
            raise HTTPException(503, "当前服务未启用附件预览。")
        content, mime = await message_content.image(key)
        return Response(content=content, media_type=mime)


def create_dashboard_app(
    store,
    *,
    token: str = "",
    retention_days: int = 7,
    max_messages: int = 20000,
    bots_provider: Callable = lambda: [],
    recording_status: Callable = lambda: {},
    message_sender=None,
    message_content=None,
    health_provider=None,
) -> FastAPI:
    """创建独立子应用，正式运行时挂载到 /message-dashboard。"""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    api = private_api(app, _ACCESS, token=token)
    _add_queries(
        api, store, retention_days=retention_days, max_messages=max_messages,
        bots_provider=bots_provider, recording_status=recording_status,
        message_sender=message_sender, message_content=message_content,
    )
    _add_plugin_routes(api, health_provider)
    _add_messages(api, store, message_sender, message_content)
    app.include_router(api)

    # 直接发送本插件的静态 HTML 入口，页面脚本调用同一挂载路径下的已鉴权 API。
    @app.get("/", include_in_schema=False)
    async def index():
        # HTML 是空壳；聊天内容只能从经过鉴权的 API 获得。
        return FileResponse(_STATIC / "index.html", media_type="text/html")

    app.mount("/static", StaticFiles(directory=str(_STATIC), check_dir=False), name="static")
    return app
