"""所有响应器的权限检查与执行观测。由 whitelist 安装一次，不限制业务并发或频率。

阅读顺序：category_for 选择资源类别 → reservation 检查权限并取得占位 → after 记录执行结果。
响应器是 NoneBot 用来接收某类消息的处理对象；前置/后置钩子分别在业务函数前后执行。
这里负责权限和任务计数，插件自身仍负责网络请求、绘图和发送结果。
"""
import time
from nonebot.params import Depends
from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Bot, MessageEvent
from nonebot.exception import IgnoredException
from nonebot.matcher import Matcher
from nonebot.message import run_preprocessor, run_postprocessor
from src.bot_core import health, debug_runtime
from src.bot_core.workload import gate, Workflow
from src.community_plugins import local_plugin_name
from src.command_access import (
    _WHITELIST_CONFIG, command_allowed, is_admin_command, is_public_help, is_system_command, load_config,
    is_opt_in_switch, starts_command,
)

_installed = False


_MEME_COMMANDS = {"表情包制作", "表情详情", "表情搜索", "图片操作", "禁用表情", "启用表情",
                  "meme.list", "meme.info", "meme.preview", "meme.search"}
_PLUGIN_CATEGORIES = {
    "emojimix": "memes", "comment_analysis": "parser",
    "github_parser": "screenshot", "gitee_parser": "screenshot",
    "video_gif": "video",
}
# 从上到下取第一个匹配项。没有匹配时，链接解析器仍作为普通解析任务记录。
_HANDLER_CATEGORIES = {
    "ai_chat": (("ai", {"_handler", "handle_chat", "handle_voice"}),),
    "image_store": (("memes", {"handle_meme"}), ("search", {"handle_search_img"})),
    "pixiv_parser": (("search", {"handle_pixivai", "handle_pixivtag", "handle_natural_pixiv"}),),
    "x_parser": (("search", {"handle_shot"}),),
    "steam_monitor": (("steam", {"handle_info", "handle_test_card", "handle_group_status"}),),
}


# 输入 plugin 是映射后的本地逻辑插件名，names 是响应器处理函数的名字，text 是纯文字。
# 返回工作类别供健康面板统计；None 表示不统计耗时任务，权限和群开关仍继续检查。
# 同插件的帮助/管理和实际耗时操作可能走不同类别，因此不要仅凭插件名统一占 AI 名额。
def category_for(plugin, names, text):
    """手动查询按实际处理函数分类，固定类别和普通解析器最后统一处理。"""
    if plugin in {"pic_search", "anime_trace"}:
        return None if text.strip().endswith("-h") else "search"
    if plugin == "memes":
        parts = text.split(maxsplit=1)
        return None if parts and parts[0].lstrip("/") in _MEME_COMMANDS else "memes"
    for category, handlers in _HANDLER_CATEGORIES.get(plugin, ()):
        if handlers.intersection(names):
            return category
    if plugin in _PLUGIN_CATEGORIES:
        return _PLUGIN_CATEGORIES[plugin]
    return "parser" if plugin.endswith("_parser") else None


def _check_access(plugin: str, text: str, event: MessageEvent, matcher: Matcher) -> None:
    """管理路由自查角色，但和普通业务一起遵守本群开关。"""
    # 棋局提示中允许无斜杠的开局、落子和重载，仍需通过与斜杠命令相同的白名单。
    explicit_query = plugin in {"emojimix", "boardgame"} or (plugin == "steam_monitor" and text == "群友在玩什么")
    if not is_admin_command(matcher):
        if explicit_query or starts_command(text, get_driver().config.command_start):
            if not command_allowed(load_config(_WHITELIST_CONFIG), plugin, event.user_id):
                raise IgnoredException("permission denied")
    if hasattr(event, "group_id"):
        from src.plugins.group_settings.config import is_plugin_disabled, is_quiet_blocking_plugin
        disabled = is_plugin_disabled(event.group_id, plugin) and not is_opt_in_switch(plugin, matcher)
        if disabled or is_quiet_blocking_plugin(event.group_id, plugin):
            raise IgnoredException("group disabled")


def _check_share(event: MessageEvent, matcher: Matcher) -> None:
    """经过准入检查的链接解析器才查询分享去重缓存。"""
    for handler in matcher.handlers:
        platform = getattr(handler.call, "_share_platform", None)
        if platform:
            from src.bot_core.parsed_share import cache, scope_for, seed_for
            if cache.duplicate(scope_for(event), seed_for(event, platform)):
                raise IgnoredException("duplicate share")
            return


def _admit(event: MessageEvent, matcher: Matcher, plugin: str) -> str | None:
    """公开帮助与系统命令按响应器身份豁免，返回值只决定任务观测的类别。"""
    if is_public_help(matcher) or is_system_command(matcher):
        return None
    text = event.get_plaintext().strip()
    _check_access(plugin, text, event, matcher)
    if plugin.endswith("_parser"):
        _check_share(event, matcher)
    names = [getattr(handler.call, "__name__", "") for handler in matcher.handlers]
    return category_for(plugin, names, text)


def install_runtime_control():
    """只安装一次前置/后置钩子；反复导入或调用不会重复注册。"""
    global _installed
    if _installed:
        return
    _installed = True
    debug_runtime.install()

    # 这是异步生成器依赖：执行到 yield 前检查权限，处理器结束后继续执行 finally 清理。
    # 公开入口、普通白名单、群开关和重复分享仍各自检查；通过后才记录这次工作。
    # 分阶段功能先记录查询，再由各阶段记录计算；计数不会拒绝后来的请求。
    # 记录挂在 matcher 上供后置钩子观测；两个退出路径都能 release，计数只减少一次。
    async def reservation(bot: Bot, event: MessageEvent, matcher: Matcher):
        """业务执行前检查权限、群设置和重复分享，再记录用户/类别任务。
        yield 把记录交给框架管理；无论正常结束、报错或其它检查拒绝，finally 都负责回收。"""
        debug_runtime.begin(bot, event, matcher)
        plugin = local_plugin_name(matcher.plugin_name or "")
        category = _admit(event, matcher, plugin)
        lease = None
        try:
            if category:
                # 第二段只做观测。普通插件记录整次任务；分阶段插件先记录查询，
                # 再由实际抓取/绘图/模型阶段记录对应类别工作。
                phased = plugin in {"comment_analysis", "emojimix"}
                user = (bot.self_id, str(event.user_id))
                group = (bot.self_id, str(event.group_id)) if hasattr(event, "group_id") else None
                lease = gate.acquire(category, user, group, _capacity=not phased)
                matcher._workload_lease = lease
                if phased:
                    matcher._workload_workflow = Workflow(gate, lease, user, group, category)
            matcher._health_started = time.monotonic()
            # yield 是把清理责任交给框架退出栈，不是返回后永远不再执行。
            # 响应器结束时会回到 finally；后置钩子还会再释放一次，Lease 会去重。
            yield lease
        finally:
            # NoneBot 会把生成器依赖放进事件退出栈，其它前置钩子拒绝也能释放。
            if lease:
                lease.release()

    # 函数体的 pass 不是没有运行控制：Depends 会先执行 reservation，失败时本函数不会正常开始。
    # use_cache=False 要求每个响应器单独检查，不能复用另一个响应器已经通过的准入结果。
    @run_preprocessor
    async def before(_lease=Depends(reservation, use_cache=False)):
        pass

    # 业务函数退出后回收占位，并以 monotonic 时间差记录这一次执行耗时。
    # 执行阶段记录反映整个响应器；抓取、绘图等细分阶段由插件自己的 health.record/skip 记录。
    @run_postprocessor
    async def after(matcher: Matcher, exception: Exception | None):
        """回收查询占位，并记录响应器耗时；业务阶段由各插件自己记录。"""
        lease = getattr(matcher, "_workload_lease", None)
        if lease:
            lease.release()
        started = getattr(matcher, "_health_started", None)
        if started is not None:
            health.record(local_plugin_name(matcher.plugin_name or ""), "execution",
                          ok=exception is None, error=exception,
                          elapsed=time.monotonic() - started)
