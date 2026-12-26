"""图片菜单的数据结构：分类、插件帮助卡片与命令表格。

本模块不检查权限，也不绘图。调用者先筛选可见内容，再把同一份数据交给
图片和文字输出，避免两种菜单展示不同的指令。所有名称都是公开说明。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HelpCategory:
    # key 是稳定的程序标识；title 是展示给用户的中文名称，两者不要求相同。
    # description 说明这个分类收录哪些功能，color 是绘图使用的分类主题色。
    key: str
    title: str
    description: str
    color: str
    # 保存插件逻辑名来定义分类归属；这是分类配置，不代表这些插件当前都已获权/启用。
    plugins: tuple[str, ...]
    # aliases 用于识别用户输入的分类别称；真正可见的插件仍由命令清单按权限筛选。
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class HelpCommand:
    # 每种参数写法单独占表格一行；别名仍与这一组写法共用。
    # 一项 forms = (完整语法, 中文用途)，不是待调用的函数，也不会自行执行命令。
    forms: tuple[tuple[str, str], ...]
    # 这里保存已排好的展示文字；实际注册别名和角色校验在清单与响应器中完成。
    aliases: str = ""
    permission: str = ""

    # 普通白名单/公开入口不重复加文字权限行；额外角色或群聊限制才单独提示。
    # 这个属性只组织说明，不会授予角色或修改访问权限。
    @property
    def permission_text(self) -> str:
        # 普通权限已在菜单说明中介绍；角色名与“仅群聊”等特殊条件需单独写清。
        return f"使用权限：{self.permission}" if self.permission not in {"", "公开查看", "普通白名单"} else ""

    # forms 每项保存一条完整语法和用途；依次拼接，再附别名与非默认权限，供文字版与图片回退使用。
    @property
    def text(self) -> str:
        lines = [f"- {syntax}：{description}" for syntax, description in self.forms]
        if self.aliases:
            lines.append(f"- {self.aliases}")
        if self.permission_text:
            lines.append(self.permission_text)
        return "\n".join(lines)


@dataclass(frozen=True)
class HelpSection:
    # name 对应插件逻辑名，title 是帮助标题；navigation 是进入本插件详情的完整命令。
    name: str
    title: str
    navigation: str
    # commands 是显式入口；events 是自动解析/后台服务等无须发命令的能力；notes 是补充限制。
    commands: tuple[HelpCommand, ...] = ()
    events: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    # short_title 只用于紧凑概览；命令参数和完整标题不会因此被修改或删掉。
    short_title: str = ""

    # 插件帮助由标题、命令、自动触发与备注组成；空列表不生成空的说明项目。
    @property
    def text(self) -> str:
        lines = [f"{self.title}（{self.name}）"]
        lines.extend(command.text for command in self.commands)
        if self.events:
            lines.append("自动功能、后台服务与网页入口")
            lines.extend(f"- {event}" for event in self.events)
        lines.extend(f"说明：{note}" for note in self.notes)
        return "\n".join(lines)


@dataclass(frozen=True)
class HelpGroup:
    # category 定义外观与归属；sections 已经过权限、启用状态和会话类型筛选。
    # navigation 是分类详情入口，不是注册新的 NoneBot 响应器。
    category: HelpCategory
    navigation: str
    sections: tuple[HelpSection, ...]

    # 连接分类内各插件的完整帮助，保留空行边界，方便文字版逐插件阅读。
    @property
    def text(self) -> str:
        return "\n\n".join(section.text for section in self.sections)

    # 分类概览优先使用短标题；只有没有 short_title 的插件才回退完整标题，避免卡片过密。
    @property
    def summary(self) -> str:
        return "、".join(section.short_title or section.title for section in self.sections)

    # 概览文字保留分类摘要和导航指令；完整参数仍可从同一组的 sections 查看。
    @property
    def overview_text(self) -> str:
        return f"{self.category.title}：{self.summary}。\n查看详情：{self.navigation}"


@dataclass(frozen=True)
class HelpMenu:
    # 一份菜单是“筛选后的数据快照”。frozen=True 阻止字段重新赋值，tuple 固定项目顺序。
    # 图片和文字共享它，避免两条输出路径各自判断权限而产生不同结果。
    title: str
    intro: tuple[str, ...]
    groups: tuple[HelpGroup, ...]
    # overview 是功能概览，index 是分类目录，category 是分类内的插件导航，
    # details 则展开插件帮助卡片和参数表格。
    layout: str = "details"
    # 用于生成导航和页脚；普通菜单与管理菜单可以传不同入口，业务指令名仍来自各 section。
    menu_command: str = "/cmd"

    # 标题和介绍只生成一次；有分类时加两个换行，作为后续分类内容的起始边界。
    @property
    def prefix(self) -> str:
        return "\n".join((f"【{self.title}】", *self.intro)) + ("\n\n" if self.groups else "")

    # overview 使用分类摘要，其余布局使用完整插件帮助；图像目录可以折叠，但文字版仍保留完整用法。
    # 这是菜单的标准文字来源，回退消息与分页原文校验应使用同一份内容。
    @property
    def text(self) -> str:
        groups = (group.overview_text if self.layout == "overview" else group.text for group in self.groups)
        return self.prefix + "\n\n".join(groups)
