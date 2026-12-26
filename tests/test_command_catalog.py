"""帮助清单完整性、权限分离与发送回退测试，不访问外网或 QQ。"""

import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message
from scripts.check_command_catalog import check_catalog
from scripts.sync_command_docs import sync
from src.bot_core.help_image import HelpImagePage
from src.bot_core.help_menu import HelpMenu
from src.command_catalog import (
    CATEGORIES, PLUGINS, _select_plugins, build_command_menu, command_lines,
    plugin_label, render_command_text, split_help_text,
)
from tests.test_ai_chat_help import handlers


class CatalogTests(unittest.TestCase):
    def render(self, *, topic="", roles=(), is_group=True, hidden=(), disabled=(), **options):
        return render_command_text(
            "10001", is_group=is_group, topic=topic,
            enabled=lambda plugin: plugin not in disabled,
            ordinary_visible=lambda plugin, uid: plugin not in hidden,
            has_role=lambda uid, role: role in roles, **options,
        )

    # 用源码 AST 找真实注册，再核对共用清单；新增命令不能漏写别名、管理角色或帮助说明。
    def test_rss_management_is_visible_in_the_right_menu_only(self):
        for group in (True, False):
            ordinary = self.render(topic="elf_rss", is_group=group)
            for command in ("/show ", "/add ", "/change ", "/add_cookies "):
                self.assertNotIn(command, ordinary)
        admin = self.render(topic="elf_rss", admin_only=True, roles={"GROUP_ADMIN"})
        self.assertIn("/show ", admin)
        self.assertIn("/add ", admin)
        self.assertNotIn("/add_cookies ", admin)
        private = self.render(topic="elf_rss", admin_only=True, is_group=False, is_superuser=True)
        self.assertIn("/add_cookies ", private)
        self.assertNotIn("/add_cookies ", self.render(
            topic="elf_rss", admin_only=True, is_group=False, is_superuser=True, hidden={"elf_rss"},
        ))

    def test_template_switches_distinguish_private_group_and_global_scope(self):
        ordinary = self.render(topic="memes")
        self.assertIn("/表情搜索", ordinary)
        self.assertNotIn("/禁用表情", ordinary)
        self.assertNotIn("/全局禁用表情", ordinary)
        admin = self.render(topic="memes", roles={"GROUP_ADMIN"}, admin_only=True)
        self.assertIn("/启用表情", admin)
        self.assertNotIn("/全局启用表情", admin)
        self.assertIn("/全局启用表情", self.render(topic="memes", admin_only=True, is_superuser=True))
        self.assertIn("/启用表情", self.render(topic="memes", is_group=False))
        self.assertNotIn("/全局启用表情", self.render(topic="memes", is_group=False))

    def test_all_registrations_aliases_and_roles_are_documented(self):
        self.assertEqual(check_catalog(), [])

    # 共享清单是生成区的来源；插件 README 与 COMMAND_REFERENCE 必须同步，防止菜单和文档给出不同写法。
    def test_readmes_and_reference_match_catalog(self):
        self.assertEqual(sync(check=True), [])

    def test_display_names_are_unique_and_select_the_same_plugin_as_ids(self):
        self.assertEqual(len(PLUGINS), len({p.title.casefold() for p in PLUGINS}))
        for plugin in PLUGINS:
            with self.subTest(name=plugin.name):
                self.assertTrue(plugin.title.strip())
                self.assertEqual(_select_plugins(plugin.title.casefold()), ((plugin,), None))
                self.assertEqual(_select_plugins(plugin.name), ((plugin,), None))
                self.assertEqual(plugin_label(plugin.name), f"{plugin.title}（{plugin.name}）")

    def test_menu_titles_match_across_permissions_without_exposing_commands(self):
        for is_group in (False, True):
            for admin_only in (False, True):
                for ordinary in (False, True):
                    menu = build_command_menu(
                        "10001", is_group=is_group, admin_only=admin_only, is_superuser=True,
                        enabled=lambda name: True, ordinary_visible=lambda name, uid: ordinary,
                        has_role=lambda uid, role: True,
                    )
                    for group in menu.groups:
                        self.assertEqual(group.summary, "、".join(s.title for s in group.sections))
                        for section in group.sections:
                            self.assertEqual(section.text.splitlines()[0], plugin_label(section.name))
                            self.assertTrue(section.navigation.endswith(" " + section.name))
        for title, hidden_command in (("AI 聊天", "/voice"), ("Pixiv 作品解析", "/pixivai")):
            plugin = _select_plugins(title.casefold())[0][0]
            text = self.render(topic=title, hidden={plugin.name})
            self.assertIn(plugin_label(plugin.name), text)
            self.assertNotIn(hidden_command, text)
            self.assertNotIn(plugin_label(plugin.name), self.render(topic=title, disabled={plugin.name}))
        self.assertIn("只处理公开普通作品", self.render(topic="pixiv", hidden={"pixiv_parser"}))
        self.assertIn("须加 /pixivai", self.render(topic="pixiv"))

    def test_previous_titles_and_subscription_shortcuts_remain_searchable(self):
        for query, name in (("AI 聊天、语音与记忆", "ai_chat"), ("图片图库、搜索与配字", "image_store"),
                            ("今日早报", "morning_news"), ("B站", "bilibili_monitor"), ("X", "twitter_monitor")):
            with self.subTest(query=query):
                self.assertEqual(self.render(topic=query), self.render(topic=name))
                self.assertIn(plugin_label(name), self.render(topic=query))

    # 插件逻辑名及检索别名应指向同一项帮助，不能把其它插件的参数夹进结果。
    def test_topic_selects_one_plugin_and_its_aliases(self):
        text = self.render(topic="图库")
        for command in ("/vectorindex", "/caption", "/索引图片", "/list", "-top/-bottom/-center"):
            self.assertIn(command, text)
        self.assertNotIn("/steambind", text)
        self.assertNotIn("/pixivtag", text)

    # 每个插件只归入一个分类；缺失会导致找不到，重复会导致菜单重复展示。
    def test_every_plugin_belongs_to_one_category(self):
        names = [name for category in CATEGORIES for name in category.plugins]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), {plugin.name for plugin in PLUGINS})

    # 分类查询先匹配分类再按权限筛选，不能通过改查询词绕过普通白名单或角色检查。
    def test_category_query_groups_plugins_without_bypassing_permissions(self):
        text = self.render(topic="图片", hidden={"image_store"}, disabled={"pixiv_parser"})
        self.assertIn("/搜源", text)
        self.assertIn("/表情详情", text)
        self.assertNotIn("/save", text)
        self.assertNotIn("/pixivai", text)
        self.assertNotIn("/steambind", text)
        admin = self.render(topic="订阅", admin_only=True, roles={"subscriptions"})
        self.assertIn("/twitter sub", admin)
        self.assertIn("/bili sub", admin)
        self.assertIn("/steam library", admin)
        self.assertNotIn("/推特列表", admin)
        self.assertNotIn("/提醒", admin)

    # 目录卡片、插件详情、全部参数表共用相同可见集合，展开操作不应扩大用户权限。
    def test_index_details_and_full_table_share_the_same_permissions(self):
        options = dict(is_group=True, enabled=lambda name: name != "game_party",
                       ordinary_visible=lambda name, uid: name != "image_store", has_role=lambda uid, role: False)
        index = build_command_menu("10001", **options)
        full = build_command_menu("10001", topic="全部", **options)
        detail = build_command_menu("10001", topic="twitter", **options)
        category = build_command_menu("10001", topic="图片", **options)
        self.assertEqual(index.layout, "index")
        self.assertEqual(full.layout, "details")
        self.assertEqual(index.text, full.text)
        self.assertEqual(detail.layout, "details")
        self.assertEqual(category.layout, "category")
        self.assertNotIn("image_store", [section.name for group in category.groups for section in group.sections])
        self.assertEqual([section.name for group in detail.groups for section in group.sections], ["twitter_monitor"])
        self.assertNotIn("/save", index.text)
        self.assertNotIn("/twitter sub", detail.text)
        self.assertTrue(all(section.navigation.startswith("/cmd ") for group in index.groups for section in group.sections))

    # 管理菜单同时核对角色并排除普通命令；仅切换布局不能把普通入口带进管理表格。
    def test_admin_only_respects_roles_and_skips_ordinary_entries(self):
        text = self.render(admin_only=True, roles={"subscriptions"})
        self.assertIn("/twitter test", text)
        self.assertIn("/bili sub", text)
        self.assertIn("/steam library", text)
        self.assertIn("使用权限：subscriptions", text)
        for hidden in ("/voice", "/b站测试", "/clrm ctx", "/plugin", "/group quiet", "/adm twitter"):
            self.assertNotIn(hidden, text)
        self.assertNotIn("自动功能、后台服务", text)

    # 集中改名只影响菜单入口/个人清除，twitter sub 等直接管理业务命令保持自己的注册名。
    def test_custom_menu_names_do_not_rename_management_commands(self):
        text = self.render(admin_only=True, roles={"ai_memory"}, admin="管理", clear="清记忆")
        self.assertIn("/管理 cmd", text)
        self.assertIn("/clrm ctx", text)
        self.assertNotIn("/管理 clrm", text)
        ordinary = self.render(topic="ai", admin="管理", admin_aliases={"adm"}, clear="清记忆",
                               clear_aliases={"clrm"}, models=["modeltest"])
        self.assertIn("/清记忆 me", ordinary)
        self.assertIn("别名：/clrm", ordinary)
        self.assertIn("别名：/adm cmd", ordinary)
        self.assertIn("/modeltest 消息", ordinary)

    # 把禁用插件、私聊限制和无角色情况放在一起，确认默认菜单仍严格按当前会话过滤。
    def test_default_catalog_hides_disabled_private_and_unauthorized_commands(self):
        text = self.render(is_group=False, hidden={"ai_chat"}, disabled={"game_party"})
        for hidden in ("/开黑", "/总结", "/voice", "/group quiet", "/clrm ctx", "/本群设置"):
            self.assertNotIn(hidden, text)
        self.assertIn("/help", text)
        self.assertIn("/adm cmd", text)
        self.assertIn("/echo 文字", text)
        self.assertIn("自然对话", text)

    def test_renamed_command_with_colon_preserves_table_columns(self):
        menu = build_command_menu(
            "10001", topic="ai", is_group=True, clear="个人：清除", clear_aliases={"clrm"},
            enabled=lambda name: True, ordinary_visible=lambda name, uid: True, has_role=lambda uid, role: False,
        )
        commands = menu.groups[0].sections[0].commands
        entry = next(command for command in commands if "/clrm" in command.aliases)
        self.assertEqual(entry.forms[0][0], "/个人：清除 me")
        self.assertTrue(entry.forms[0][1].startswith("清除自己的长期对话记忆"))

    def test_each_role_is_checked_once_per_menu_and_refreshed_next_time(self):
        calls = []
        roles = {"ai_memory"}

        def check(uid, role):
            calls.append(role)
            return role in roles

        def render():
            return render_command_text(
                "10001", is_group=True, admin_only=True, enabled=lambda name: True,
                ordinary_visible=lambda name, uid: True, has_role=check,
            )

        self.assertIn("/clrm ctx", render())
        self.assertEqual(calls.count("ai_memory"), 1)
        roles.clear()
        self.assertNotIn("/clrm ctx", render())
        self.assertEqual(calls.count("ai_memory"), 2)

    # 同一入口的多种参数写法都应出现在对应普通/管理菜单；不能只保留最简写法而遗漏子操作。
    def test_every_command_form_has_its_corresponding_menu(self):
        roles = {"subscriptions", "ai_memory", "plugin_manager", "group_settings", "SUPERUSERS", "GROUP_ADMIN"}
        menus = {
            (admin, private): self.render(admin_only=admin, roles=roles, is_group=not private, is_owner=private)
            for admin in (False, True) for private in (False, True)
        }
        for plugin in PLUGINS:
            for command in plugin.commands:
                private = command.access in {"private", "private_owner"}
                menu = menus[bool(command.role), private]
                for line in command_lines(command):
                    self.assertIn(line, menu)
                if command.role:
                    self.assertFalse(any(syntax.startswith("{admin}") for syntax, _ in command.forms))

    def test_owner_commands_only_appear_in_owner_private_chat(self):
        for group, owner in ((True, True), (True, False), (False, False), (False, True)):
            with self.subTest(group=group, owner=owner):
                menu = self.render(is_group=group, is_owner=owner)
                for form in ("/收 [文字", "/找 [关键词]", "/cc表情 ", "/gpt 问题"):
                    self.assertEqual(form in menu, owner and not group, form)
        for topic in ("收藏", "聊天与识图", "全部"):
            self.assertNotIn("/收 ", self.render(is_group=False, topic=topic))
        self.assertNotIn("/收 ", self.render(is_group=False, is_owner=True, hidden={"private_bookmarks"}))

    def test_handler_permissions_and_global_debug(self):
        ordinary = self.render()
        self.assertIn("/botinfo", ordinary)
        for command in ("/botstatus", "/健康检查", "/botbackup", "/表情用量"):
            self.assertNotIn(command, ordinary)
        admin = self.render(admin_only=True, roles={"ai_memory"})
        for command in ("/botstatus", "/健康检查", "/botbackup", "/表情用量", "/debug"):
            self.assertIn(command, admin)
        self.assertNotIn("/人设 群号", admin)
        self.assertIn("/人设 群号", self.render(admin_only=True, roles={"ai_memory"}, is_group=False))
        superuser = self.render(admin_only=True, is_superuser=True)
        for command in ("/debug", "/botbackup", "/botstatus"):
            self.assertIn(command, superuser)
        for command in ("/表情用量", "/clrm ctx", "/人设 切换"):
            self.assertNotIn(command, superuser)
        restricted = self.render(admin_only=True, roles={"ai_memory"}, hidden={"ai_chat", "bot_info"})
        self.assertNotIn("/botbackup", restricted)
        self.assertNotIn("/botstatus", restricted)
        self.assertIn("/debug", restricted)
        disabled = self.render(admin_only=True, roles={"ai_memory"}, disabled={"ai_chat"})
        self.assertIn("/debug", disabled)
        self.assertNotIn("/表情用量", disabled)
        self.assertNotIn("/botbackup", disabled)

    def test_whole_sentence_triggers_have_no_slash_and_preserve_role_boundaries(self):
        ordinary = self.render(topic="fortune", hidden={"fortune"})
        self.assertIn("主题列表", ordinary)
        self.assertIn("查看主题", ordinary)
        for text in ("/主题列表", "/查看主题", "/今日运势", "设置原神签", "重置主题"):
            self.assertNotIn(text, ordinary)
        admin = self.render(topic="fortune", roles={"GROUP_ADMIN"}, admin_only=True)
        self.assertIn("设置原神签", admin)
        self.assertNotIn("/设置原神签", admin)
        self.assertNotIn("/重置抽签主题", admin)
        self.assertNotIn("设置原神签", self.render(topic="fortune", admin_only=True))
        self.assertNotIn("主题列表", self.render(topic="fortune", is_group=False))
        tarot = self.render(topic="tarot", admin_only=True, is_superuser=True)
        self.assertIn("开启群聊转发", tarot)
        self.assertNotIn("/开启群聊转发", tarot)
        eat = self.render(topic="what2eat")
        self.assertIn("今天吃什么", eat)
        self.assertNotIn("/今天吃什么", eat)

    def test_private_help_excludes_group_only_community_features(self):
        normal = self.render(topic="what2eat", is_group=False)
        self.assertIn("今天吃什么", normal)
        self.assertNotIn("/群菜单", normal)
        self.assertNotIn("/基础菜单", normal)
        admin = self.render(topic="what2eat", is_group=False, is_superuser=True, admin_only=True)
        self.assertNotIn("/开启小助手", admin)
        self.assertNotIn("/添加 菜名", admin)
        self.assertIn("/加菜 菜名", admin)
        self.assertNotIn("开启群聊转发", self.render(
            topic="tarot", is_group=False, is_superuser=True, admin_only=True,
        ))
        self.assertNotIn("原神抽签", self.render(topic="fortune", is_group=False))

    def test_antirecall_local_route_and_community_commands_have_separate_access(self):
        topic = "antirecall"
        self.assertNotIn("/开启本群防撤回", self.render(topic=topic))
        self.assertNotIn("/开启本群防撤回", self.render(topic=topic, admin_only=True, is_superuser=True))
        granted = dict(topic=topic, admin_only=True, roles={"group_settings"})
        self.assertIn("/开启本群防撤回", self.render(**granted))
        hidden = self.render(**granted, hidden={topic})
        self.assertNotIn("/开启本群防撤回", hidden)
        self.assertIn("/group switch", hidden)

    def test_public_group_only_permission_is_preserved_in_docs_and_menu(self):
        command = next(cmd for plugin in PLUGINS for cmd in plugin.commands if cmd.key == "主题列表")
        self.assertEqual(command.permission_label(), "公开查看 / 仅群聊")
        self.assertEqual(command.permission_label(plugin="fortune"), "公开查看；仅群聊")

    def test_chat_notes_follow_the_commands_they_explain(self):
        ordinary = self.render(topic="ai", is_group=False)
        self.assertIn("/think 直接显示", ordinary)
        self.assertNotIn("/群档案", ordinary)
        self.assertNotIn("/表情改", ordinary)
        self.assertNotIn("/clrm diary", ordinary)
        self.assertNotIn("/think", self.render(topic="ai", hidden={"ai_chat"}))
        superuser = self.render(topic="ai", admin_only=True, is_superuser=True)
        self.assertNotIn("/表情改", superuser)
        self.assertNotIn("/clrm memes", superuser)
        admin = self.render(topic="ai", admin_only=True, roles={"ai_memory"})
        self.assertIn("表情包标错时", admin)
        self.assertNotIn("/think", admin)

    # 管理主题查询只缩小结果，不放宽角色与群聊限制。
    def test_admin_topic_filters_and_group_only_hides_in_private(self):
        text = self.render(admin_only=True, topic="twitter", roles={"subscriptions", "group_settings"})
        self.assertIn("/twitter sub", text)
        self.assertNotIn("/bili sub", text)
        private = self.render(admin_only=True, is_group=False, roles={"group_settings"})
        self.assertNotIn("/group quiet", private)
        self.assertIn("/group switch", private)

    # 普通白名单拒绝时仍可查公开帮助；管理菜单继续按角色独立判权。
    def test_white_list_keeps_public_help_and_separate_admin_authorization(self):
        text = self.render(hidden={"ai_chat"}, models=["modeltest"])
        self.assertIn("/help", text)
        self.assertIn("/cmd", text)
        self.assertIn("自然对话", text)
        self.assertNotIn("/voice", text)
        self.assertNotIn("/modeltest 消息", text)
        admin = self.render(admin_only=True, roles={"ai_memory"}, hidden={"ai_chat"})
        self.assertIn("/clrm ctx", admin)

    # 无管理角色或使用旧查询方法时，应得到明确的管理菜单导航，避免只有一段没有解释的空结果。
    def test_no_role_and_old_admin_topic_have_clear_menu_instructions(self):
        text = self.render(admin_only=True)
        self.assertIn("没有可用的管理命令", text)
        self.assertIn("只查询菜单，不执行管理操作", text)
        self.assertNotIn("/plugin", text)
        self.assertIn("/adm cmd", self.render(topic="管理员"))
        self.assertIn("未找到", self.render(topic="does_not_exist"))

    # 文字拆段必须能完整拼回长菜单，包含空行和特殊字符；分段不等于允许删减说明。
    def test_text_segments_preserve_entire_long_menu(self):
        original = self.render()
        chunks = split_help_text(original)
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), original)
        self.assertTrue(all(len(chunk) <= 2200 for chunk in chunks))
        self.assertEqual("".join(split_help_text("超长行" * 2000, 200)), "超长行" * 2000)
        with self.assertRaises(ValueError):
            split_help_text("a", 0)


class CommandSendingTests(unittest.IsolatedAsyncioTestCase):
    # 用 AsyncMock 接住消息发送，只检查发了什么、发了几次，不向真实 QQ 会话发送。
    def matcher(self):
        return SimpleNamespace(send=AsyncMock(), finish=AsyncMock())

    # 显式选择文字时跳过绘图并发送全部分段，让需要复制命令的用户获得完整参数。
    async def test_text_option_sends_all_segments_without_rendering(self):
        matcher = self.matcher()
        expected = "第一段\n" * 1000 + "最后一行"
        with patch.object(handlers, "build_command_text", return_value=expected) as build, patch.object(
            handlers, "render_help_images"
        ) as render:
            await handlers.handle_cmd(SimpleNamespace(user_id=10001), matcher, Message("image_store 文字"))
        build.assert_called_once_with(10001, is_group=False, topic="image_store")
        render.assert_not_called()
        self.assertEqual("".join(str(call.args[0]) for call in matcher.send.await_args_list), expected)
        matcher.finish.assert_awaited_once_with()

    # 默认菜单走图片路径，多页结果必须全部发送，不能只返回第一页。
    async def test_default_menu_sends_every_image_page(self):
        matcher = self.matcher()
        pages = [HelpImagePage(b"page1", "first"), HelpImagePage(b"page2", "last")]
        menu = HelpMenu("普通命令", ("menu",), ())
        with patch.object(handlers, "build_command_menu", return_value=menu), patch.object(
            handlers, "render_help_images", return_value=pages
        ) as render:
            await handlers.handle_cmd(SimpleNamespace(user_id=10001), matcher, Message("twitter"))
        render.assert_called_once_with(menu.text, title="普通命令", menu=menu)
        self.assertEqual([call.args[0][0].type for call in matcher.send.await_args_list], ["image", "image"])
        matcher.finish.assert_awaited_once_with()

    # 绘图失败回退完整原文；CQ 字面内容必须仍是文字，不能被意外转成消息段。
    async def test_render_failure_preserves_all_text_and_cq_literals(self):
        matcher = self.matcher()
        expected = "菜单 [CQ:at,qq=all]\n最后一行"
        with patch.object(handlers, "render_help_images", side_effect=OSError("font unavailable")):
            await handlers._send_help_menu(matcher, expected, title="帮助")
        self.assertEqual(matcher.send.await_args.args[0].extract_plain_text(), expected)
        self.assertEqual(matcher.send.await_args.args[0][0].type, "text")

    # 模拟某页图片发送失败，只补该页文字；已经发送的页不应重发，后续页仍继续。
    async def test_image_send_failure_only_falls_back_for_failed_page(self):
        matcher = self.matcher()
        matcher.send.side_effect = [None, OSError("cannot send image"), None]
        pages = [HelpImagePage(b"page1", "first"), HelpImagePage(b"page2", "last")]
        with patch.object(handlers, "render_help_images", return_value=pages):
            await handlers._send_help_menu(matcher, "firstlast", title="帮助")
        calls = matcher.send.await_args_list
        self.assertEqual([call.args[0][0].type for call in calls], ["image", "image", "text"])
        self.assertEqual(str(calls[-1].args[0]), "last")

    # 调用管理菜单时显式传 admin_only，避免默认分支把普通命令展示成管理菜单。
    async def test_admin_menu_explicitly_selects_admin_permissions(self):
        matcher = self.matcher()
        with patch.object(handlers, "build_command_text", return_value="管理菜单") as build:
            await handlers.handle_admin_menu(SimpleNamespace(user_id=10001), matcher, Message("cmd twitter 文字"))
        build.assert_called_once_with(10001, is_group=False, topic="twitter", admin_only=True)
        self.assertEqual(str(matcher.send.await_args.args[0]), "管理菜单")

    # 旧的 /adm 业务参数仅提示新用法，不能继续执行已移除的前缀式管理操作。
    async def test_old_prefixed_operations_only_return_menu_usage(self):
        matcher = self.matcher()
        with patch.object(handlers, "build_command_text") as build:
            await handlers.handle_admin_menu(SimpleNamespace(user_id=10001), matcher, Message("clrm group"))
        build.assert_not_called()
        text = matcher.finish.await_args.args[0]
        self.assertIn("/adm cmd", text)
        self.assertIn("只查看菜单，不执行操作", text)
        matcher.send.assert_not_awaited()

    # /help 与 /cmd 默认都使用图片发送；概览不能遗漏这条公共发送路径。
    async def test_help_also_defaults_to_image(self):
        matcher = self.matcher()
        menu = HelpMenu("功能概览", ("功能",), (), "overview")
        with patch.object(handlers, "build_help_menu", return_value=menu), patch.object(
            handlers, "render_help_images", return_value=[HelpImagePage(b"png", "功能")]
        ) as render:
            await handlers.handle_help(SimpleNamespace(user_id=10001), matcher, Message())
        render.assert_called_once_with(menu.text, title="功能概览", menu=menu)
        self.assertEqual(matcher.send.await_args.args[0][0].type, "image")

    # 表格续页可能没有独立标准 text 片段；发送失败时使用 fallback_text，不能发空字符串。
    async def test_continuation_page_uses_its_readable_fallback(self):
        matcher = self.matcher()
        matcher.send.side_effect = [OSError("cannot send image"), None]
        with patch.object(handlers, "render_help_images", return_value=[HelpImagePage(b"png", "", "续页完整内容")]):
            await handlers._send_help_menu(matcher, "原文", title="帮助")
        self.assertEqual(matcher.send.await_args_list[-1].args[0].extract_plain_text(), "续页完整内容")
