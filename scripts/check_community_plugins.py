"""在隔离目录验证社区插件加载，不连接 QQ、不启动外部服务、不读取生产密钥。

默认在临时隔离目录初始化NoneBot并加载社区插件，核对真实注册与可选绘图。
main 按参数选择检查；--initialize-database 是例外，会在项目目录初始化实际社区数据库。
"""

from __future__ import annotations

import asyncio
import argparse
from argparse import Namespace
from pathlib import Path
import os
import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))


def _parse_args() -> Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize-database", action="store_true",
                        help="初始化项目社区数据库，仍不读取生产配置、不连接 QQ")
    parser.add_argument("--check-search", action="store_true",
                        help="使用离线测试字符串验证完整搜图包加载，不发任何搜索请求")
    parser.add_argument("--render", action="store_true", help="在隔离目录实际生成词云和表情图片")
    return parser.parse_args()


def _initialize(args: Namespace) -> Path:
    import nonebot
    from nonebot.adapters.onebot.v11 import Adapter

    sandbox = PROJECT / ".community-check"
    sandbox.mkdir(exist_ok=True)
    os.chdir(PROJECT if args.initialize_database else sandbox)
    empty_env = sandbox / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    # 明确覆盖环境文件，并使用隔离数据库。仅声明新插件，不加载 launcher。
    search_config = {"saucenao_api_key": "offline-validation-only"} if args.check_search else {}
    database_config = {} if args.initialize_database else {
        "sqlalchemy_database_url": "sqlite+aiosqlite:///" + str(sandbox / "migration-check.sqlite3")
    }
    nonebot.init(_env_file=empty_env, driver="~fastapi+~httpx", log_level="WARNING",
                 nickname={"插件检查"}, command_start={"/"},
                 localstore_use_cwd=True, memes_check_resources_on_startup=False,
                 **search_config, **database_config)
    nonebot.get_driver().register_adapter(Adapter)
    return sandbox


def _load_plugins() -> None:
    import nonebot
    from src.community_plugins import COMMUNITY_MODULES

    for local in (*COMMUNITY_MODULES, "group_settings", "whitelist"):
        if not nonebot.load_plugin(f"src.plugins.{local}"):
            raise RuntimeError(f"LOAD_FAILED: {local}")
        print(f"LOAD_OK: {local}")


def _command_rules() -> tuple[dict, dict]:
    # 按运行时注册结果核对社区主命令，补足本地 AST 检查不读取依赖的部分。
    from nonebot.matcher import matchers
    from nonebot.rule import CommandRule, FullmatchRule, RegexRule
    from nonebot_plugin_alconna import AlconnaMatcher
    from arclet.alconna import command_manager
    from src.community_plugins import local_plugin_name
    from src.command_catalog import PLUGINS

    commands = {p.name: set() for p in PLUGINS if p.external}
    rules = {name: [] for name in commands}
    for priority_matchers in matchers.values():
        for matcher in priority_matchers:
            name = local_plugin_name(matcher.plugin_name or "")
            if name not in commands:
                continue
            if issubclass(matcher, AlconnaMatcher):
                command = matcher.command()
                commands[name].add(str(command.command).lstrip("/"))
                # Alconna 把 aliases 挂在快捷命令表，普通的 CommandRule 无法看到它们。
                for alias, shortcut in command_manager.get_shortcut(command).items():
                    if "/" in getattr(shortcut, "prefixes", ()):
                        commands[name].add(alias)
            for checker in matcher.rule.checkers:
                if isinstance(checker.call, CommandRule):
                    commands[name].update(" ".join(cmd) for cmd in checker.call.cmds)
                elif isinstance(checker.call, (FullmatchRule, RegexRule)):
                    rules[name].append(checker.call)
    return commands, rules


async def _matches_text(rules: list, text: str) -> bool:
    """只执行 NoneBot 的纯匹配规则，不调用发送、查库等业务处理器。"""
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

    event = GroupMessageEvent.model_construct(group_id=123456, user_id=10001, message=Message(text))
    for rule in rules:
        if await rule(event, {}):
            return True
    return False


async def _check_commands() -> None:
    from src.admin_console import _routes
    from src.command_catalog import PLUGINS

    commands, rules = _command_rules()
    missing = []
    for plugin in PLUGINS:
        if not plugin.external or plugin.name == "anime_trace":
            continue  # 自定义角色识别规则在 _check_anime_trace 中独立验证。
        for command in plugin.commands:
            name = plugin.name
            if (name, command.key) == ("antirecall", "group switch"):
                # 防撤回沿用群设置入口，核对确实注册了相同管理角色的路由。
                route = _routes.get(("group", "switch"))
                if not route or route[0] != command.role:
                    missing.append("group_settings/group switch")
                continue
            if command.plain:
                examples = [form for form, _ in command.forms]
                for text in [*examples, *command.aliases]:
                    if not await _matches_text(rules[name], text):
                        missing.append(f"{name}/{text}")
            else:
                for text in (command.key, *command.aliases):
                    if text not in commands[name] and not await _matches_text(rules[name], "/" + text):
                        missing.append(f"{name}/{text}")
    if missing:
        raise AssertionError(f"COMMAND_MISSING: {missing}")
    print("COMMUNITY_COMMANDS_OK")


async def _check_database() -> None:
    # 初始化隔离库并验证 SQLite 与 ORM 模型兼容性，不运行启动/连接回调。
    from nonebot_plugin_orm import get_session, migrate
    from sqlalchemy.util import greenlet_spawn
    from sqlalchemy import text

    # get_session 会初始化引擎。只运行正常 upgrade，不使用开发用 sync（会重建表）。
    get_session()
    with migrate.AlembicConfig(cmd_opts=Namespace(cmd=(migrate.upgrade, [], []))) as alembic_config:
        await greenlet_spawn(migrate.upgrade, alembic_config)
    async with get_session() as session:
        assert await session.scalar(text("SELECT 1")) == 1
    print("DATABASE_OK")
    # 再用正常启动检查验证迁移状态，避免靠永久关闭检查来掩盖模式问题。
    with migrate.AlembicConfig(cmd_opts=Namespace(cmd=(migrate.check, [], []))) as alembic_config:
        await greenlet_spawn(migrate.check, alembic_config)
    print("DATABASE_MIGRATIONS_OK")


async def _check_wordcloud() -> None:
    # 离线验证发送拦截：模拟目标，不调用任何 QQ API，不改群设置文件。
    from src.plugins import wordcloud
    from nonebot_plugin_alconna import Target
    target = Target("123456", private=False)
    original_send = AsyncMock(return_value="sent")
    with patch.object(wordcloud, "should_skip_push", return_value=True), \
            patch.object(wordcloud, "_upstream_target_send", original_send):
        token = wordcloud._scheduled_wordcloud.set(True)
        try:
            assert await target.send("check") is None
            original_send.assert_not_awaited()
        finally:
            wordcloud._scheduled_wordcloud.reset(token)
        assert await target.send("check") == "sent"  # 其它插件发送不受词云上下文影响。
    with patch.object(wordcloud, "_upstream_run_task", AsyncMock(side_effect=RuntimeError("test"))):
        try:
            await wordcloud._run_task_with_settings(SimpleNamespace())
        except RuntimeError:
            pass
        assert not wordcloud._scheduled_wordcloud.get()


async def _check_rss() -> None:
    from src.plugins import elf_rss

    rss_send = AsyncMock(return_value=True)
    with patch.object(elf_rss, "should_skip_push", return_value=True), \
            patch.object(elf_rss, "_upstream_send_group", rss_send):
        assert await elf_rss._send_group_with_settings(None, "check", "123456") is True
        rss_send.assert_not_awaited()
        item = {"id": "offline-check", "to_send": True}
        state = {"tinydb": None, "header_message": "check", "error_count": 0}
        rss = SimpleNamespace(user_id=[], group_id=["123456"], guild_channel_id=[],
                              send_forward_msg=False, duplicate_filter_mode=False)
        from ELF_RSS2.parsing import send_message
        with patch.object(send_message, "get_bot", AsyncMock(return_value=SimpleNamespace())), \
                patch.object(send_message, "write_item", Mock()):
            await send_message.handle_send_msgs(rss, ["check"], [item], state)
        assert "to_send" not in item and state["error_count"] == 0


async def _check_anime_trace() -> None:
    from nonebot.adapters.onebot.v11 import Message
    from src.plugins import anime_trace

    for content, expected in (("/识别角色", True), ("/识别角色 gal", True),
                              ("谈谈 /识别角色 的用法", False), ("https://example.com/ 识别角色", False)):
        assert await anime_trace._role_command(SimpleNamespace(message=Message(content))) == expected
    print("GROUP_GUARDS_AND_COMMAND_BOUNDARIES_OK")


async def _check_preprocessors() -> None:
    from nonebot.adapters.onebot.v11 import Message

    # 调用本项目实际预处理器，证明上游包名可使用本地目录的权限配置。
    from src.plugins.group_settings import handlers as group_handlers
    from src.plugins import whitelist
    from src.community_plugins import COMMUNITY_MODULES
    from nonebot.adapters.onebot.v11 import GroupMessageEvent
    from nonebot.message import IgnoredException
    event = GroupMessageEvent.model_construct(group_id=123456, user_id=10001,
                                             message=Message("/offline-check"))
    for local, module in COMMUNITY_MODULES.items():
        matcher = SimpleNamespace(plugin_name=module)
        with patch.object(group_handlers.config, "is_plugin_disabled", return_value=True) as disabled:
            try:
                await group_handlers._group_settings_preprocessor(event, matcher)
            except IgnoredException:
                pass
            else:
                raise AssertionError(f"GROUP_DISABLED_NOT_BLOCKED: {local}")
            disabled.assert_called_once_with("123456", local)
        with patch.object(whitelist, "_load_config", return_value={local: ["99999"]}):
            try:
                await whitelist._whitelist_gate(matcher, event)
            except IgnoredException:
                pass
            else:
                raise AssertionError(f"WHITELIST_NOT_BLOCKED: {local}")
    print("COMMUNITY_PREPROCESSORS_OK")


def _check_categories() -> None:
    from nonebot.matcher import matchers
    from src.community_plugins import local_plugin_name

    # 真实上游生成的表情/搜索响应器也必须归入本地资源类别。
    from src.runtime_control import category_for
    categories = {"search": 0, "memes": 0}
    for priority_matchers in matchers.values():
        for matcher_class in priority_matchers:
            local = local_plugin_name(matcher_class.plugin_name or "")
            handler_names = [getattr(h.call, "__name__", "") for h in matcher_class.handlers]
            category = category_for(local, handler_names, "offline-check")
            if category in categories:
                categories[category] += 1
    assert categories["search"] >= 2, f"SEARCH_NOT_GUARDED: {categories}"
    assert categories["memes"] >= 300, f"MEMES_NOT_GUARDED: {categories}"
    print(f"WORKLOAD_MATCHERS_OK: search={categories['search']}; memes={categories['memes']}")


async def _check_render(sandbox: Path) -> None:
    from nonebot_plugin_wordcloud.data_source import get_wordcloud
    from meme_generator import get_memes
    from PIL import Image
    image = await get_wordcloud(["机器人 插件 词云 群聊 游戏 表情" * 12,
                                "群聊 机器人 游戏 测试 NoneBot" * 6], "offline-check")
    assert image, "WORDCLOUD_RENDER_EMPTY"
    assert Image.open(BytesIO(image)).size == (1920, 1200)
    (sandbox / "wordcloud-preview.png").write_bytes(image)
    memes = get_memes()
    meme = next(m for m in memes if m.key == "5000choyen")
    generated = meme.generate([], ["群聊", "机器人"], {})
    assert Image.open(BytesIO(generated)).width > 100
    (sandbox / "meme-preview.png").write_bytes(generated)
    print(f"RENDER_OK: wordcloud; memes={len(memes)}; template={meme.key}")


async def main() -> None:
    args = _parse_args()
    original = Path.cwd()
    try:
        sandbox = _initialize(args)
        # 搜图包装加载时会尝试本机代理。本检查不需要任何真实 TCP 连接。
        with patch("src.proxy_access.first_available_proxy", return_value=""):
            _load_plugins()
        await _check_commands()
        await _check_database()
        await _check_wordcloud()
        await _check_rss()
        await _check_anime_trace()
        await _check_preprocessors()
        _check_categories()
        if args.render:
            await _check_render(sandbox)
    finally:
        os.chdir(original)


if __name__ == "__main__":
    asyncio.run(main())
