"""全项目的命令说明清单：/cmd、插件 README 和命令参考共用。

这里仅保存公开的命令名、别名、参数、权限和触发说明，不导入业务插件，不注册
响应器，也不读取模型密钥或运行数据。实际命令仍由各插件注册和执行。
新增命令后更新本表，再运行 scripts/sync_command_docs.py 同步文档；
scripts/check_command_catalog.py 会检查本表与源码注册是否一致。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from collections.abc import Callable, Iterable
from functools import cache
from typing import Literal

from src.bot_core.help_menu import HelpCategory, HelpCommand, HelpGroup, HelpMenu, HelpSection


# 只描述菜单展示条件。执行命令时仍由原响应器检查身份。
Access = Literal["default", "private", "private_owner", "handler_admin", "system_admin", "plugin_admin", "session_edit"]


@dataclass(frozen=True)
class CommandHelp:
    # key 对应注册入口，用于离线核对清单；forms 按顺序保存同一入口的全部参数写法与用途。
    key: str
    forms: tuple[tuple[str, str], ...]
    aliases: tuple[str, ...] = ()
    # role 为空表示普通入口；非空时按该角色检查。角色名是权限标识，不是命令名前缀。
    role: str = ""
    group_only: bool = False
    # public 仅表示这个入口可公开使用/查阅，不会顺带公开同插件的其它命令。
    public: bool = False
    access: Access = "default"
    # 整句匹配不需要命令前缀，显示名称和别名时都沿用真实写法。
    plain: bool = False

    @property
    def prefix(self) -> str:
        return "" if self.plain else "/"

    @property
    def needs_whitelist(self) -> bool:
        if self.plain or self.public:
            return False
        return not self.role or self.access in {"handler_admin", "plugin_admin"} or self.role in {"GROUP_ADMIN", "SUPERUSERS"}

    @property
    def handler_admin(self) -> bool:
        """这些管理入口直接用 on_command 注册，处理器内检查角色或 SUPERUSERS。"""
        return self.access in {"handler_admin", "system_admin"}

    def permission_label(self, *, plugin: str = "") -> str:
        """菜单和命令参考共用权限说明，文档额外标明插件并使用 Markdown。"""
        ordinary = f"`{plugin}` 普通命令白名单" if plugin else "普通白名单"
        label = "公开查看" if self.public else ordinary
        if self.plain and not self.public:
            label = "自然语句"
        if self.access == "session_edit":
            label = "私聊本人，群聊需群管理、群主或 SUPERUSERS"
        elif self.role == "GROUP_ADMIN":
            label = "群管理、群主或 SUPERUSERS"
        elif self.role == "SUPERUSERS":
            label = "SUPERUSERS"
        elif self.role:
            label = f"`{self.role}` 管理员角色" if plugin else self.role
        if self.handler_admin:
            label += " 或 SUPERUSERS"
        if self.role and self.needs_whitelist:
            label += f"，另需{ordinary}"
        if self.access == "private_owner":
            label += " / 仅唯一维护者私聊"
        elif self.access == "private":
            label += " / 仅私聊"
        if self.group_only:
            label += "；仅群聊" if plugin else " / 仅群聊"
        return label


@dataclass(frozen=True)
class PluginHelp:
    # name 是开关和权限使用的英文 ID。title 是所有菜单和文档共用的短名称，避免暗示受限功能。
    name: str
    title: str
    commands: tuple[CommandHelp, ...] = ()
    # events/notes 描述自动能力与限制；terms 只扩展查询匹配，不增加实际注册的命令别名。
    events: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    group_only_events: bool = False
    # external 标明由社区接入层加载的命令；离线检查不能仅从本地 on_command 推断它们。
    external: bool = False
    # 某些说明里直接写了指令，应随该指令一起显示或隐藏。
    command_notes: tuple[tuple[str, str], ...] = ()

    def notes_for(self, visible_keys: set[str] | None = None) -> tuple[str, ...]:
        """文档保留全部说明，菜单只补充当前可见命令的说明。"""
        return self.notes + tuple(
            note for key, note in self.command_notes if visible_keys is None or key in visible_keys
        )


# forms 里每项是 (参数写法, 用途说明)；more 扩展同一入口的其它用法，而不是注册新响应器。
# role 非空表示管理角色，public 表示普通白名单外也可查看/使用的公开入口。
def _cmd(key, syntax, description, *, aliases=(), role="", group_only=False, public=False,
         access: Access = "default", more=(), plain=False):
    """一个实际注册入口可有多种参数写法；别名只写一次。"""
    return CommandHelp(key, ((syntax, description), *more), aliases, role, group_only, public, access, plain)


# 按用户容易寻找的顺序排列；本地插件、社区接入目录与内置 echo 都有说明。
# {admin} 只用于管理菜单，{clear} 用于个人清除；业务管理命令不带管理前缀。
PLUGINS = (
    PluginHelp("ai_chat", "AI 聊天", (
        _cmd("help", "help", "查看图片功能概览", aliases=("帮助", "菜单"), public=True,
             more=(("help 文字", "以文字查看功能概览，方便复制"),)),
        _cmd("cmd", "cmd [插件名或分类]", "查看普通命令分类卡片；指定分类查看插件导航，指定插件展开帮助卡片与参数表格", aliases=("指令", "命令"), public=True,
             more=(("cmd 全部", "直接查看自己可用的全部普通入口与完整参数表格"),
                   ("cmd 图片", "查看图片与创作分类中的可用插件与详情入口"),
                   ("cmd twitter", "只看 X 命令与说明"), ("cmd 可用", "只看自己当前可用的命令"),
                   ("cmd [插件名或分类] 文字", "以文字查看普通命令，方便复制"))),
        _cmd("{admin}", "{admin} cmd [插件名或分类]", "查看获权管理分类；指定插件后用表格列出参数、范围和角色；仅查询菜单，不执行管理操作", public=True,
             more=(("{admin} cmd twitter", "只看自己有权使用的 X 订阅管理命令"),
                   ("{admin} cmd [插件名或分类] 文字", "以文字查看管理命令，方便复制"))),
        _cmd("{clear}", "{clear} me", "清除自己的长期对话记忆；不清群近期上下文"),
        _cmd("聊天模型", "聊天模型", "查看普通聊天的当前模型和可选模型", more=(
            ("聊天模型 列表", "列出可选模型和当前选择"),)),
        _cmd("聊天模型 切换", "聊天模型 切换 模型名", "全局切换私聊和群里 @ 机器人的普通聊天，立即生效并保存", role="ai_memory", more=(
            ("聊天模型 切换 默认", "恢复 grok → wbflash → deepseek 的内置顺序"),)),
        _cmd("人设", "人设", "查看当前人设", aliases=("persona",), more=(
            ("人设 列表", "列出可切换的人设"),
            ("人设 当前", "查看当前人设"))),
        _cmd("voice", "voice 内容", "同时回复文字和语音", aliases=("语音",)),
        _cmd("gpt", "gpt 问题或画面描述", "独立问答或使用 GPT 原生出图，可直接附图或引用图片", access="private_owner", more=(
            ("gpt 这是什么游戏", "引用一张截图后发送，GPT 读取本轮问题和所选图片"),
            ("gpt 画个早濑优香", "调用 GPT 原生图片工具并发送图片"),)),
        _cmd("cc表情", "cc表情 聊天内容", "试用选表情包，每次只传入本条文字", access="private_owner"),
        _cmd("think", "think", "直接显示上一轮的角色想法；缺少时给出提示", aliases=("思考",), more=(
            ("think 内容", "有角色想法时先发想法，再发答案"),)),
        _cmd("imagine", "imagine 画面描述", "用 SuperGrok 每周额度为描述生图", aliases=("生图",)),
        _cmd("群档案", "群档案", "查看从近日摘要和 /记住 抽的本群口头档案", aliases=("口头档案", "roster"), group_only=True),
        _cmd("ttsmode", "ttsmode", "查看当前语音引擎", more=(
            ("ttsmode edge", "切换到 Edge TTS"), ("ttsmode gptsovits", "切换到 GPT-SoVITS"))),
        _cmd("botbackup", "botbackup", "在本机备份数据库，不含图片", aliases=("备份库", "备份数据"),
             role="ai_memory", access="handler_admin"),
        _cmd("debug", "debug", "查看自己的调试模式", aliases=("调试",), role="ai_memory", access="system_admin", more=(
            ("debug 开", "开启全插件自动执行报告，成功失败均记录；开关重启后关闭"),
            ("debug 关", "关闭自动报告，保留日志回查"),
            ("debug 最近", "查看自己的最近一次插件调用"),
            ("debug 记录编号", "查看自己的指定调用；日志最多保留七天"),
            ("debug 后台 [插件或任务名]", "私聊查看后台任务日志"))),
        _cmd("clrm", "clrm QQ号 [群号]", "清除指定成员的长期记忆；私聊必须提供群号", role="ai_memory", more=(
            ("clrm ctx [群号]", "只清空群近期聊天上下文；私聊必须提供群号"),
            ("clrm memes [群号]", "只清空本群高频梗旁听标签；私聊必须提供群号"),
            ("clrm diary [群号]", "只清空本群过期旁听折成的近日摘要；私聊必须提供群号"),
            ("clrm group [群号]", "清除全群成员长期记忆、近期上下文、高频梗和近日摘要；私聊必须提供群号"))),
        _cmd("人设 切换", "人设 切换 名称", "切换人设；群聊只改本群，私聊改全局", role="ai_memory"),
        _cmd("人设 全局", "人设 全局 名称", "切换全局默认人设；已单独指定的群不受影响", role="ai_memory"),
        _cmd("人设 本群", "人设 本群 名称", "只给当前群指定人设", role="ai_memory", group_only=True, more=(
            ("人设 本群 清除", "去掉本群覆盖，改回跟随全局"),
        )),
        _cmd("人设 群号", "人设 群号 名称", "私聊给指定群切换人设", role="ai_memory", access="private", more=(
            ("人设 群号 清除", "私聊让指定群改回跟随全局"),
        )),
        _cmd("表情", "表情", "查看引用图或最近发出表情包的标注", role="ai_memory"),
        _cmd("表情看", "表情看", "查看引用图或最近发出表情包的标注", role="ai_memory"),
        _cmd("表情改", "表情改 短名/画面/文字/场景/标签 …", "修改引用图或最近发出表情包的标注", role="ai_memory"),
        _cmd("改标", "改标 短名/画面/文字/场景/标签 …", "修改引用图或最近发出表情包的标注", role="ai_memory"),
        _cmd("表情禁用", "表情禁用", "禁止再发出这张表情包", role="ai_memory"),
        _cmd("表情启用", "表情启用", "恢复发出这张表情包", role="ai_memory"),
        _cmd("表情用量", "表情用量", "查看表情包使用统计", role="ai_memory"),
    ), ("私聊直接说话、群里 @机器人：自然对话；附图可识别图片。",),
       terms=("ai", "聊天", "语音", "记忆", "人设", "档案", "AI 聊天、语音与记忆", "自然对话、识图与语音", "AI 记忆与人设", "AI 自然对话、图片识别与菜单", "自然对话与识图"),
       command_notes=(
           ("聊天模型", "模型命令（如 /grok、/gemini）只使用本条文字和直接附图，不读写普通聊天记忆。"),
           ("人设 切换", "人设正文在 personas/ 目录，各写各的；切换不自动清记忆。"),
           ("clrm", "群聊被动学习短句高频梗，仅在 @/对话时注入一行旁听标签（本群高频梗：…），绝不自动插嘴；/clrm memes 可清空。"),
           ("clrm", "超过一小时的旁听会折成近日摘要再注入；/clrm diary 可清空。本群 /记住 的条目会在相关提问时注入。"),
           ("群档案", "自然对话还会注入极短【本群口头档案】（谁常说什么）；/群档案 可查看，关：GROUP_ROSTER_INJECT=False。"),
           ("表情改", "表情包标错时引用那张图，用 /表情改 改短名、画面、文字、场景或标签；/表情禁用 后不会再发出。本机打开 /sticker-audit/ 可筛待补标、改标、再标一次或一次补最多 5 张。"),
           ("think", "/think 直接显示最终回答里标记的角色台词，不加「想：」前缀。模型内部推理不会发到 QQ。"),
       )),
    PluginHelp("private_bookmarks", "私聊收藏", (
        _cmd("收", "收 [文字或链接]", "保存明确选中的文字、链接和图片", aliases=("收藏",), access="private_owner",
             more=(("收 [备注]", "引用要留的消息后使用，可用备注检索图片"),)),
        _cmd("找", "找 [关键词]", "查看最近收藏或按关键词查询。唯一结果直接发回", aliases=("找收藏",), access="private_owner",
             more=(("找 #编号", "按编号取回文字和原图"),)),
    ), notes=("只响应唯一的 AI 记忆维护者发来的私聊命令。", "图片原始字节保存在本机，查询不用模型。"),
       terms=("收藏", "私聊", "稍后看", "私聊收藏箱")),
    PluginHelp("image_store", "图片管理", (
        _cmd("save", "save 关键词 [图片]", "存图并识别文字；也可引用图片；多关键词用空格或逗号隔开", aliases=("存", "s")),
        _cmd("l", "l 关键词 [-me]", "按关键词和 OCR 检索；每个词都要原样出现；-me 或“我的”只看自己存的", aliases=("搜", "搜索", "查找", "list")),
        _cmd("f", "f 关键词 [-me]", "模糊检索：字按顺序出现、或只错一两个字也算；-me 或“我的”只看自己存的", aliases=("模糊", "模糊搜索")),
        _cmd("r", "r [关键词]", "不带词就在当前图库随机发一张；带词则在精确命中的图里随机发", aliases=("随机", "random")),
        _cmd("get", "get 编号", "取出指定图片，编号来自 /l 结果", aliases=("取", "g")),
        _cmd("del", "del 编号", "删除当前群或私聊图库中的指定图片", aliases=("删", "删除")),
        _cmd("搜图", "搜图 描述 [-me]", "检索关键词、OCR、已有画面描述和标签；配置向量模型后还做相似检索", aliases=("语义搜索", "imgsearch")),
        _cmd("配字", "配字 文字 [图片] [选项]", "图片加字，可引用图片；-top/-bottom/-center 位置，-s60 字号，-黑/-白 颜色。文字以模板英文名开头时请用 /配字", aliases=("加字", "meme", "caption")),
        _cmd("图片索引", "图片索引", "查看当前图库描述索引统计", aliases=("索引图片", "indeximg"), more=(
            ("图片索引 编号", "为一张图片生成 AI 描述和标签"),
            ("图片索引 编号1 编号2 ...", "批量生成描述，一次最多 20 张；已有描述的图片跳过"),
            ("图片索引 最近N", "为最近 N 张未索引图片生成描述，一次最多 20 张"))),
        _cmd("向量索引", "向量索引", "查看当前图库向量统计与配置状态", aliases=("vectorindex",), more=(
            ("向量索引 编号", "为已有描述的图片补建向量"),
            ("向量索引 编号1 编号2 ...", "批量补建向量，一次最多 20 张，需已有描述或标签"),
            ("向量索引 最近N", "为最近 N 张有描述但缺少当前模型向量的图片补建向量，一次最多 20 张"),
            ("向量索引 重建", "只重建本地 Vamana 图，不调用向量模型"))),
    ), notes=("图库按群/私聊隔离；描述和向量索引需对应模型，配字在本地处理。",
              "单字母命令 /s、/l、/r、/g、/f 后面紧接英文或数字时不拦截，避免盖住 /gif变速、/rua、/forget 等更长指令；请写成 /g 编号、/l 关键词。",),
       terms=("图片", "图库", "image", "图片图库、搜索与配字", "图库与配字")),
    PluginHelp("anime_trace", "动漫角色识别", (
        _cmd("识别角色", "识别角色 [gal|动漫] [图片]", "识别图片角色；可附图、引用图片或随后补图"),
    ), notes=("调用 AnimeTrace 网络接口；默认动漫模型，gal 切换 Galgame 模型。",),
       terms=("animetrace", "anime", "角色", "动漫与 Galgame 角色识别", "角色识别"), external=True),
    PluginHelp("pic_search", "图片搜源", (
        _cmd("搜源", "搜源 [图片]", "联网查图片出处，可附图、引用图片或随后补图", more=(
            ("搜源 -h", "查看搜索引擎、参数和缓存清理帮助"),)),
    ), notes=("需配置 SAUCENAO_API_KEY；未配置时只回复设置提示。",
              "网络搜源使用 /搜源，本地图库继续使用 /搜图。"),
       terms=("YetAnotherPicSearch", "yaps", "搜源", "网络图片出处搜索"), external=True),
    PluginHelp("bilibili_shot", "B站截图搜视频", (
        _cmd("搜B站", "搜B站 [图片]", "从播放器截图找原视频；可附图或引用截图", aliases=("原视频", "截图搜b站")),
    ), notes=("只在发送命令时运行，不会旁听普通群图。",
              "先读画面里的 BV/标题/UP/弹幕，再搜索 B 站；番剧画面会走 trace.moe。"),
       terms=("截图", "原视频", "b站截图", "B站截图搜原视频", "截图搜B站")),
    PluginHelp("wordcloud", "群聊词云", (
        _cmd("词云", "词云 [今日|昨日|本周|上周|本月|上月|年度|历史]", "从接入后记录的消息生成词云", group_only=True, more=(
            ("今日词云", "生成本群今日词云"), ("我的今日词云", "生成自己的今日词云"),
            ("历史词云 2026-01-01", "查某一天，也可以用 ~ 分隔起止时间"))),
        _cmd("设置词云形状", "设置词云形状 [图片]", "设置本群词云的轮廓图片", group_only=True, role="GROUP_ADMIN"),
        _cmd("删除词云形状", "删除词云形状", "恢复本群词云默认轮廓", group_only=True, role="GROUP_ADMIN"),
        _cmd("词云定时发送", "词云定时发送 --action 开启 每日 23:00", "设置定时词云，支持每日/每周/每月/每年", group_only=True, role="GROUP_ADMIN", more=(
            ("开启词云每日定时发送 23:00", "开启每日词云推送，时间为北京时间"),
            ("关闭词云每日定时发送", "关闭每日词云推送"),
            ("词云每日定时发送状态", "查看每日词云推送设置"))),
    ), events=("自动记录收到的消息；设置定时任务后自动生成并发送词云。",),
       notes=("新数据库从接入后积累消息，不自动导入旧监控台历史。",
              "轮廓和定时管理使用上游的群管理员/群主或 SUPERUSERS 权限；本群禁用或安静时跳过定时推送。"),
       terms=("词云", "wordcloud", "群聊词云与定时词云"), external=True),
    PluginHelp("memes", "表情包制作", (
        _cmd("meme.list", "meme.list [页码]", "分页查看当前会话可用的英文模板名和中文关键词", more=(
            ("meme 英文模板名 [@某人或图片] [文字]", "用指定模板制作，例如 /meme roll @某人，单图可省略目标用自己头像"),)),
        _cmd("meme.random", "meme.random [@某人或图片] [文字]", "按输入随机制作并显示模板名和别名，无参数默认用自己的头像"),
        _cmd("meme.info", "meme.info 模板名", "查看参数和预览，例如 /meme.preview roll", aliases=("meme.preview",)),
        _cmd("meme.search", "meme.search 关键词", "按英文名、中文关键词或标签查找模板"),
        _cmd("表情包制作", "表情包制作", "列出可用表情模板", aliases=("表情列表", "表情包列表", "头像表情包", "文字表情包")),
        _cmd("表情详情", "表情详情 关键词", "查看一个模板的参数与预览", aliases=("表情帮助", "表情示例")),
        _cmd("表情搜索", "表情搜索 关键词", "查找相关模板", aliases=("表情查找", "表情查询")),
        _cmd("随机表情", "随机表情 [图片或文字]", "随机选择匹配输入的模板"),
        _cmd("禁用表情", "禁用表情 关键词", "在当前会话禁用模板", role="GROUP_ADMIN", access="session_edit"),
        _cmd("启用表情", "启用表情 关键词", "在当前会话启用模板", role="GROUP_ADMIN", access="session_edit"),
        _cmd("全局禁用表情", "全局禁用表情 关键词", "将模板切换为全局限制模式", role="SUPERUSERS"),
        _cmd("全局启用表情", "全局启用表情 关键词", "将模板切换为全局开放模式", role="SUPERUSERS"),
        _cmd("图片操作", "图片操作", "查看翻转、裁剪、拼接和 GIF 等图片工具", aliases=("图片工具",)),
        _cmd("表情调用统计", "表情调用统计 [表情名]", "查看模板使用统计", aliases=("表情使用统计",)),
    ), events=("/模板关键词 图片或文字：制作表情；例如 /摸 自己，具体参数看 /表情详情。",),
       notes=("模板命令统一要求 / 前缀；列表随已安装的 meme-generator 模板变化。",
              "戳一戳和普通 AI 聊天可用当前发送者头像做互动表情，分别按会话和用户冷却 30 秒。",
              "私聊可管理自己的模板，群内开关需群管理员、群主或 SUPERUSERS。全局模板开关仅 SUPERUSERS。"),
       terms=("表情", "memes", "梗图", "表情包制作与图片工具", "表情制作"), external=True),
    PluginHelp("emojimix", "Emoji 合成", (
        _cmd("emojimix", "emojimix emoji1 emoji2", "合成两个 emoji，例如 /emojimix 😎 😁", aliases=("emoji合成", "合成emoji")),
    ), events=("直接发送 😎+😁 也可合成；同样检查 emojimix 白名单。",),
       notes=("部分组合没有现成图片；本群禁用或安静时不响应。",),
       terms=("emoji", "合成", "emojimix", "两个 emoji 合成图片"), external=True),
    PluginHelp("fortune", "今日运势", (
        _cmd("今日运势", "今日运势", "按本群主题抽今日运势图", aliases=("抽签", "运势"), group_only=True, more=(
            ("今日运势 帮助", "查看抽签帮助"),)),
        _cmd("主题列表", "主题列表", "查看已启用的抽签主题", group_only=True, public=True, plain=True),
        _cmd("查看主题", "查看主题", "查看本群当前抽签主题", aliases=("查看抽签主题",), group_only=True, plain=True),
        _cmd("设置主题签", "设置原神签", "将原神替换为目标主题，设置本群默认主题", group_only=True, role="GROUP_ADMIN", plain=True),
        _cmd("重置主题", "重置主题", "本群抽签主题改回随机", aliases=("重置抽签主题",), group_only=True, role="GROUP_ADMIN", plain=True),
    ), events=("原神抽签 / pcr抽签 等：指定主题抽签（无斜杠）",),
       notes=("每人每群每天一次；主题图在 data/fortune；不使用 htmlrender。",),
       terms=("运势", "抽签", "fortune", "今日运势抽签"), group_only_events=True, external=True),
    PluginHelp("who_at_me", "谁艾特我", (
        _cmd("谁艾特我", "谁艾特我", "合并转发查看近期谁 @ / 回复过你", aliases=("谁@我",), public=True, plain=True),
        _cmd("清除数据库", "清除数据库", "清除自己的被艾特记录", aliases=("clear_db", "db_clear", "已阅")),
        _cmd("清除全部数据库", "清除全部数据库", "清空全部被艾特记录", aliases=("clear_all", "db_clear --purge"), role="SUPERUSERS"),
    ), events=("自动旁听群内 @ 与回复；本群关闭 who_at_me 时不写库。",),
       notes=("需要协议端支持合并转发；默认保留约 3 天。",),
       terms=("谁艾特我", "谁@我", "who_at_me"), external=True),
    PluginHelp("antirecall", "群聊防撤回", (
        _cmd("group switch", "group switch 开|关 antirecall [群号]", "开启/关闭防撤回（私聊须带群号）", role="group_settings", more=(
            ("group switch 列表 [群号]", "查看目标群插件开关与 antirecall 状态"),)),
        _cmd("开启本群防撤回", "开启本群防撤回", "本群开启防撤回", aliases=("enable here",), group_only=True,
             role="group_settings", access="plugin_admin"),
        _cmd("关闭本群防撤回", "关闭本群防撤回", "本群关闭防撤回", aliases=("disable here",), group_only=True,
             role="group_settings", access="plugin_admin"),
        _cmd("防撤回菜单", "防撤回菜单", "查看上游菜单，群内需先启用防撤回", aliases=("防撤回管理", "antirecall menu")),
    ), events=("仅已开启的群会复读撤回内容；新群默认关闭。",),
       notes=("默认关闭，撤回内容仅发回原群。开关需要项目的 group_settings 角色，QQ 群主或群管身份本身不授予此权限。",),
       command_notes=(("group switch", "私聊操作时请带上目标群号。"),),
       terms=("防撤回", "antirecall", "防撤回（默认全关）"), external=True),
    PluginHelp("follow_withdraw", "跟随撤回", (
        _cmd("清除消息记录", "清除消息记录", "清空本插件记录的消息 ID", role="SUPERUSERS"),
    ), events=("用户撤回命令消息时，Bot 跟随撤回自己的回复。",),
       notes=("默认常开；按群关闭用 /group switch 关 follow_withdraw。",
              "多条回复按 FOLLOW_WITHDRAW_INTERVAL 间隔撤回。"),
       terms=("跟随撤回", "follow_withdraw", "follow-withdraw"), external=True),
    PluginHelp("tarot", "塔罗牌占卜", (
        _cmd("占卜", "占卜", "随机选取牌阵进行占卜", more=(
            ("占卜 帮助", "查看塔罗牌用法"),)),
        _cmd("塔罗牌", "塔罗牌", "得到单张塔罗牌回应", more=(
            ("塔罗牌 帮助", "查看塔罗牌用法"),)),
        _cmd("开启群聊转发", "开启群聊转发", "开启占卜群聊转发模式", aliases=("启用群聊转发",), role="SUPERUSERS", plain=True, group_only=True),
        _cmd("关闭群聊转发", "关闭群聊转发", "关闭占卜群聊转发模式", aliases=("禁用群聊转发",), role="SUPERUSERS", plain=True, group_only=True),
    ), notes=("默认常开；资源目录 data/tarot；未部署本地主题图时会尝试在线缓存官方主题。",),
       terms=("塔罗", "占卜", "tarot", "塔罗牌"), external=True),
    PluginHelp("flo_luck", "今日人品", (
        _cmd("jrrp", "jrrp", "查看今日幸运值（0–100）", more=(
            ("jrrp.help", "查看人品命令帮助"),)),
        _cmd("jrrp.today", "jrrp.today", "查看今日全员平均幸运值"),
        _cmd("jrrp.week", "jrrp.week", "查看本周个人平均幸运值"),
        _cmd("jrrp.month", "jrrp.month", "查看本月个人平均幸运值"),
        _cmd("jrrp.year", "jrrp.year", "查看今年个人平均幸运值"),
        _cmd("jrrp.all", "jrrp.all", "查看全部记录的平均幸运值"),
        _cmd("jrrp.rank", "jrrp.rank", "查看自己今日幸运值排行"),
        _cmd("jrrp.add", "jrrp.add QQ号 [-g 问候] [-b 下限] [-t 上限]", "将用户加入特殊列表", role="SUPERUSERS"),
        _cmd("jrrp.del", "jrrp.del 条目ID", "从特殊列表移除", role="SUPERUSERS"),
        _cmd("jrrp.check", "jrrp.check", "查看特殊列表", role="SUPERUSERS"),
    ), notes=("默认常开；与 fortune 抽签图独立；数据经 localstore 存项目目录。",),
       terms=("人品", "jrrp", "幸运值", "flo_luck", "今日人品 (jrrp)"), external=True),
    PluginHelp("nbnhhsh", "缩写翻译", (
        _cmd("nbnhhsh", "nbnhhsh 缩写", "翻译拼音首字母缩写", aliases=("好好说话", "hhsh", "缩写"), more=(
            ("nbnhhsh help", "查看缩写命令帮助"),)),
        _cmd("nbnhhsh submit", "nbnhhsh submit 缩写 释义", "提交缩写释义（需审核）", aliases=("提交",)),
    ), notes=("只响应 /nbnhhsh、/好好说话、/hhsh、/缩写；「xx是啥」这类普通句子不再查询。",
              "结果默认出图防风控。",),
       terms=("缩写", "好好说话", "nbnhhsh", "hhsh", "能不能好好说话（缩写翻译）"), external=True),
    PluginHelp("boardgame", "棋类游戏", (
        _cmd("boardgame", "boardgame [-r 规则] [--white]", "先 @机器人 再发起棋局。规则 gomoku/go/othello，--white 后手", group_only=True),
        _cmd("落子", "落子 坐标", "棋局中发送 /落子 A1 或 落子 A1", group_only=True),
        _cmd("显示棋盘", "显示棋盘", "显示当前棋局", aliases=("显示棋局", "查看棋盘", "查看棋局"), group_only=True),
        _cmd("悔棋", "悔棋", "撤销上一手", group_only=True),
        _cmd("跳过", "跳过", "跳过回合（仅黑白棋）", aliases=("跳过回合",), group_only=True),
        _cmd("结束下棋", "结束下棋", "结束当前棋局", aliases=("结束游戏", "结束象棋"), group_only=True),
        _cmd("重载棋局", "重载棋局 [-r 规则]", "恢复中断的棋局", aliases=("恢复棋局",), group_only=True),
    ), events=("@机器人 +「五子棋」「围棋」「黑白棋」也可开局（可带先手/后手）。",
               "超时或结束后可用「重载五子棋棋局」等恢复。普通聊天提到棋名不会开局。"),
       notes=("默认常开；需 @机器人 发起；依赖 htmlrender/Playwright 出图；一群同时一局。",),
       terms=("五子棋", "围棋", "黑白棋", "棋", "boardgame"), external=True),
    PluginHelp("multincm", "网易云点歌", (
        _cmd("点歌", "点歌 关键词或ID", "搜索并点播网易云歌曲", aliases=("网易云", "wyy", "网易点歌", "wydg", "wysong")),
        _cmd("网易声音", "网易声音 名称或ID", "搜索声音/节目", aliases=("wysy", "wyprog")),
        _cmd("网易电台", "网易电台 名称或ID", "搜索电台", aliases=("wydt", "wydj")),
        _cmd("网易歌单", "网易歌单 名称或ID", "搜索歌单", aliases=("wygd", "wypli")),
        _cmd("网易专辑", "网易专辑 名称或ID", "搜索专辑", aliases=("wyzj", "wyal")),
        _cmd("解析", "解析", "解析回复的音乐卡片或链接", aliases=("resolve", "parse")),
        _cmd("直链", "直链", "获取下载直链", aliases=("direct",)),
        _cmd("上传", "上传", "下载并上传到群文件", aliases=("upload",)),
        _cmd("歌词", "歌词", "以图片发送歌词", aliases=("lrc", "lyric", "lyrics")),
    ), notes=("默认常开；默认卡片+语音；游客登录；列表图复用 htmlrender；语音需 ffmpeg+silk。",),
       terms=("点歌", "网易云", "wyy", "multincm", "歌词", "网易云多选点歌"), external=True),
    PluginHelp("fabing", "发病语录", (
        _cmd("发病", "发病 @某人", "随机发病语录，把对方昵称嵌进夸张舔狗文案；引用回复", aliases=("发电", "发癫"), more=(
            ("发病 名字", "不 @ 也可直接写名字；都没有会追问对象"),)),
    ), notes=("社区包 nonebot-plugin-random-stereotypes；冷却约 60s；有 memes 时可附带表情包。",),
       terms=("发病", "发电", "发癫", "fabing", "stereotypes"), external=True),
    PluginHelp("what2eat", "饮食推荐", (
        _cmd("今天吃什么", "今天吃什么", "随机推荐吃什么（自然语言）", plain=True, more=(
            ("中午吃啥", "同时段询问示例"),
            ("今晚吃什么", "同时段询问示例"),
            ("今天吃什么帮助", "查看本插件帮助"),)),
        _cmd("今天喝什么", "今天喝什么", "随机推荐喝什么（自然语言）", plain=True, more=(
            ("晚上喝啥", "同时段询问示例"),)),
        _cmd("添加", "添加 菜名", "添加菜品到本群特色菜单（可附图）", role="GROUP_ADMIN", group_only=True),
        _cmd("移除", "移除 菜名", "从本群菜单移除菜品", role="GROUP_ADMIN", group_only=True),
        _cmd("加菜", "加菜 菜名", "添加菜品到全局基础菜单（可附图）", role="SUPERUSERS"),
        _cmd("群菜单", "群菜单", "查看本群特色菜单", aliases=("查看菜单",), group_only=True),
        _cmd("基础菜单", "基础菜单", "查看全局基础菜单", group_only=True),
        _cmd("开启小助手", "开启小助手", "开启本群吃饭小助手定时问候", aliases=("启用小助手",), role="GROUP_ADMIN", group_only=True),
        _cmd("关闭小助手", "关闭小助手", "关闭本群吃饭小助手", aliases=("禁用小助手",), role="GROUP_ADMIN", group_only=True),
        _cmd("添加问候", "添加问候 [时段 问候语]", "添加小助手问候语（早餐/午餐/摸鱼/晚餐/夜宵）", aliases=("添加问候语",), role="GROUP_ADMIN"),
        _cmd("删除问候", "删除问候 [时段]", "删除小助手问候语", aliases=("删除问候语", "移除问候", "移除问候语"), role="GROUP_ADMIN"),
    ), events=("自然语言：今天/早上/中午/晚上/夜宵 + 吃/喝 + 什么/啥/点啥",
               "时段询问次数上限默认 5，每日 6/11/17/22 点刷新；与吃喝共用"),
       notes=("默认常开，资源目录 data/what2eat。小助手默认关闭，由群管开启后才会定时推送。",),
       command_notes=(("群菜单", "在群里发送 /群菜单 或 /查看菜单。/菜单 是 /help 的别名。"),),
       terms=("吃什么", "喝什么", "今天吃", "菜单", "what2eat", "今天吃/喝什么", "今天吃什么"), external=True),
    PluginHelp("comment_analysis", "B站评论分析", (
        _cmd("b站分析", "b站分析 BV号或视频链接 [--no-ai]", "抓取热评、评论与弹幕词云，再做 AI 讨论分析；--no-ai 跳过模型", aliases=("B站分析", "bili分析", "bili-analysis"),
             more=(("b站分析 [--no-ai]", "引用 B站视频消息后分析；支持 QQ 分享卡片"),)),
        _cmd("b站热评", "b站热评 [BV号或视频链接]", "只查热评，也可引用视频消息；不生成词云或调用模型", aliases=("B站热评", "bili热评")),
    ), notes=("裸链接继续使用原 B站解析；本插件不自动下载视频。",
              "AI 复用现有模型配置，分析基于有限样本；接口或模型失败时分别提示。"),
       terms=("b站分析", "热评", "评论分析", "comment-analysis", "B站热评、双词云与 AI 讨论分析"), external=True),
    PluginHelp("elf_rss", "RSS 订阅", (
        _cmd("add", "add 名称 RSS地址", "添加订阅；群内同时 @机器人", aliases=("添加订阅", "sub"), role="GROUP_ADMIN"),
        _cmd("show", "show [名称]", "查看当前会话的订阅", aliases=("查看订阅",), role="GROUP_ADMIN"),
        _cmd("deldy", "deldy 名称", "取消当前会话的订阅", aliases=("drop", "unsub", "删除订阅"), role="GROUP_ADMIN"),
        _cmd("change", "change 名称 参数=值", "修改订阅，例如 time=10 调整轮询间隔", aliases=("修改订阅", "modify"), role="GROUP_ADMIN"),
        _cmd("show_all", "show_all [关键词]", "群内只查本群订阅，超级用户私聊可查全部", aliases=("showall", "select_all", "selectall", "所有订阅"), role="GROUP_ADMIN"),
        _cmd("rsshub_add", "rsshub_add", "从 RSSHub 路由菜单添加订阅，需要服务提供路由 API", role="GROUP_ADMIN"),
        _cmd("add_cookies", "add_cookies 名称 Cookie", "仅限超级用户私聊配置，不要在群内填写",
             aliases=("添加cookies",), role="SUPERUSERS", access="private"),
        _cmd("upload_file", "upload_file 磁力或.torrent链接", "通过 qBittorrent 下载并上传群文件，需要另配下载器", aliases=("uploadfile",), group_only=True),
    ), events=("订阅更新后自动推送；本群禁用 elf_rss 或开启安静模式时跳过群推送。",),
       notes=("群内命令需要 @机器人；订阅管理需要群管理员/群主或 SUPERUSERS。",
              "默认 RSSHub 地址 http://127.0.0.1:1200；完整 RSS/Atom 地址也可直接订阅。",
              "首次安装不自动创建任何订阅。"), terms=("rss", "ELF_RSS", "订阅", "RSS 订阅与更新推送"), external=True),
    PluginHelp("pixiv_parser", "Pixiv 作品解析", (
        _cmd("pixivai", "pixivai 描述", "按自然语言搜索公开插画", aliases=("pixiv", "p站搜"), more=(
            ("pixivai [图片]", "附图或引用图片，反查原作；页面截图会再读编号/标题"),
            ("pixivai 序号或作品ID", "从自己的 3 分钟搜索清单中选作品并发送图片"),)),
        _cmd("pixivtag", "pixivtag 标签", "直接搜索标签，不调用模型", aliases=("p站标签",)),
    ), ("发送 Pixiv 作品链接：自动解析信息与图片，无需 @。",
        "私聊直接说或群里 @机器人，明确提到 Pixiv/P站并提出搜索需求：自然语言检索。"),
       notes=("只处理公开普通作品。",),
       terms=("pixiv", "p站", "插画", "Pixiv 插画搜索与链接解析", "Pixiv 链接解析"),
       command_notes=(("pixivai", "纯数字消息不用于 Pixiv 选号，须加 /pixivai。"),)),
    PluginHelp("twitter_monitor", "X 动态订阅", (
        _cmd("twitter digest", "twitter digest 开|关|状态 [群号]", "设置本群订阅摘要；默认合并 60 秒内同一博主的最多 8 条更新", role="subscriptions"),
        _cmd("推特列表", "推特列表 [昵称或@账号名]", "查看博主订阅或详情。普通用户只显示本群状态", aliases=("xlist", "推特")),
        _cmd("twitter sub", "twitter sub @账号名 [群号]", "直接订阅账号；群聊默认当前群，私聊必须带群号", role="subscriptions", more=(
            ("twitter sub 昵称 [群号]", "搜索候选及粉丝数、简介等；选好后再用 @账号名确认"),)),
        _cmd("twitter unsub", "twitter unsub 昵称或@账号名 [群号]", "取消目标群的订阅；私聊必须带群号", role="subscriptions"),
        _cmd("twitter test", "twitter test 博主名 [群号]", "按昵称或@账号名抓取最新推文并实际发到群；私聊必须带群号", role="subscriptions"),
    ), ("后台监控订阅账号，只自动推送带图片的新推文；首次订阅只记录基线。",),
       ("有 @ 是账号名，无 @ 是昵称；链接可直接定位账号。昵称搜索不自动订阅；重名时用 @账号名。",), ("twitter", "x", "推特", "订阅", "X（推特）订阅与用户搜索", "X 订阅", "X 订阅管理")),
    PluginHelp("bilibili_monitor", "B站动态订阅", (
        _cmd("bili digest", "bili digest 开|关|状态 [群号]", "设置本群订阅摘要；默认合并 60 秒内同一 UP主的最多 8 条更新", role="subscriptions"),
        _cmd("b站列表", "b站列表 [UID或UP主名]", "查看 UP主订阅或详情。普通用户只显示本群状态", aliases=("B站列表", "bili列表", "blist")),
        _cmd("b站测试", "b站测试 UID或UP主名 [群号]", "在本群发送已订阅 UP主的最新动态。跨群和私聊指定群需要订阅管理权限", aliases=("B站测试", "bili测试", "btest")),
        _cmd("bili sub", "bili sub UID或UP主名 [群号]", "订阅 UP主；私聊必须带群号", role="subscriptions"),
        _cmd("bili unsub", "bili unsub UID或UP主名 [群号]", "取消目标群的 UP主订阅；私聊必须带群号", role="subscriptions"),
    ), ("后台监控视频、图文等新动态并推送；首次订阅只记录基线。",),
       ("列表和本群测试是普通白名单命令。订阅、取消和跨群测试需要 subscriptions 角色。",), ("bili", "b站", "订阅", "B站 UP主动态订阅", "B站订阅", "B站订阅管理")),
    PluginHelp("steam_monitor", "Steam 游戏监控", (
        _cmd("steamcheck", "steamcheck", "查询本群绑定成员正在玩的游戏与已观测时长", aliases=("群友在玩什么", "steam群状态")),
        _cmd("steambind", "steambind SteamID", "绑定到当前群/私聊接收游戏状态通知", aliases=("steam绑定",)),
        _cmd("steaminfo", "steaminfo [SteamID]", "查询公开资料卡；不带参数使用自己的绑定", aliases=("steam信息",)),
        _cmd("steamunbind", "steamunbind", "解除自己的绑定", aliases=("steam解绑",)),
        _cmd("steamtest", "steamtest [SteamID]", "在当前会话预览通知卡，不改变监控状态或额外推送", aliases=("steam测试",)),
        _cmd("steam library", "steam library 开|关|状态 [群号]", "管理游戏库新增播报；群里默认本群，私聊必须填写群号", role="subscriptions"),
    ), ("群聊精确发送‘群友在玩什么’也可查询，沿用 Steam 白名单与本群开关。",
        "绑定后自动推送进入/退出游戏及本次时长；退出默认连续确认两次。",
        "按群开启入库播报后，默认每小时检查游戏库新增；首次只建立基线。"),
       ("SteamID 支持 17 位 ID、数字好友代码、自定义网址名、STEAM_0:…、[U:1:…]、个人主页链接。",
        "同账号同群通知去重；静音或解绑时跳过通知，不补发积压。"), ("steam", "游戏", "Steam 账号与游戏状态", "Steam 游戏库播报管理")),
    PluginHelp("reminders", "定时提醒", (
        _cmd("提醒", "提醒 时间 内容", "创建提醒，如 明天9点 开会、30分钟后 收菜、每周四20点 看更新", aliases=("remind", "定时提醒", "闹钟")),
        _cmd("我的提醒", "我的提醒", "查看自己在本群或当前私聊设置的提醒", aliases=("提醒列表", "myreminders")),
        _cmd("取消提醒", "取消提醒 编号", "删除自己的提醒，可复制 /我的提醒 中的 #编号", aliases=("删除提醒", "cancelremind")),
    ), ("私聊直接说或群里 @机器人说“30分钟后提醒我收菜”“每周四20点提醒我看更新”：自动创建。",),
       ("支持相对时间、明天下午三点半、14:30、下周、每天、每周和月日；安静模式不拦提醒，本群禁用则跳过。",), ("提醒", "闹钟", "定时与周期提醒")),
    PluginHelp("group_knowledge", "聊天知识库", (
        _cmd("记住", "记住 内容 [#标签1 #标签2]", "保存当前会话的知识", aliases=("remember", "记下")),
        _cmd("忘记", "忘记 编号", "删除当前会话的一条知识，可复制 /群记忆 中的 #编号", aliases=("forget", "删除知识")),
        _cmd("群记忆", "群记忆 [页码] [关键词] [#标签]", "分页查看，支持关键词和标签筛选；数字关键词前加页码", aliases=("知识库", "knowledge", "记忆列表")),
        _cmd("查", "查 关键词 [#标签]", "查询知识库", aliases=("searchk", "查知识", "问知识")),
    ), ("私聊直接说或群里 @机器人说“记住，内容 #标签”：显式保存知识。",),
       ("每群独立，私聊按用户隔离；命令获准用户可删除当前会话条目，不限创建者。",), ("知识", "知识库", "群聊与私聊知识库")),
    PluginHelp("chat_summary", "群聊总结", (
        _cmd("总结", "总结", "总结当前群近期文字聊天", aliases=("summary", "群聊总结", "说什么", "聊什么"), group_only=True),
    ), ("群里说“他们在聊什么”“大家在说些什么”等：自动总结，无需 @。",),
       ("只缓存文字，重启清空；群设置和安静模式可暂停响应。",), ("总结", "聊天总结"), True),
    PluginHelp("morning_news", "每日早报", (
        _cmd("早报", "早报 [主题]", "用网页搜索整理一份中文新闻简报", aliases=("今日新闻", "morning")),
        _cmd("早报推送", "早报推送", "查看本群定时早报", role="group_settings", more=(
            ("早报推送 开 [HH:MM] [主题] [群号]", "首次默认每天 08:00，重新开启时沿用上次时间和主题。私聊须带群号"),
            ("早报推送 关 [群号]", "关闭本群定时早报"),
            ("早报推送 状态 [群号]", "查看指定群的定时早报"))),
    ), notes=("命令随时可查，同一群/私聊默认 60 秒冷却。Grok 优先联网写早报，失败后按聊天模型顺序回退。定时推送默认关，需 group_settings 角色按群开启。安静或本群禁用时跳过当日，不补发。",),
       terms=("早报", "新闻", "今日早报", "定时早报")),
    PluginHelp("weather", "天气查询", (
        _cmd("天气", "天气 [城市]", "查实时天气；不写城市时用本会话上次查过的地方", aliases=("weather", "今日天气", "查天气")),
    ), notes=("需要显式命令，不会把群里随口说的「上海天气」抢走。数据来自 wttr.in，不另配天气密钥。同一会话默认 30 秒冷却。",),
       terms=("天气", "气温")),
    PluginHelp("oil_price", "油价查询", (
        _cmd("油价", "油价 [地区]", "查当地汽油柴油价格；不写地区时用本会话上次查过的地方", aliases=("oil", "今日油价", "汽油"), more=(
            ("油价 上海", "查上海油价"),
            ("油价 广东", "查广东油价"))),
    ), notes=("需要显式命令，不自动推送。数据来自 60s 油价接口，失败时用备用源。同一会话默认 15 秒冷却。",),
       terms=("油价", "汽油", "柴油", "今日油价")),
    PluginHelp("gold_price", "金价查询", (
        _cmd("金价", "金价 [行情|金店|银行|回收]", "看黄金实时行情；也可查金店、银行金条或回收价", aliases=("gold", "今日金价", "查金价"), more=(
            ("金价 金店", "看各大金店今日金价"),
            ("金价 银行", "看银行金条今日金价"))),
    ), notes=("需要显式命令，不自动推送。数据来自 60s 金价接口，行情失败时用备用源。同一会话默认 15 秒冷却。",),
       terms=("金价", "黄金", "金店", "今日金价")),
    PluginHelp("traffic_limit", "北京限行查询", (
        _cmd("限行", "限行 [明天|本周|尾号]", "看北京今日尾号限行；也可查明天、本周或某个尾号", aliases=("尾号", "限号", "xianxing"), more=(
            ("限行 明天", "看明天限行尾号"),
            ("限行 本周", "看本周一到周日是否限行"),
            ("限行 3", "看尾号 3 这周哪天限行"))),
    ), notes=("需要显式命令，不自动推送。按本地轮换表计算，不联网。放假安排不足或通告到期时会提示。同一会话默认 8 秒冷却。",),
       terms=("限行", "尾号", "限号", "北京尾号限行")),
    PluginHelp("holiday", "假期倒计时", (
        _cmd("假期", "假期", "看距周末几天，以及接下来的法定假和节日", aliases=("holiday", "放假", "摸鱼")),
    ), notes=("需要显式命令，不自动推送。本地日历会区分节日和放假，调休信息不完整时会提示。同一会话默认 8 秒冷却。",),
       terms=("假期", "放假", "摸鱼", "周末")),
    PluginHelp("pick_one", "随机抽人", (
        _cmd("抽人", "抽人", "群里随机点一名群友；也可抽选项或 1～N 的数字", aliases=("抽群友", "随个人"), more=(
            ("抽人 选项1 选项2 …", "从 2～20 个选项中抽一个，群和私聊都能用"),
            ("抽人 100", "从 1 抽到 100，可指定 2～10000 的上限"))),
    ), notes=("无参数只在群里抽人，不含机器人，会 @ 抽到的人。同一会话默认 8 秒冷却。",),
       terms=("抽人", "抽群友", "roll")),
    PluginHelp("today_history", "历史上的今天", (
        _cmd("历史上的今天", "历史上的今天 [月-日]", "查这一天发生过的大事；不写日期时用北京时间当天", aliases=("今日历史", "todayinhistory")),
    ), notes=("需要显式命令，不自动推送。数据来自中文维基 Wikimedia REST。同一会话默认 30 秒冷却。",),
       terms=("历史上的今天", "今日历史")),
    PluginHelp("hot_search", "热搜榜", (
        _cmd("热搜", "热搜 [微博|百度]", "看实时热搜；空参数默认微博", aliases=("hot", "微博热搜", "热点"), more=(
            ("热搜 百度", "看百度实时热搜"),
            ("热搜 微博", "看微博实时热搜"))),
    ), notes=("需要显式命令，不自动推送。微博、百度走公开网页接口，不配密钥。同一会话默认 20 秒冷却。",),
       terms=("热搜", "热点")),
    PluginHelp("hitokoto", "一言", (
        _cmd("一言", "一言 [类型]", "随机来一句公开语录；可指定动画/文学/诗词等类型", aliases=("hitokoto", "句子")),
    ), notes=("需要显式命令，不自动推送。数据来自 Hitokoto 公开接口。同一会话默认 8 秒冷却。",),
       terms=("一言", "句子")),
    PluginHelp("answer_book", "答案之书", (
        _cmd("答案之书", "答案之书 [问题]", "纠结时翻一页；不写问题也可以直接抽一句", aliases=("翻一页", "answerbook")),
    ), notes=("需要显式命令，不自动推送。词表在本地自拟，不联网。同一会话默认 8 秒冷却。",),
       terms=("答案之书", "翻一页")),
    PluginHelp("exchange_rate", "汇率查询", (
        _cmd("汇率", "汇率 [金额] [货币]", "查参考汇率；空参数看对人民币，也可互转", aliases=("exchange", "换汇"), more=(
            ("汇率 100 美元", "把 100 美元换成人民币"),
            ("汇率 美元 日元", "看 1 美元对日元"))),
    ), notes=("需要显式命令，不自动推送。数据来自 Frankfurter（欧洲央行参考价）。同一会话默认 15 秒冷却。",),
       terms=("汇率", "换汇")),
    PluginHelp("translate", "文本翻译", (
        _cmd("翻译", "翻译 [语言] 文本", "把一段文字译成中文或指定语言；也可引用消息", aliases=("translate", "译一下"), more=(
            ("翻译 日语 文本", "指定译成日语"),
            ("翻译 英语 日语 文本", "指定源语言和目标语言"),
            ("翻译 -- it is fine", "将 -- 后的内容全部当成原文，避免把 it 识别成语言代码"))),
    ), notes=("需要显式命令，不自动推送。数据来自 Google 公开翻译接口，不配密钥。同一会话默认 10 秒冷却。",),
       terms=("翻译", "translate")),
    PluginHelp("group_quotes", "群聊语录", (
        _cmd("语录", "语录 [关键词|#编号|@某人]", "随机一条本群语录，可按编号、关键词或 @ 说话人筛选", aliases=("quote", "群语录"), group_only=True),
        _cmd("语录加", "语录加", "引用一条消息收录为本群语录；也可直接写文本", aliases=("加语录", "收录语录"), group_only=True),
        _cmd("语录删", "语录删 编号", "删除一条语录；收录者、原作者或群管理可删", aliases=("删语录",), group_only=True),
    ), notes=("只在群里用，不自动旁听。每群最多 200 条。参考社区语录插件的收录/随机，不整包接入。",),
       terms=("语录", "quote")),
    PluginHelp("quote_quiz", "猜群友", (
        _cmd("猜群友", "猜群友 [模式] [题数] [文字]", "本群多人答题，默认混合 3 题，可选 1～10 题",
             aliases=("猜语录", "谁说的", "这句话谁说的", "这句话到底是谁说的"), group_only=True, more=(
                 ("猜群友 试玩", "用 3 道虚构题体验，不读取聊天记录"),
                 ("猜群友 帮助", "查看玩法、授权范围和退出方法"),
                 ("猜群友 投稿 [一句话]", "只投稿本人一句话，省略文字时引用自己在本群的原话"),
                 ("猜群友 同意历史", "允许用本人在本群已有及后续文字出题、统计，旧记录可能含撤回消息"),
                 ("猜群友 退出", "撤销本群历史授权并清除自己的游戏投稿"),
                 ("猜群友 题库", "查看本群题材数量和自己的授权状态"),
                 ("猜群友 排行", "查看本局已结算的分数"),
                 ("猜群友 揭晓|结束", "发起人或群管理提前结算这一题或结束整局"),
                 ("猜群友 年度总结 [年份]", "统计本群自愿提供的发言中谁最常说下次一定、最后一把等"),
             )),
        _cmd("答题", "答题 A", "本题首次作答有效，也可以直接发选项字母", aliases=("答",), group_only=True),
    ), notes=("模式有猜人、猜原话、黑历史、预言家、真假难辨、记忆挑战。混合局轮换猜人和猜原话。",
              "每题 20 秒，答对加 1 分，无人作答时结束。答题不会授权历史。AI 干扰项来自本地句库。"),
       terms=("猜群友", "猜语录", "谁说的", "答题", "群聊游戏", "猜群友 · 这句话是谁说的")),
    PluginHelp("moji_dict", "MOJi 日语查词", (
        _cmd("moji", "moji 日语词语", "查读音、释义、最多两条例句并发图片词卡", more=(
            ("moji r", "从本地常用词表随机选词，再实时查询"), ("moji", "查看用法"))),
    ), terms=("moji", "日语", "词典", "MOJi 日语词卡", "MOJi 查词")),
    PluginHelp("web_demo", "宝可梦与猫图", (
        _cmd("poke", "poke 编号", "查询宝可梦信息"),
        _cmd("cat", "cat 状态码", "按 HTTP 状态码获取猫图"),
    ), terms=("示例", "猫", "宝可梦", "宝可梦与状态码猫图")),
    PluginHelp("bot_info", "机器人信息", (
        _cmd("botinfo", "botinfo", "查看延迟、已加载插件数和当前人设", aliases=("机器人信息",)),
        _cmd("botstatus", "botstatus", "查看机器人信息和依赖服务的健康状态", aliases=("机器人状态", "健康检查"),
             role="ai_memory", access="handler_admin"),
    ), notes=("不占用 /状态（那是开黑队伍）。延迟是对 OneBot 接口的一次往返。",),
       terms=("延迟", "插件数", "人设")),
    PluginHelp("whitelist", "命令白名单", (
        _cmd("白名单", "白名单", "看自己的普通命令白名单状态。插件管理员私聊可看完整名单", aliases=("whitelist", "白名单列表")),
    ), notes=("名单在配置文件中维护；无聊天内增删入口。/help、/cmd 公开，管理员入口使用角色授权。",), terms=("白名单", "普通命令白名单")),
    PluginHelp("plugin_manager", "全局插件开关", (
        _cmd("plugin", "plugin", "查看全局目录开关；不代表实际加载成功", role="plugin_manager", more=(
            ("plugin 列表", "查看列表；动作别名：状态/list/ls"),
            ("plugin 关 名字...", "关闭一个或多个插件；动作别名：关闭/off/disable"),
            ("plugin 开 名字...", "开启一个或多个插件；动作别名：开启/on/enable"),
            ("plugin 全部关", "关闭除 plugin_manager 外全部本地插件；动作别名：全关/alloff"),
            ("plugin 全部开", "开启全部本地插件；动作别名：全开/allon"))),
    ), notes=("改目录名控制下次加载，手动重启生效；不会卸载当前响应器或终止独立服务。",), terms=("插件", "开关", "插件开关")),
    PluginHelp("group_settings", "群聊设置", (
        _cmd("本群设置", "本群设置", "查看本群开关与安静状态", aliases=("群设置", "groupsettings", "本群状态"), group_only=True),
        _cmd("group switch", "group switch 关|开 插件名 [群号]", "修改群插件开关；私聊须带群号", role="group_settings", more=(
            ("group switch 列表 [群号]", "查看已关闭插件与可选插件状态；动作别名：list/ls"),)),
        _cmd("group quiet", "group quiet", "查看本群安静状态", role="group_settings", group_only=True, more=(
            ("group quiet 2小时|30分钟", "设置定时安静；支持中文时/分/天/秒，纯数字按分钟，时分可组合"),
            ("group quiet 夜间", "每天 23:00–07:00 安静；别名：夜晚/night"),
            ("group quiet cancel", "取消定时与夜间安静；兼容：取消/关闭/off/stop"))),
    ), notes=("需 group_settings 角色；群聊可省略群号，私聊须带群号。开支持开启/on/enable，关支持关闭/off/disable。开关 antirecall 需 group_settings 管理角色（与 /adm 同源）。安静不放行所有命令。",), terms=("本群", "群设置", "安静", "开关", "本群插件开关与安静模式", "本群设置")),
    PluginHelp("game_party", "开黑组队", (
        _cmd("开黑", "开黑 游戏名 [还差N人]", "创建本群队伍，例如 开黑 CS2 还差2人", aliases=("组队", "开黑组队", "party"), group_only=True),
        _cmd("加入", "加入", "加入本群队伍", aliases=("join", "参加"), group_only=True),
        _cmd("退出", "退出", "退出本群队伍，队长退出会转移队长", aliases=("leave", "quit", "退出队伍"), group_only=True),
        _cmd("队伍", "队伍", "查看本群队伍状态", aliases=("队伍状态", "开黑状态", "status"), group_only=True),
        _cmd("解散", "解散", "解散本群队伍，仅创建者可操作", aliases=("解散队伍", "disband"), group_only=True),
    ), ("队伍满员自动通知参与者；每群最多一队，创建后 2 小时过期。",),
       ("启用需通过全局插件管理开启 game_party 后手动重启。",), ("开黑", "组队"), True),
    PluginHelp("bilibili_parser", "B站链接解析", events=("发送 B站链接、b23.tv、BV/av 号、用户主页或分享卡片：自动解析；引用后说“解析”也可触发。",), terms=("b站解析", "链接", "B站视频、动态、专栏、直播和用户主页解析")),
    PluginHelp("kuaishou_parser", "快手作品解析", events=("发送快手视频链接或短链：自动返回公开标题、作者、图片和时长，无需 @。",), notes=("平台要求登录或风控时可能无法取得作品；发送成功后同群 10 分钟去重。",), terms=("快手", "链接", "快手公开作品解析")),
    PluginHelp("acfun_parser", "AcFun 视频解析", events=("发送 acfun.cn/v/ac编号：自动解析公开视频信息与封面，无需 @。",), terms=("acfun", "a站", "链接")),
    PluginHelp("youtube_parser", "YouTube 视频解析", events=("发送 YouTube watch/Shorts 或 youtu.be 单视频链接：自动预览，无需 @。",), notes=("需网络可达，JS 挑战使用 Node.js；登录或区域限制可能无法解析。",), terms=("youtube", "油管", "链接")),
    PluginHelp("video_gif", "视频转 GIF", (
        _cmd("转gif", "转gif [开始秒数] [持续秒数] [--宽 480] [--帧率 10] [--文字 字幕]", "引用 QQ 视频或已解析视频分享截取 GIF；默认 0 秒开始、3 秒长", aliases=("videogif", "转GIF", "视频转GIF", "视频转gif")),
    ), notes=("未引用时用本会话最近 30 分钟解析的视频；开始时间也可写 1:20。",
              "长度 0.5～8 秒、宽度 160～640、6～15 fps；下载最多 40 MiB，输出最多 6 MiB。"), terms=("gif", "动图", "视频", "视频片段转 GIF")),
    PluginHelp("douyin_parser", "抖音作品解析", events=("发送抖音短链、作品/文章链接或分享卡片：自动解析平台返回的内容，无需 @。", "纯文章口令会识别标题并说明限制；暂时无法免费还原口令并取得正文。"), terms=("抖音", "链接", "文章", "口令", "抖音视频、图文与文章分享")),
    PluginHelp("video_description_parser", "QQ 与微信视频简介解析", events=("发送 QQ短视频或微信视频号分享：自动回复纯文字简介，不下载或重复发送视频。",), terms=("视频号", "qq短视频", "链接", "QQ短视频与微信视频号简介", "QQ短视频/视频号")),
    PluginHelp("xiaohongshu_parser", "小红书笔记解析", events=("发送小红书 App 分享短链或分享卡片：自动解析；网页链接需带有效 xsec_token。",), terms=("小红书", "链接")),
    PluginHelp("xianyu_parser", "闲鱼商品解析", events=("发送闲鱼 App 分享短链、goofish 商品页或分享卡片：自动解析标题、价格和商品图。",), notes=("淘宝短链需带「闲鱼」字样才会解析，避免误伤淘宝/天猫分享。",), terms=("闲鱼", "咸鱼", "goofish", "链接")),
    PluginHelp("xiaoheihe_parser", "小黑盒帖子解析", events=("发送小黑盒帖子链接或分享卡片：图文发聊天记录，无配图的视频帖发简介，无需 @。",), terms=("小黑盒", "链接")),
    PluginHelp("github_parser", "GitHub 仓库解析", events=("发送 GitHub 仓库链接：自动返回信息、AI 项目总结和整页截图，无需 @。",), terms=("github", "链接")),
    PluginHelp("gitee_parser", "Gitee 仓库解析", events=("发送 Gitee 仓库链接：自动返回信息、AI 项目总结和整页截图，无需 @。",), terms=("gitee", "链接")),
    PluginHelp("x_parser", "X 帖子解析", (
        _cmd("搜X", "搜X [图片]", "从截图找原帖；可附图或引用截图", aliases=("原帖", "截图搜x")),
    ), events=("发送 x.com/twitter.com 的单帖链接：自动解析正文、作者与可取得的图片，无需 @。",),
       notes=("只在发送命令时搜截图，不会旁听普通群图。",),
       terms=("x解析", "twitter解析", "链接", "搜X", "X 单帖解析")),
    PluginHelp("weibo_parser", "微博帖子解析", events=("发送微博单条内容链接：自动解析正文与图片；不可读取时尝试公开摘要或分享卡片。",), terms=("微博", "链接", "微博单条内容解析")),
    PluginHelp("zhihu_parser", "知乎链接解析", events=("发送知乎问题、回答或专栏链接：自动解析；要看回答请提供含 /answer/ 的链接。",), terms=("知乎", "链接", "知乎问题、回答与文章解析")),
    PluginHelp("byr_parser", "北邮人论坛解析", events=("发送 bbs.byr.cn 的帖子链接或分享卡片：自动预览首篇正文和最多四张附件图片，无需 @。",), notes=("论坛需要登录时运行 scripts/login_cookies.py；BYR_COOKIE 仍可作后备。登录失效或权限不足时提示，卡片有简介时返回卡片预览。",), terms=("byr", "北邮人", "论坛", "链接", "北邮人论坛帖子解析")),
    PluginHelp("poke_back", "自动回戳", events=("在群聊或私聊戳机器人，冷却允许时回戳，成功后尝试用发起人的头像制作一张表情。",), terms=("回戳", "互动", "戳一戳回戳")),
    PluginHelp("repeat_machine", "群聊复读", events=("群里连续相同消息：快捷名单用户接第二条即复读，其他人接第三条才复读；每轮一次，无需 @；私聊不复读。",), terms=("复读", "互动"), group_only_events=True),
    PluginHelp("shut_up", "引用撤回", events=("引用机器人自己的消息说“闭嘴”：按撤回白名单处理，无需 @。",),
               notes=("撤回权限来自本插件配置，不由 subscriptions 等管理员角色授予。",), terms=("闭嘴", "互动", "引用消息撤回与回应")),
    PluginHelp("message_dashboard", "群消息监控台",
               events=("浏览器打开机器人服务的 /message-dashboard/：查看收到的群消息、发送文字、展开附件、管理插件。",),
               notes=("没有 QQ 命令；页面使用本机/令牌鉴权，与 QQ 管理员角色分别配置。",
                      "目录为 _message_dashboard 时禁用；去掉目录名前导 _ 或由管理员开启后需手动重启。"),
               terms=("监控台", "dashboard", "网页", "message_dashboard", "群消息网页监控台", "网页监控台")),
    PluginHelp("oopz_monitor", "Oopz 房间监控", events=("自动监听已配置 Oopz 域的房间进出并推送到 QQ 群，无聊天命令。",), terms=("oopz", "通知", "Oopz 房间进出推送")),
    PluginHelp("rsshub_launcher", "RSSHub 启动器", events=("随机器人启动拉起或复用本地 RSSHub，无 QQ 命令；已有独立服务不随机器人重启退出。",), terms=("rsshub", "启动", "服务", "RSSHub 自动启动")),
    PluginHelp("napcat_launcher", "NapCat 启动器", events=("启动就绪后检查 QQ 连接并按需拉起 NapCat；登录失效时提示扫码，无 QQ 命令。",), terms=("napcat", "启动", "服务", "NapCat / QQ 自动启动")),
    PluginHelp("gptsovits_launcher", "GPT-SoVITS 启动器", events=("随启动拉起或复用已配置的语音 API；未配置时跳过，无 QQ 命令。",), terms=("gptsovits", "启动", "服务", "GPT-SoVITS 自动启动", "GPT-SoVITS")),
    PluginHelp("htmlrender_soft_shutdown", "浏览器退出清理",
               events=("进程退出时柔和关闭 htmlrender 浏览器，减少残留；无 QQ 命令。",),
               terms=("htmlrender", "浏览器", "关闭", "htmlrender 柔和关浏览器", "柔和关浏览器")),
    PluginHelp("echo", "内置回声", (_cmd("echo", "echo 文字", "原样返回文字，群聊中需 @机器人", public=True),), terms=("回声",)),
)


_PLUGIN_TITLES = {plugin.name: plugin.title for plugin in PLUGINS}


def plugin_title(name: str) -> str:
    """按英文 ID 取显示名。未登记的插件仍可用原 ID 管理。"""
    return _PLUGIN_TITLES.get(name, name)


def plugin_label(name: str) -> str:
    """列表和文档同时显示名称与 ID，开关命令仍只接收原 ID。"""
    title = plugin_title(name)
    return f"{title}（{name}）" if title != name else name


# 把清单中的模板替换成当前已注册的菜单名和个人清除名，形成可直接显示的文字。
# 管理菜单的别名必须带 cmd；普通业务命令不会由这里追加 /adm。
# 语法和说明分开保存，改名后即使命令里有全角冒号也不会拆错表格列。
def _help_command(command: CommandHelp, *, admin, clear, clear_aliases, admin_aliases) -> HelpCommand:
    values = {"admin": admin, "clear": clear}
    forms = tuple((f"{command.prefix}{syntax.format(**values)}", description) for syntax, description in command.forms)
    if command.key == "{clear}":
        aliases = tuple(sorted(clear_aliases))
    elif command.key == "{admin}":
        aliases = tuple(f"{alias} cmd" for alias in sorted(admin_aliases))
    else:
        aliases = command.aliases
    alias_text = "别名：" + "、".join(f"{command.prefix}{alias}" for alias in aliases) + "（参数同主命令）" if aliases else ""
    return HelpCommand(forms, alias_text, command.permission_label())


def command_lines(command: CommandHelp, *, admin="adm", clear="clrm", clear_aliases=(), admin_aliases=()) -> list[str]:
    """保留逐行说明接口，和表格使用同一份命令与别名。"""
    entry = _help_command(command, admin=admin, clear=clear, clear_aliases=clear_aliases, admin_aliases=admin_aliases)
    lines = [f"{syntax}：{description}" for syntax, description in entry.forms]
    if entry.aliases:
        lines.append(entry.aliases)
    return lines


# 分类名称同时是实际可查询的参数。插件别名仍保留，例如“图库”只查 image_store；
# “图片”则进入包含搜图、表情制作和插画等插件的整个分类。
CATEGORIES = (
    HelpCategory("chat", "聊天与识图", "自然对话、模型聊天、语音与记忆", "#5277D6",
                 ("ai_chat", "private_bookmarks"), ("聊天分类",)),
    HelpCategory("media", "图片与创作", "图库、图片创作、搜源与作品检索", "#A575D4",
                 ("image_store", "anime_trace", "pic_search", "bilibili_shot", "memes", "emojimix", "video_gif",
                  "pixiv_parser"), ("图片", "创作", "媒体")),
    HelpCategory("links", "链接解析", "发送分享链接，自动整理正文与媒体", "#48A896",
                 ("bilibili_parser", "kuaishou_parser", "acfun_parser", "youtube_parser", "douyin_parser",
                  "video_description_parser", "xiaohongshu_parser", "xianyu_parser", "xiaoheihe_parser", "github_parser",
                  "gitee_parser", "x_parser", "weibo_parser", "zhihu_parser", "byr_parser"),
                 ("链接", "解析")),
    HelpCategory("updates", "订阅与提醒", "动态更新、游戏状态、房间通知与提醒", "#DE9B43",
                 ("twitter_monitor", "bilibili_monitor", "steam_monitor", "oopz_monitor", "reminders", "elf_rss"),
                 ("订阅", "通知", "推送")),
    HelpCategory("group", "群聊工具", "群聊记录、日常查询与群设置", "#578FB4",
                 ("chat_summary", "group_knowledge", "wordcloud", "comment_analysis", "group_settings", "game_party",
                  "morning_news", "weather", "oil_price", "gold_price", "traffic_limit", "holiday", "group_quotes", "quote_quiz", "pick_one", "today_history", "hot_search"),
                 ("群聊", "群工具")),
    HelpCategory("tools", "互动与工具", "查词、翻译、游戏与日常互动", "#D87591",
                 ("moji_dict", "web_demo", "bot_info", "whitelist", "poke_back", "repeat_machine", "shut_up", "fortune", "tarot", "flo_luck", "hitokoto", "answer_book", "exchange_rate", "translate", "nbnhhsh", "boardgame", "multincm", "what2eat", "fabing", "who_at_me", "antirecall", "follow_withdraw", "echo"),
                 ("互动", "工具", "其它")),
    HelpCategory("system", "系统管理", "插件开关、网页监控台与服务启动", "#78899D",
                 ("plugin_manager", "message_dashboard", "rsshub_launcher", "napcat_launcher",
                  "gptsovits_launcher", "htmlrender_soft_shutdown"),
                 ("系统", "服务")),
)


def _command_visible(command: CommandHelp, *, is_group: bool, ordinary: bool, admin_only: bool,
                     is_owner: bool, is_superuser: bool, has_role: Callable[[str], bool]) -> bool:
    """按会话和实际授权方式筛选。普通菜单与管理菜单不互相补位。"""
    if command.group_only and not is_group:
        return False
    if is_group and command.access in {"private", "private_owner"}:
        return False
    if command.access == "private_owner" and not is_owner:
        return False
    # 上游会话模板开关在私聊只管理自己，在群聊由群管或超级用户操作。
    if command.access == "session_edit" and not is_group:
        return ordinary and not admin_only
    if not admin_only:
        return not command.role and (ordinary or not command.needs_whitelist)
    if not command.role:
        return False
    return _admin_visible(command, is_group=is_group, ordinary=ordinary,
                          is_superuser=is_superuser, has_role=has_role)


def _admin_visible(command: CommandHelp, *, is_group: bool, ordinary: bool,
                   is_superuser: bool, has_role: Callable[[str], bool]) -> bool:
    """管理入口分别按项目角色、QQ 群身份或超级用户判断。"""
    # 直接注册的业务指令先经过插件白名单，全局调试指令和管理路由不受它限制。
    if command.needs_whitelist and not ordinary:
        return False
    if is_superuser and (command.handler_admin or command.role in {"GROUP_ADMIN", "SUPERUSERS"}):
        return True
    if command.role == "GROUP_ADMIN" and not is_group:
        return False
    return has_role(command.role)


def _select_plugins(topic: str) -> tuple[tuple[PluginHelp, ...], HelpCategory | None]:
    """先按分类匹配，再匹配插件名、标题和关键词。结果仍保持清单顺序。"""
    if not topic:
        return PLUGINS, None
    for category in CATEGORIES:
        if topic in {name.casefold() for name in (category.title, *category.aliases)}:
            return tuple(plugin for plugin in PLUGINS if plugin.name in category.plugins), category
    plugins = tuple(
        plugin for plugin in PLUGINS
        if topic in {name.casefold() for name in (plugin.name, plugin.title, *plugin.terms)}
    )
    return plugins, None


def _menu_intro(admin: str, *, overview: bool, admin_only: bool, is_group: bool) -> list[str]:
    if overview:
        intro = ["按卡片下方的指令查分类。/cmd 查可用的普通命令，/cmd 插件名 查单项。",
                 f"/{admin} cmd 查看自己有角色权限的管理命令；只查询菜单，不执行操作。",
                 "实际管理命令直接发送，权限由机器人内部检查。末尾加 文字 可复制命令。"]
    elif admin_only:
        intro = [f"/{admin} cmd：查看自己有角色权限的管理命令；只查询菜单，不执行管理操作。",
                 "以下命令直接发送，管理权限由机器人内部检查，无需管理前缀。",
                 f"发送 /{admin} cmd 分类或插件名 查看详情；/cmd 查看普通命令。"]
    else:
        intro = ["以下是你有权使用的普通命令及已启用的自动功能。",
                 f"管理命令另用 /{admin} cmd 查看，只显示你已获角色权限的入口。",
                 "/cmd 分类或插件名 查看详情；/cmd 全部 查看完整表格；末尾加 文字 可复制命令。"]
    if not overview:
        intro.append("[参数] 可省略，a|b 表示择一；群开关与安静模式仍可能暂停响应。")
    if not is_group:
        intro.append("群聊专用命令只在群聊菜单显示，请在目标群查看。")
    return intro


@dataclass(frozen=True)
class _Viewer:
    """同一份菜单的所有插件共用这些身份条件，角色判断只在本次构建中缓存。"""

    is_group: bool
    admin_only: bool
    is_owner: bool
    is_superuser: bool
    authorized: Callable[[str], bool]
    ordinary_visible: Callable[[str], bool]

    def can_see(self, command: CommandHelp, ordinary: bool) -> bool:
        return _command_visible(
            command, is_group=self.is_group, ordinary=ordinary, admin_only=self.admin_only,
            is_owner=self.is_owner, is_superuser=self.is_superuser, has_role=self.authorized,
        )

    def visible_commands(self, plugin: PluginHelp, active: bool) -> tuple[bool, list[CommandHelp]]:
        """先选仍注册的入口。只在需要判断普通白名单时读取该插件的权限。"""
        candidates = plugin.commands
        if not active:
            candidates = tuple(cmd for cmd in candidates if cmd.access == "system_admin")
            if not self.admin_only or not candidates:
                return False, []
        check_list = not self.admin_only or any(cmd.role and cmd.needs_whitelist for cmd in candidates)
        ordinary = active and check_list and self.ordinary_visible(plugin.name)
        return ordinary, [cmd for cmd in candidates if self.can_see(cmd, ordinary)]

    def visible_events(self, plugin: PluginHelp, active: bool) -> tuple[str, ...]:
        """自动功能独立于普通命令白名单，禁用插件与私聊里的群事件始终隐藏。"""
        if not active or self.admin_only or (not self.is_group and plugin.group_only_events):
            return ()
        return plugin.events


def _plugin_section(
    plugin: PluginHelp, viewer: _Viewer, *, active: bool, menu_command: str,
    command_names: dict, models: Iterable[str],
) -> HelpSection | None:
    """禁用插件只保留独立注册的系统管理入口。白名单与自动功能分别判断。"""
    ordinary, visible = viewer.visible_commands(plugin, active)
    commands = [_help_command(cmd, **command_names) for cmd in visible]
    if plugin.name == "ai_chat" and ordinary and not viewer.admin_only:
        commands.extend(
            HelpCommand(((f"/{command} 消息", "用该模型独立回答本条消息"),), permission="普通白名单")
            for command in models if command
        )
    events = viewer.visible_events(plugin, active)
    if not commands and not events:
        return None

    notes = plugin.notes_for({cmd.key for cmd in visible}) if active else ()
    return HelpSection(plugin.name, plugin.title, f"{menu_command} {plugin.name}", tuple(commands), events, notes)


def _menu_groups(
    sections: dict[str, HelpSection], menu_command: str, viewer: _Viewer,
) -> tuple[HelpGroup, ...]:
    """分类只引用已筛选的卡片，空分类不展示。"""
    groups = []
    for category in CATEGORIES:
        visible = tuple(sections[name] for name in category.plugins if name in sections)
        if not visible:
            continue
        description = category.description
        if viewer.admin_only:
            description = "管理范围：" + "、".join(section.title for section in visible)
        elif category.key == "system" and "plugin_manager" not in sections:
            description = "网页监控台与后台服务启动"
        elif category.key == "chat" and not viewer.ordinary_visible("ai_chat"):
            description = "自然对话、图片识别与帮助菜单"
        groups.append(HelpGroup(replace(category, description=description), f"{menu_command} {category.title}", visible))
    return tuple(groups)


# 输入是请求者身份、会话类型和三种判断函数：全局启用、普通可见、角色授权。
# 判断函数由调用方注入，使菜单生成可以脱离 NoneBot、真实配置和 QQ 连接做离线预览。
# 先识别主题/分类，再按入口筛选；管理模式只留有角色的操作，普通模式排除 role 非空的操作。
# group_only 在私聊中隐藏；public 只放行对应公开命令，不能扩大同插件其它命令的权限。
# 自动功能和普通命令分开处理，因此没有命令白名单也可能保留自然对话或自动解析说明。
# 返回不可变的 HelpMenu，图片与文字共同使用；它描述可用入口，不执行这些入口。
# 目录状态与群内禁用/安静状态不是一回事；实际执行仍会由运行前钩子复核。
def build_command_menu(user_id: object, *, is_group: bool, enabled: Callable[[str], bool],
                        ordinary_visible: Callable[[str, object], bool], has_role: Callable[[object, str], bool],
                        admin="adm", clear="clrm", clear_aliases=(), admin_aliases=(), models: Iterable[str] = (),
                        topic="", admin_only: bool = False, overview: bool = False,
                        is_owner: bool = False, is_superuser: bool = False) -> HelpMenu:
    """先筛选权限，再生成分类目录或插件详情；图片与文字共用这一份数据。"""
    topic = topic.strip().casefold().lstrip("/")
    show_all = topic in {"全部", "all"}
    if topic in {"全部", "all", "可用", "available", "mine"}:
        topic = ""
    menu_command = f"/{admin} cmd" if admin_only else "/cmd"
    title = "功能概览" if overview else ("管理命令" if admin_only else "普通命令")
    if topic in {"管理员", "admin", "adm", admin.casefold()}:
        if not admin_only:
            return HelpMenu(title, (f"管理命令请发送 /{admin} cmd 查看；只列出你已获角色权限的入口。实际命令直接发送，无需管理前缀。",), ())
        topic = ""
    selected, matched_category = _select_plugins(topic)
    if not selected:
        return HelpMenu(title, (f"未找到这个插件或分类。发送 {menu_command} 查看分类，或 {menu_command} twitter 查看单项。",), ())

    @cache
    def authorized(role: str) -> bool:
        return has_role(user_id, role)

    viewer = _Viewer(is_group, admin_only, is_owner, is_superuser, authorized,
                     lambda name: ordinary_visible(name, user_id))
    command_names = dict(admin=admin, clear=clear, clear_aliases=clear_aliases, admin_aliases=admin_aliases)
    sections = {}
    for plugin in selected:
        section = _plugin_section(
            plugin, viewer, active=enabled(plugin.name), menu_command=menu_command,
            command_names=command_names, models=models,
        )
        if section is not None:
            sections[plugin.name] = section

    intro = _menu_intro(admin, overview=overview, admin_only=admin_only, is_group=is_group)
    groups = _menu_groups(sections, menu_command, viewer)
    if not groups:
        intro.append("当前会话没有可用的管理命令。菜单只列出已授权且已启用的入口。"
                     if admin_only else "当前会话没有可用的普通入口。")
    # 分类只展示插件导航，防止一次发出该分类全部参数；“全部”仍可直接展开。
    layout = "overview" if overview else "category" if matched_category else "details" if topic or show_all else "index"
    return HelpMenu(title, tuple(intro), groups, layout, menu_command)


def render_command_text(user_id: object, **options) -> str:
    """可复制文字仍列出完整参数；图片目录通过导航逐层展示同一份内容。"""
    return build_command_menu(user_id, **options).text


# limit 以 Python 字符数计算，不是像素、UTF-8 字节数或 QQ 最终编码长度。
# 优先保留换行边界；单行超过限制时才硬切，保证合并各段后仍是原文字。
# 空输入返回 ['']，让发送器保持一致的逐段处理接口；limit 小于 1 明确报错。
def split_help_text(text: str, limit: int = 2200) -> list[str]:
    """按完整行分段，保留全部文字，避免一次发送难以阅读的长清单。"""
    if limit < 1:
        raise ValueError("分段长度必须大于零")
    chunks = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit and current:
            chunks.append(current)
            current = ""
        current += line
    if current:
        chunks.append(current)
    return chunks or [""]
