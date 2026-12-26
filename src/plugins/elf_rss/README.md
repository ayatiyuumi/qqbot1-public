# RSS 订阅（elf_rss）

接入 [ELF_RSS](https://github.com/Quan666/ELF_RSS) 2.6.25，订阅 RSS/Atom 内容并将更新发送到订阅时的群或私聊。安装本身不创建订阅。

群里使用 `@机器人 /add 名称 完整RSS地址`，例如 GitHub Releases 的 Atom 地址；`@机器人 /show` 查看订阅，`@机器人 /deldy 名称` 取消。管理订阅需要群管理员、群主或 `.env.prod` 中 `SUPERUSERS` 权限，群里还必须 @机器人。私聊管理需要 SUPERUSERS；本项目 `admin_roles.json` 的角色不自动赋予这些权限。

订阅管理在 `/adm cmd elf_rss` 里按权限展示。涉及 Cookie 的配置仅允许现有 SUPERUSERS 在私聊中使用。
请勿在群聊里填写登录信息。机器人不会在群里追问或通过防撤回重发这条命令。项目启动入口会在收到这类消息时隐藏控制台事件描述，调试记录只保留处理状态等信息，聊天记录只保留命令名，消息面板跳过这类记录。群成员、QQ 客户端和上游服务仍可能看到原消息。

默认 `RSSHUB=http://127.0.0.1:1200`，可复用本机服务支持的路由。现有本机 RSSHub 服务的可用路由应按其部署核对，不假设提供完整官方路由目录；`/rsshub_add` 的交互菜单需要路由 API。建议先用 `/add 名称 完整RSS地址` 直接订阅。外部 RSS/Atom 不依赖 RSSHub。

数据位于项目 `data/rss.json`、单源缓存及相关数据库。包含订阅目标、过滤设置和可能的 Cookie，属于运行数据；迁移机器时应备份，不应公开提交。`/change 名称 time=10` 修改轮询间隔（分钟）；其他过滤参数查看上游文档。种子下载、群文件上传、翻译等额外功能需要另行配置下载器/服务，安装并不代表这些功能已联调。

ELF_RSS 的兼容 wheel 只放宽 Pillow、tenacity 的旧版本上限，来源与校验值保存在 `.community-wheels/`；用项目安装脚本重建，不直接编辑 `.venv` 安装文件。

管理名为 `elf_rss`：支持全局/本群开关、普通命令白名单和 `/cmd elf_rss`。后台群推送发送前检查本群禁用与安静模式；跳过期间不补发旧条目。首次连接的启动广播改为本地日志。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd elf_rss` 显示自己可用的普通入口；`/adm cmd elf_rss` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/add 名称 RSS地址` | 添加订阅；群内同时 @机器人 | `/添加订阅`、`/sub` | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/show [名称]` | 查看当前会话的订阅 | `/查看订阅` | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/deldy 名称` | 取消当前会话的订阅 | `/drop`、`/unsub`、`/删除订阅` | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/change 名称 参数=值` | 修改订阅，例如 time=10 调整轮询间隔 | `/修改订阅`、`/modify` | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/show_all [关键词]` | 群内只查本群订阅，超级用户私聊可查全部 | `/showall`、`/select_all`、`/selectall`、`/所有订阅` | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/rsshub_add` | 从 RSSHub 路由菜单添加订阅，需要服务提供路由 API | — | 群管理、群主或 SUPERUSERS，另需`elf_rss` 普通命令白名单 |
| `/add_cookies 名称 Cookie` | 仅限超级用户私聊配置，不要在群内填写 | `/添加cookies` | SUPERUSERS，另需`elf_rss` 普通命令白名单 / 仅私聊 |
| `/upload_file 磁力或.torrent链接` | 通过 qBittorrent 下载并上传群文件，需要另配下载器 | `/uploadfile` | `elf_rss` 普通命令白名单；仅群聊 |

触发或后台行为：

- 订阅更新后自动推送；本群禁用 elf_rss 或开启安静模式时跳过群推送。

使用说明：

- 群内命令需要 @机器人；订阅管理需要群管理员/群主或 SUPERUSERS。
- 默认 RSSHub 地址 http://127.0.0.1:1200；完整 RSS/Atom 地址也可直接订阅。
- 首次安装不自动创建任何订阅。

实际管理命令直接发送，不带 `/adm` 前缀，内部仍按角色校验。`/adm cmd` 仅查看管理菜单，不执行管理操作；普通命令白名单与管理员角色独立。群开关和安静模式仍可能暂停响应。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-elf-rss)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
