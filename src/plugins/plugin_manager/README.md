# 全局插件开关（plugin_manager）

列表显示“名称（英文 ID）”。开关命令使用括号内的英文 ID，例如 `/plugin 开 game_party`。
使用 `/plugin` 集中查看或开关本地插件，通过给目录加/去 `_` 前缀控制下次加载。
例如 `game_party/` 表示开启，`_game_party/` 表示关闭。**改完手动重启机器人才生效**，
已加载的响应器和后台任务不会立即卸载；内置 `echo` 不在本插件的目录开关范围内。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd plugin_manager` 显示自己可用的普通入口；`/adm cmd plugin_manager` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/plugin` | 查看全局目录开关；不代表实际加载成功 | — | `plugin_manager` 管理员角色 |
| `/plugin 列表` | 查看列表；动作别名：状态/list/ls | 同上 | `plugin_manager` 管理员角色 |
| `/plugin 关 名字...` | 关闭一个或多个插件；动作别名：关闭/off/disable | 同上 | `plugin_manager` 管理员角色 |
| `/plugin 开 名字...` | 开启一个或多个插件；动作别名：开启/on/enable | 同上 | `plugin_manager` 管理员角色 |
| `/plugin 全部关` | 关闭除 plugin_manager 外全部本地插件；动作别名：全关/alloff | 同上 | `plugin_manager` 管理员角色 |
| `/plugin 全部开` | 开启全部本地插件；动作别名：全开/allon | 同上 | `plugin_manager` 管理员角色 |

使用说明：

- 改目录名控制下次加载，手动重启生效；不会卸载当前响应器或终止独立服务。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->

## 权限与配置

- 所有操作（包括查看）需要 `src/admin_roles.json` 的 `roles.plugin_manager` 角色。
- 群聊和私聊都检查角色。名单为空、缺失或损坏时拒绝；保存后下一次操作生效。
- 旧 `plugin_manager/config.json` 的 `admins` 不再决定此入口权限。
- 管理命令使用 `/plugin`，`/adm cmd` 查询管理菜单；授权示例见 [命令与权限说明](../../../docs/COMMANDS.md)。

## 与其他开关的关系

- 本入口只保护 `plugin_manager` 自身；`全部关` 会包含监控台、群设置、白名单等其他插件。
- 监控台的全局开关另保护 `message_dashboard`、`plugin_manager`、`group_settings`、`whitelist`。
- `/group switch` 是当前群的即时拦截，不改目录，也不能启用全局已关闭的代码。
- `ai_chat/models.json` 被多个插件按固定路径读取。全局关闭 `ai_chat` 会改变目录路径，
  依赖此配置的总结、识图等能力可能失败或降级。

## 模块职责

| 模块 | 职责 |
|---|---|
| `__init__.py` | 加载本插件的命令模块 |
| `handlers.py` | `/plugin` 参数、角色校验、批量操作和聊天回复 |
| `src/bot_core/plugin_catalog.py` | 与监控台共用目录发现、名称识别和改名操作 |

权限分派仍由 `src/admin_console.py` 提供。目录开关只接受有 `__init__.py` 的真实插件；
路径写法、同名目录冲突和目标路径被占用会被拒绝。历史名称
`oopz_voice_push` 兼容为 `oopz_monitor`，可带一个禁用前缀 `_`。
新增插件的结构约定见 [插件开发说明](../../../docs/PLUGIN_DEVELOPMENT.md)。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-plugin-manager)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
