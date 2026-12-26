# 群聊设置（group_settings）

每个群独立管理插件开关和安静模式。命令保存后立即影响后续群消息，无需重启；
它不卸载目标插件，也不能加载全局已禁用的插件。当前回复把安静称为“下播”，恢复称为“开播”。

插件开关、安静设置和到期清理都先保存候选状态；磁盘写入失败时保留当前设置。
安静时长须完整匹配正的数字与时间单位，纯数字按分钟；零、负数或夹杂无法识别文字
会要求重新填写。组合中的秒也会累加，并在成功回复中保留，例如 `1分钟30秒`。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd group_settings` 显示自己可用的普通入口；`/adm cmd group_settings` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/本群设置` | 查看本群开关与安静状态 | `/群设置`、`/groupsettings`、`/本群状态` | `group_settings` 普通命令白名单；仅群聊 |
| `/group switch 关\|开 插件名 [群号]` | 修改群插件开关；私聊须带群号 | — | `group_settings` 管理员角色 |
| `/group switch 列表 [群号]` | 查看已关闭插件与可选插件状态；动作别名：list/ls | 同上 | `group_settings` 管理员角色 |
| `/group quiet` | 查看本群安静状态 | — | `group_settings` 管理员角色；仅群聊 |
| `/group quiet 2小时\|30分钟` | 设置定时安静；支持中文时/分/天/秒，纯数字按分钟，时分可组合 | 同上 | `group_settings` 管理员角色；仅群聊 |
| `/group quiet 夜间` | 每天 23:00–07:00 安静；别名：夜晚/night | 同上 | `group_settings` 管理员角色；仅群聊 |
| `/group quiet cancel` | 取消定时与夜间安静；兼容：取消/关闭/off/stop | 同上 | `group_settings` 管理员角色；仅群聊 |

使用说明：

- 需 group_settings 角色；群聊可省略群号，私聊须带群号。开支持开启/on/enable，关支持关闭/off/disable。开关 antirecall 需 group_settings 管理角色（与 /adm 同源）。安静不放行所有命令。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->

## 权限

- 查看命令默认对群成员开放，仍受 `whitelist` 中 `group_settings` 的普通命令名单限制。
- 管理需 `src/admin_roles.json` 的 `roles.group_settings` 角色。 `/group switch` 群聊可省略群号，私聊须带群号；开关 `antirecall` 需 `group_settings` 管理角色（与 `/adm` 同源），QQ 群管/群主不能单独操作。
- QQ 群主/管理员身份不自动授予角色；旧 `plugin_manager/config.json` 的 `admins` 不再授权。
- 角色名单为空表示无人可管理；保存角色文件后下次命令生效。管理菜单与角色说明见
  [命令与权限说明](../../../docs/COMMANDS.md)。

管理防撤回涉及本群开关和防撤回插件自身的设置。如果收到同步未完成的提示，可以按原意再发同一条开关命令。
重复开启或关闭也会重新核对两边的状态，无需先切换到相反状态。

## 安静与禁用的实际范围

群消息先检查“是否禁用该插件”，再检查安静模式。安静按 `config.py` 的
`QUIET_WHITELIST_PLUGINS` 放行整个插件，并非只要有斜杠就放行。

| 入口 | 安静模式行为 |
|---|---|
| `ai_chat`、`image_store`、`game_party`、`reminders`、`group_knowledge` | 放行；单独禁用插件仍会拦截 |
| 引用机器人说“闭嘴”（`shut_up`） | 放行，避免消息落到 AI 对话 |
| `group_settings`、`plugin_manager`、`whitelist` | 管理入口保持可用 |
| 链接解析、复读、群聊总结 | 暂停群消息响应；`/总结` 也会被暂停 |
| `moji_dict`、`web_demo`、Steam 等未列入允许名单的普通命令 | 群消息响应也会暂停 |
| Steam、X、B 站、Oopz 后台群推送 | 发送前检查安静与禁用，命中则跳过目标群 |
| 早报定时推送 | 发送前检查安静与禁用，命中则跳过当日、不补发 |
| `/早报`、`/botinfo`、`/天气`、`/油价`、`/金价`、`/限行`、`/假期`、`/语录`、`/抽人`、`/历史上的今天`、`/热搜`、`/一言`、`/答案之书`、`/汇率`、`/翻译` | 主动命令，已列入安静白名单 |
| 提醒后台发送 | 不受安静影响；本群禁用 `reminders` 时跳过并标记本次已触发 |
| 戳一戳 notice | 当前预处理器只处理群消息，不能靠它暂停回戳 |
| 监控台被动记录 | 事件预处理阶段采集，不受群响应器开关/安静影响 |

夜间的群消息检查与后台推送检查都使用 UTC+8（北京时间），不受部署机本地时区影响。
后台合并检查每个目标群只读取一次设置文件，安静与插件开关使用同一份设置。
私聊不受这套群消息拦截影响。

## 受保护插件

聊天中的本群开关不能关闭 `group_settings`、`plugin_manager`、`whitelist`。
监控台还额外保护 `message_dashboard`。全局 `/plugin` 是另一套目录开关，
只保护它自己；不要混用这些保护范围。

`/group switch` 的插件名使用真实目录名，例如 `twitter_monitor`，不接受 `twitter`、
`推特` 等简称；拼错时会提示未找到插件，不保存无效设置。可带目录禁用前缀 `_`，
历史名称 `oopz_voice_push` 仍映射到 `oopz_monitor`。
项目声明的内置插件 `echo` 虽没有本地目录，也可用 `/group switch 关 echo` 暂停本群回声，
再用 `/group switch 开 echo` 恢复；其它未声明且不存在本地目录的名称会被拒绝。

## 后台推送共享接口

后台任务不会经过群消息预处理器，使用 `src/group_settings_access.py` 只读设置文件：

```python
from src.group_settings_access import should_skip_push, is_plugin_disabled

# Steam、X、B站、Oopz：安静或禁用时跳过目标群。
if should_skip_push(group_id, "steam_monitor"):
    return

# 用户自己设的提醒：仅检查禁用，不检查安静。
if is_plugin_disabled(group_id, "reminders"):
    return
```

| 插件 | 发送前检查位置 |
|---|---|
| `steam_monitor` | `handlers.py` 的 `_send_notify`；仅群聊绑定检查 |
| `twitter_monitor`、`bilibili_monitor` | 各自 `forward.py` 的 `_send_one` |
| `oopz_monitor` | `client.py` 的 `_push_to_groups` |
| `reminders` | `handlers.py` 的 `_fire_reminder` |

共享工具不判断 `group_settings` 是否已加载；只要固定路径文件存在就读取，
缺失或损坏则按无群设置处理。把插件目录全局改成 `_group_settings` 会改变这条文件路径。

## 数据与模块

- `group_settings.json`：运行时自动保存群设置。
- `config.py`：持久化、插件允许名单、安静判断及设置；兼容旧插件名到新名称的迁移。
- `src/bot_core/plugin_catalog.py`：与 QQ 总开关、监控台、帮助菜单共用插件身份和目录识别，
  本群开关额外允许已声明的内置 `echo`。
- `handlers.py`：普通查看命令、管理员路由、群消息预处理和到期状态清理。
- `src/group_settings_access.py`：插件外的后台发送检查，不导入插件。

依赖仅为项目已有的 NoneBot2 和 Python 标准库。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-group-settings)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
