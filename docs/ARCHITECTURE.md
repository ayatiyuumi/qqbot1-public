# 项目架构与源码导航

新手阅读入口：[从零开始读代码](CODE_READING.md)；完整逐文件索引：[SOURCE_INDEX.md](SOURCE_INDEX.md)；
新增插件与公共模块的职责约定：[插件开发说明](PLUGIN_DEVELOPMENT.md)。
模块定位见 [检验摘要缓存](INSPECT_CACHE.md)，协作和维护要求见 [项目规则](../AGENTS.md)。

当前逐文件范围和数量见源码索引；本文按功能解释模块关系，不用历史整理数量代替当前统计。

> 本文以当前源码和 `pyproject.toml` 为依据，不代表已完成线上运行验证。模块导航于 2026-12-26 核对。使用命令见 [主 README](../README.md) 和 [命令与权限](COMMANDS.md)，协作边界见工作区 `AGENTS.md`。

## 1. 系统边界与消息流

```text
QQ 用户 ⇄ NapCat ⇄ OneBot V11 适配器 ⇄ NoneBot2（FastAPI 驱动）
                                         ├─ 命令 / 消息 / notice 响应器
                                         ├─ 白名单预处理与插件业务逻辑
                                         └─ 后台轮询 / 外部服务事件 → QQ 推送

插件 → HTTP API / 模型接口 / 本地文件
     ├─ twitter_monitor → RSSHub（rsshub_launcher 可自动启动）
     ├─ ai_chat 的 GPT-SoVITS 语音 → GPT-SoVITS API（gptsovits_launcher 可启动）
     ├─ bilibili_monitor → B站官方动态接口（不依赖 RSSHub）
     └─ oopz_monitor → oopz-sdk / Oopz WebSocket
```

主要交互入口是 QQ，业务位于 `src/plugins/`。群消息 Web 监控台源码在 `_message_dashboard/`（逻辑名 `message_dashboard`，**当前禁用**）；启用后在同一 FastAPI 服务的
`/message-dashboard/` 提供：事件预处理 → 文字/附件摘要 → 本机 SQLite → 浏览器查询；
附件展开时经 OneBot 按消息 ID 读取，发送框经 OneBot 向已核实的目标群发送纯文字。
监控台还提供全局目录开关和本群即时开关，共用页面鉴权。静态前端无需构建或独立部署。NapCat、RSSHub 和 GPT-SoVITS 是独立运行服务，不是机器人 Python 源码。

`src/bot_core/` 是插件公共基础层。多数模块只提供能力；调试运行层通过显式安装函数注册钩子和命令。

新增运行组件的定位（2026-10-03）：`health.py` 保存进程内阶段观测；`workload.py`
负责任务数量观测和阻塞线程的取消清理；`subscription_queue.py` 提供 B站/X
共同使用的逐群确认队列。`src/runtime_control.py` 注册 NoneBot 权限与执行观测钩子，
由现有 `whitelist` 安装一次。统一业务并发和分钟次数限制已于 2026-10-07 移除。详细边界见
[运行控制文档](RUNTIME_CONTROL.md)。

全插件调试由 `bot.py` 安装公共 `debug_runtime.py`，同时接收 Loguru、标准 logging、
响应器与 QQ API 记录；`debug_trace.py` 隔离调用、脱敏及有限保存，`debug_commands.py`
提供独立于业务插件的 `/debug`。共享健康记录、后台控制器与调度器、AI 和 CC 边界补充
业务阶段。详细行为见 [全插件调试](DEBUG.md)。

2026-10-04：`shared_cache.py` 提供有容量/有效期上限的内存缓存与共享请求，
用于 emojimix 和 comment_analysis；取消最后一个等待者时清理任务，绘图线程结束后才完成清理。
`comment_analysis/client.py` 抓取并分别缓存视频信息、评论与分P弹幕；
`sampling.py` 均匀选样；`analysis.py` 复用上游绘图与现有模型并缓存成功输出；
`handlers.py` 保留独立主动查询入口。`health.py` 的正常跳过记录不计入成功或故障次数。

`workload.py` 的 `Workflow` 为评论分析和 emoji 合成记录完整查询，
通过 `resource_phase` 按实际工作记录类别数量；处理函数用 `use_workflow` 显式
接入执行钩子提供的上下文，缓存命中不记录计算中的数量。所有计数均不限制执行。

- `json_store.py`：统一 UTF-8 JSON 读取和“唯一临时文件 + 原子替换”写盘；
- `interaction_text.py`：为调用方选中的 QQ 交互提示随机补一句颜文字回应，保留完整正文；
  成功、等待和错误由原业务分支指定，混合结果使用中性提示。维护方法见 [交互文案说明](INTERACTION_TEXT.md)。
- `plugin_catalog.py`：统一本地插件发现、名称/历史名称识别、下次加载状态与目录改名；
  QQ 总开关、监控台、群设置、帮助菜单和离线检查共用，不导入业务插件或读取其配置。
- `background.py`：统一长期后台任务的防重复启动、异常回收与停机取消；旧任务的退出清理完成后才允许再次启动。
- `oopz_network.py`：Oopz 监控与独立调试脚本共用的系统 DNS 接入层；为该 SDK 的 WebSocket / HTTP 会话指定解析器，重连后仍生效，不修改全局 aiohttp 设置。
- `launcher_utils.py`、`napcat_process.py`：操作系统跨进程文件锁、有限大小 UTF-8 日志、启动状态文件、NapCat 三种查询结果及按程序路径过滤的 Win32 快照。
- `external_service.py`、`service_runner.py`：RSSHub / GPT-SoVITS 的后台服务身份与就绪检查，以及独立日志转发进程；观测任务随机器人结束，服务与日志进程独立运行。
- `vector_store.py`、`vamana.py`：前者负责 SQLite 向量持久化、索引版本和检索回退；后者只负责内存中的 Vamana 图构建、搜索与图序列化，不调用模型或数据库。
- `search_model.py`：为 Pixiv 作品检索读取模型配置。
- `qq_mentions.py`：保留 QQ 消息中的真实 `@` 与账号；旁听只做本地渲染，AI 请求按需查询本群名片/昵称，失败保留 QQ，转发原群未知时不套用当前群名片。；发送路径用 `message_from_mention_text` 把模型的 @标签转成真实 at 段。
- `share_preview.py`：X、微博、知乎解析共用的 QQ 分享卡片读取、网页元数据提取、目标域名检查与图片下载。
- `parsed_share.py`：平台无关的 `ParsedShare`、链接身份归一化、会话去重与最近视频来源；不改已有回复布局。
- `subscription_digest.py`、`digest_admin.py`：订阅摘要规则、载荷与共享管理员处理，仍通过持久化队列逐群确认。
- `platform_media.py`、`platform_handlers.py`：快手/AcFun/YouTube 的公开元数据与统一预览。
- `media_process.py`、`video_gif.py`、`hls_clip.py`：受限子进程、网络视频下载与局部 HLS 下载、FFmpeg 本地转码、Pillow 字幕。

插件目录外还有以下共享入口：

| 模块 | 职责与导入影响 |
|---|---|
| `src/command_catalog.py` | 全插件公开命令、别名、参数、触发说明；/cmd 与文档生成共用，无响应器副作用 |
| `src/bot_core/help_menu.py` | 分类、插件帮助卡片与参数表格的公开数据结构，图片和文字共用 |
| `src/bot_core/help_image.py` | 分类卡片、插件帮助与表格的 PNG 绘制、像素换行和分页；不读权限或密钥 |
| `src/command_registry.py` | 读 `command_names.json`，提供名称/别名；不注册响应器 |
| `src/admin_console.py` | 按业务名称注册直接管理命令，读取 `admin_roles.json` 并校验角色；`/adm cmd` 菜单由 ai_chat 注册 |
| `src/command_access.py` | 普通命令白名单、帮助可见性和旧插件名兼容 |
| `src/group_settings_access.py` | 后台推送只读群设置文件，不加载插件 |
| `src/proxy_access.py` | 按统一配置/后备候选探测代理端口；被调用时会探测网络 |

## 2. 启动与加载

- `pyproject.toml` 声明 Python `>=3.11,<4.0`（媒体模块使用 `asyncio.timeout`），NoneBot2 `>=2.5.0`、OneBot 适配器 `>=2.4.6` 等依赖；这是版本约束，不是已安装版本清单。
- 在 `qqbot1/` 下执行 `nb run`，由 NoneBot CLI 按项目配置加载 `src/plugins`，另加载内置 `echo`。目录存在不代表运行时全部加载成功。
- 插件 `__init__.py` 是加载入口。拆分插件通过相对导入加载子模块；导入响应器模块时会注册命令或事件处理器。
- `nb run -r` 检测到受监听文件变化时会重启整个进程，内存状态清空，持久化文件保留。未授权重启时按[项目约定](../AGENTS.md)避免触发重载。配置文件的生效方式见[启动说明](../README.md)。
- [工作区模板](../deploy/README.md)中的 `启动QQ机器人.bat` 和项目 `start_all.bat` 都按相对路径调用项目 `.venv/Scripts/nb.exe`，外部服务由 launcher 按配置启动。
- 启动前 `free_listen_port` 只清理本项目占用的监听端口；前台 `nb run` 受 lock 保护。`start_all.bat` 设置 `QQBOT_FORCE_FREE_PORT=1` 可强制结束旧实例。
- `napcat_launcher` 在后台检查 Bot 连接：已有 QQ 进程时最多等待 15 秒重连，仍未连接则检查本项目同账号的注入器；查询失败不会启动。辅助进程在跨进程锁内二次检查并准备 UTF-8 控制台。编码监视器有单实例锁，三分钟内只用 Win32 快照检查本项目；二维码监视在连接成功 / 关闭时结束。
- `rsshub_launcher` 使用工作区根下 `rsshub-server/`，把选中的出站代理传给独立 Node 进程。`gptsovits_launcher` 通过 `GPT_SOVITS_DIR` / `GPT_SOVITS_PYTHON` 定位独立语音环境。

## 3. 插件分层

本地目录状态见[插件与命令](../README.md#三插件与命令)，完整入口见[命令与触发参考](COMMAND_REFERENCE.md)。
下表按功能和接入方式分组，部分互动插件也属于社区包。`game_party` 与 `message_dashboard` 对应两个带下划线的禁用目录。

| 分组 | 插件 |
|---|---|
| AI / 内容服务（3） | `ai_chat`、`chat_summary`、`image_store` |
| 链接解析（13） | `bilibili_parser`、`douyin_parser`、`video_description_parser`、`xiaohongshu_parser`、`xianyu_parser`、`xiaoheihe_parser`、`github_parser`、`gitee_parser`、`pixiv_parser`、`x_parser`、`weibo_parser`、`zhihu_parser`、`byr_parser` |
| 媒体解析与处理（5） | `kuaishou_parser`、`acfun_parser`、`youtube_parser`、`video_gif`、`bilibili_shot` |
| 订阅 / 状态推送（4） | `bilibili_monitor`、`twitter_monitor`、`steam_monitor`、`oopz_monitor` |
| 互动（11） | `poke_back`、`repeat_machine`、`shut_up`、`fortune`、`who_at_me`、`antirecall`、`follow_withdraw`、`bot_info`、`pick_one`、`hitokoto`、`answer_book` |
| 群协作（6） | `game_party`、`reminders`、`group_knowledge`、`morning_news`、`group_quotes`、`quote_quiz` |
| 查询与收藏（10） | `weather`、`oil_price`、`gold_price`、`traffic_limit`、`holiday`、`today_history`、`hot_search`、`exchange_rate`、`translate`、`private_bookmarks` |
| 启动 / 管理（7） | `napcat_launcher`、`rsshub_launcher`、`gptsovits_launcher`、`plugin_manager`、`whitelist`、`group_settings`、`htmlrender_soft_shutdown` |
| 日语学习（1） | `moji_dict` |
| 教学示例（1） | `web_demo` |
| 消息监控（1，当前禁用） | `message_dashboard`（目录 `_message_dashboard`） |
| 社区包接入（18） | `anime_trace`、`pic_search`、`wordcloud`、`memes`、`elf_rss`、`emojimix`、`comment_analysis`、`fortune`、`who_at_me`、`antirecall`、`follow_withdraw`、`tarot`、`flo_luck`、`nbnhhsh`、`boardgame`、`multincm`、`what2eat`、`fabing`。名称映射见 `src/community_plugins.py`，配置见[接入说明](COMMUNITY_PLUGINS.md)。`antirecall` 默认全关（opt-in） |

## 4. 拆分模块地图

以下路径相对 `src/plugins/`，列出的模块均为 `.py` 文件，另各有 `__init__.py`。职责明确时可直接定位目标模块。需要确认配置、依赖或注册关系时查插件 README 和入口导入列表。

| 插件 | 模块及职责 |
|---|---|
| `ai_chat` | `config` 配置/状态/记忆/人设；`handlers` 命令与对话；`llm` 模型请求；`tts` 语音（可配曼波参考音频）；`vision` 识图；`group_context` 群聊旁听；`group_diary` 近日摘要；`group_roster` 口头档案；`message_parser` 组织输入，`message_forward`、`message_images`、`message_wait` 各管转发、图片和等待提示，`history_format` 与 `history_store` 处理历史记录格式与增量存储，`reply_markers` 和 `web_results` 处理模型回复；`qq_faces` + `qq_face_catalog.json` 表情回应；`slang_match` + `slang/` 按需梗库 |
| `antirecall` | `settings` 同步群授权，`segments` 恢复允许复发的消息段，`handlers` 只匹配同一机器人、群、作者及消息编号的撤回 |
| `chat_summary` | `config` 配置；`context` 群聊缓存；`handlers` 总结触发 |
| `image_store` | `config` 配置；`handlers` 图库命令；`storage` 管理文件和文字匹配，`search` 合并语义与文字排名，`indexing` 在保存时复查图片状态；`ocr` 文字识别；`describer` 图片描述生成；`meme` 表情制作；`embeddings` 向量模型与图库索引协调，共用 `src/bot_core/vector_store.py` 存储向量和 Vamana 图 |
| `bilibili_parser`、`douyin_parser`、`video_description_parser`、`xiaohongshu_parser`、`xianyu_parser` | `config` 配置；`parser` 抓取解析；`handlers` 事件/回复 |
| `xiaoheihe_parser` | `config`、`parser`、`handlers`，另有 `signing` 请求签名 |
| `github_parser`、`gitee_parser` | `config` 配置；`api` 仓库信息；`summary` AI 总结；`screenshot` 网页截图；`handlers` 事件/回复 |
| `x_parser`、`weibo_parser`、`zhihu_parser` | `parser` 链接识别与内容获取；`handlers` 自动响应；共用 `src/bot_core/share_preview.py` 读取 QQ 分享卡片、网页元数据和安全下载图片 |
| `kuaishou_parser`、`acfun_parser`、`youtube_parser` | `handlers` 平台识别；复用 `platform_media` 抓取和 `platform_handlers` 回复，不导入整套第三方解析插件 |
| `video_gif` | `handlers` 选择引用/最近视频来源，调用共享 `video_gif` / `hls_clip`；无生产数据文件 |
| `byr_parser` | `parser` 识别文章地址、GBK 网页正文与登录附件；`handlers` 自动响应；通过 `BYR_COOKIE` 读取当前账号可访问的帖子 |
| `pixiv_parser` | `config` 限制与代理；`parser` 作品信息和图片；`handlers` 链接识别/回复；`search` 标签接口与选号状态；`llm` 自然语言搜索工具调用；`image_search` 附图反查 Pixiv 候选 ID；`search_handlers` 搜索命令与自然语言入口 |
| `moji_dict` | `__init__` 注册查词；`client` 搜索/详情 API；`card` 图片词卡；`words` 本地随机词表 |
| `emojimix` | `__init__` 加载社区包并销毁上游原响应器；`handlers` 注册本地命令/直接组合入口并恢复资源上下文；`client` Emoji Kitchen 组合解析、图片下载与验证、阶段占位、缓存与共享请求 |
| `comment_analysis` | `__init__` 加载社区包并停用上游自动视频响应器；`handlers` 本地主动查询；`client` 视频/评论/弹幕抓取；`sampling` 均匀选样；`analysis` 词云与可选 AI 分析，复用上游绘图，本地管理词云/模型缓存 |
| `napcat_launcher` | `__init__` 连接检测、启动、二维码提示；`console_utf8` 终端编码辅助 |
| `steam_monitor` | `config` 配置/原子记录；`api` 接口；`steamid` ID 转换；`card` 卡片绘制；`animation` 动态通知卡；`group_status` 本群游戏状态整理；`transitions` 状态判定/目标；`monitor` 投递/状态与入库轮询；`image_cache` 有限缓存；`handlers` 命令/生命周期 |
| `twitter_monitor` | `config` 配置；`feed` 拉取解析；`names` 账号/显示昵称解析与重名检查；`user_search` X 用户搜索与公开资料；`forward` 转发构造；`handlers` 命令/轮询 |
| `bilibili_monitor` | `config` 配置/状态；`api` 用户搜索与动态解析；`forward` 图片/群推送；`handlers` 命令/轮询 |
| `oopz_monitor` | `config` 配置；`client` SDK 连接与事件推送；共用 `bot_core/oopz_network.py` 使用系统 DNS |
| `_game_party`（逻辑名 `game_party`） | `config` 配置/持久化；`handlers` 组队命令与后台清理 |
| `reminders` | `config` 配置/持久化；`time_parser` 中文时间解析；`handlers` 命令/自然语言/后台轮询 |
| `group_knowledge` | `config` 配置/持久化/检索；`handlers` 命令/自然语言 |
| `morning_news` | `config` 模型与冷却；`push` 本群定时（默认关）；`handlers` `/早报` 与 `/早报推送` |
| `weather` | `config` 上次城市；`client` wttr.in；`handlers` `/天气` |
| `oil_price` | `config` 上次地区；`client` 主源/备用；`handlers` `/油价` |
| `gold_price` | `client` 行情/金店/银行/回收；`handlers` `/金价` |
| `traffic_limit` | `rules` 京政发〔2026〕5号轮换；`handlers` `/限行` |
| `holiday` | `calendar` 法定假与节日；`handlers` `/假期` |
| `group_quotes` | `store` 本群语录；`handlers` `/语录` `/语录加` `/语录删` |
| `quote_quiz` | `handlers` 群聊答题入口，`store` 投稿和授权，`history` 只读本群获准记录，`questions` 出题，`cards` 画题卡，`game` 计时判分 |
| `pick_one` | `pick` 抽人/选项/数字；`handlers` `/抽人` |
| `today_history` | `client` 维基当天大事；`handlers` `/历史上的今天` |
| `hot_search` | `client` 微博/百度热搜；`handlers` `/热搜` |
| `hitokoto` | `client` Hitokoto；`handlers` `/一言` |
| `answer_book` | `book` 本地短答；`handlers` `/答案之书` |
| `exchange_rate` | `client` Frankfurter；`handlers` `/汇率` |
| `translate` | `client` 公开翻译接口；`handlers` `/翻译` |
| `bot_info` | `handlers` `/botinfo`：延迟、已加载插件数、当前人设 |
| `group_settings` | `config` 配置/持久化/跨插件接口；`handlers` 命令/run_preprocessor/后台清理 |
| `plugin_manager` | `__init__` 加载；`handlers` 角色校验、聊天参数、批量开关和回复；目录操作共用 `bot_core/plugin_catalog` |
| `_message_dashboard`（逻辑名 `message_dashboard`，当前禁用） | 同上模块：`config`、`recorder`、`normalize`、`store`、`sending`、`media`、`plugin_control`、`web`、`static/` |

其余插件目前主要实现仍在 `__init__.py`：`gptsovits_launcher`、`poke_back`、`repeat_machine`、`rsshub_launcher`、`shut_up`、`web_demo`、`whitelist`。

2026-10-06 的插件结构整理将目录发现和改名收敛到 `bot_core/plugin_catalog.py`。
插件仍保持 `src/plugins/` 的第一层布局，保留 NoneBot 扫描和 `_` 前缀开关方式。
插件管理入口只负责权限、参数及回复；公共模块检查真实入口、受保护名称、目录冲突和最终路径。
目录操作在进程内串行完成，避免 QQ 与 Web 同时修改同一目录。

### 共用模块的调用边界

| 要修改的行为 | 首先阅读的文件 | 各插件保留的决定 |
|---|---|---|
| 识别 QQ 消息和附件 | `bot_core/qq_segments.py`、`qq_mentions.py`、`qq_image.py` | 字符串是否当作 CQ、能否使用引用图、下载来源与上限。私聊收藏只读明确提供的材料 |
| 回复、合并转发和临时文件 | `bot_core/qq_outbound.py`、`qq_files.py` | 文字和图片是否分开发、失败后能否重试。上传完成后才清理临时文件 |
| 查询与设置 | `bot_core/query_session.py`、`runtime_settings.py`、`group_policy.py` | 冷却时长、上次查询的保存时机、需要显式开启的插件 |
| 网址与分享卡片 | `bot_core/share_card.py`、`share_identity.py`、`share_preview.py` | 各站的有效域名、作品编号、可见范围和媒体类型 |
| 模型选择和搜索结果 | `bot_core/search_model.py`、`tool_search.py` | 明确选择的命令、消息内容、工具调用次数、返回的信息范围 |
| 订阅与数据 | `bot_core/subscription_config.py`、`subscription_queue.py`、`json_store.py`、`sqlite_store.py` | 游标意义、订阅关系、确认位置与数据迁移条件 |
| 本地网页与调试 | `bot_core/private_web.py`、`debug_trace.py` | 消息面板、表情审核页各自的授权与路由。群撤回事件只记录诊断元数据 |

表中共用文件相对 `src/`。在[源码索引](SOURCE_INDEX.md)中可按文件名查找函数。入口保留既有插件名和命令，只有需要时才调用共用模块。

## 5. 跨插件关系与权限边界

- `chat_summary`、`github_parser`、`gitee_parser`、`image_store`、`pixiv_parser` 复用 `ai_chat/models.json` 中的模型配置。`pixiv_parser` 通过 `bot_core/search_model.py` 读取搜索配置。
- `plugin_manager` 用目录加/去 `_` 前缀控制下次加载，重启生效；不是运行时卸载。关闭 `ai_chat` 后，上述固定配置路径可能失效，依赖功能会失败或降级；不要假设其他插件完全独立。
- 普通聊天的长期记忆按会话保存。私聊各自一份，群里的自然对话共用本群历史，切换模型后继续使用原有记忆。系统人设和近期群上下文只随请求使用。`ai_chat/group_context.py` 和 `chat_summary/context.py` 各自维护近期缓存。
- `/聊天模型 切换` 经 `admin_console.py` 校验 `ai_memory` 角色，再保存全局选择。自然对话和启用时的免 @ 续话读取该选择。带内容的 `/think`、`/voice`、独立识图和其它插件仍按各自的模型选择逻辑运行。
- `/grok`、`/gemini` 等动态模型命令直接从本条命令参数构造单条用户消息，包含文字与直接附图。它们跳过普通聊天的记忆、引用与工具路径，回复也不进入 AI 近期上下文。
- `/think` 展示的台词来自最终回答的 `[THINK:…]` 标记，按会话保存在进程内。普通回答会去掉标记，模型接口返回的内部推理字段与这条展示路径分开。
- `shut_up` 的特定消息处理可能阻止后续 AI 回复。改响应器优先级、阻断逻辑时需要一起考虑，不能只看单个插件。
- `whitelist` 按插件控制斜杠命令；缺失条目或空列表表示开放，非空表示仅名单用户可用。它不是覆盖自然对话、链接解析、notice 和后台推送的全局访问控制。
- 管理命令去掉 `/adm` 前缀，通过 `src/admin_console.py` 内部路由分派；`/adm cmd` 只查看管理菜单；`ai_memory`、`plugin_manager`、`subscriptions`、`group_settings` 角色来自 `src/admin_roles.json`，空列表拒绝。旧插件 `admins` 不再授权，QQ 群主身份也不自动授权。`shut_up/config.json` 的撤回名单仍独立。
- `group_settings` 的 `run_preprocessor` 只处理群消息，先检查禁用，再按插件允许名单处理安静模式；不是所有斜杠命令都放行。notice 不经过这一检查，所以不能声称回戳会被静音。后台推送（steam_monitor / twitter_monitor / bilibili_monitor / oopz_monitor）调用 `src/group_settings_access.py` 检查安静和禁用；reminders 只检查禁用。读取失败按无设置处理，不依赖插件是否已加载。详见该插件 README。
- 帮助菜单属于展示层；隐藏某条命令不能代替执行时的权限检查。
- `_message_dashboard`（启用后）在事件预处理阶段保存收到的群消息副本，不占用响应器优先级，也不改变消息。
  因此白名单/按群设置拦截后的指令仍有接收记录；页面的“指令”是命令前缀分类，不表示执行结果。
  默认仅本机直连可访问；配置访问令牌后所有 API 请求都需要 Bearer 令牌，不复用 QQ 命令白名单。
  令牌同时授权查看记录、按需读取附件、向 Bot 当前所在群发送纯文字，以及全局/本群插件管理。发送先保存唯一请求编号，
  超时或中断时记录为结果未知且不自动重试，避免重复发送；图片代理只允许受限的 QQ 图片域名。
  **当前目录带 `_` 前缀，默认不加载；勿按“监控台一定在跑”排查日志。**

## 6. 配置与数据

| 类别 | 位置与注意事项 |
|---|---|
| 框架 / 环境配置 | `.env.prod`，含密钥或登录凭证，修改后按需重启 |
| 模型连接配置 | `src/plugins/ai_chat/models.json`，含真实 API Key，禁止公开 |
| 普通聊天模型选择 | `src/plugins/ai_chat/data/chat_model.json`，只保存模型命令名。恢复内置顺序时保存 `null` |
| 人设 | `ai_chat/personas/<id>.txt` 各写各的角色正文；`persona_state.json` 记全局当前项和按群覆盖；自然对话与语音使用，指令聊天不注入人设 |
| 命令名 / 管理角色 | `src/command_names.json` 改名需重启；`src/admin_roles.json` 每次权限检查重读 |
| 统一出站代理 | `.env.prod` 的 `OUTBOUND_PROXY_PRIMARY` / `OUTBOUND_PROXY_FALLBACK`，仅已接入共享模块的功能使用 |
| 插件设置 | 各插件 `config.py` 常量或 `config.json`，热读规则以实现为准 |
| 持久化状态 | AI 聊天记忆使用 `data/ai_chat.db`，订阅状态和 Steam 绑定、缓存等按各插件的文件保存 |
| 临时 / 二进制 | 插件 `data/`、`ai_chat/voice_tmp/`、`voice_ref/`，阅读架构不需要扫描 |

当前 `.gitignore` 已排除环境文件、`ai_chat/models.json`、多种运行状态、缓存和日志；不是所有配置或改名后的数据路径都自动覆盖。公开代码前仍应检查实际跟踪状态；仅有 `.gitignore` 不会自动移除已经纳入版本控制的敏感文件。

需要写回的核心 JSON 数据均通过 `src.bot_core.json_store.atomic_write_json` 原子保存。插件仍负责验证各自的数据结构和决定损坏文件的降级方式，公共层不吞异常，也不猜业务默认值。

2026-10-07 的状态与取消修复：AI 记忆保存生成独立规范化快照，保留在途会话引用；
提醒先保存候选状态再替换内存，并用原记录身份保护取消后复用的编号。监控台发送在
SQLite 占位阶段取消时等待收尾，只更新本请求新建的回执；已开始调用 QQ 而结果不明时
仍记录为 `unknown`，不自动重发。`workload.Gate` 已改为纯任务观测，不读取旧限流规则；
后台群夜间判断统一使用 UTC+8。详细阅读路径见 [代码学习文档](CODE_READING.md#12-最近改动怎样从源码看懂)，
历史验证范围见 项目优化记录（本地报告，未随源码发布）。

Twitter 监控的 `config._proxy()` 已于 2026-09-28 补齐 `first_available_proxy` 导入，
修复发送前读取代理的 `NameError`，并验证了 RSS 抓取与实际图片下载。
运行中的机器人需重启加载修复；完整群发送仍需在测试群验证。
排查位置与影响详见 [Twitter 监控 README](../src/plugins/twitter_monitor/README.md)。

## 7. 修改与验证建议

2026-10-08 的逐插件边界检查在19个插件中修复了已复现问题，并修复外部服务启动器的
停止标记竞态。存图、知识、组队和群设置的修改先保存候选状态，再提交内存。Oopz 清理完成前保留原任务，服务启动器在
拒绝重复启动时保留停止标记。卡片解析先检查结构，JSON正文保留原文，多页Pixiv先检查
分级再补取真实页面列表；群总结在长度预算内优先选择最新话题。逐项触发、修复与验证
范围见 插件审查记录（本地报告，未随源码发布）。

1. 根据修改目标定位模块，按需参考插件 README，沿用适合新手的逐段注释。
2. 修改命令时同步检查帮助菜单、白名单归属和插件自身管理员检查。
3. 按影响范围做语法检查和相关回归。直接导入插件会注册响应器，相关测试在隔离副本中分模块运行，见[测试说明](../tests/README.md)。
4. 开发和验证可按需实测 Grok API，隔离其他模型回退。文档检查无需启动机器人。NapCat 登录、真实 QQ 收发、后台推送与其他外部服务联调须另有授权。
5. `.venv/`、`node_modules/` 是依赖，不属于日常架构扫描范围；重构前的历史插件备份已清理，以 `src/plugins/` 为准。

## 8. 命令说明的单一来源

`src/command_catalog.py` 只保存公开的描述，不导入业务插件、读取密钥或注册命令。
`ai_chat/handlers.py` 把当前角色、普通白名单、目录状态、已加载模型命令名传给它，
普通 `/cmd` 和管理 `/adm cmd` 分别按白名单与角色筛选，再按插件/分类选择；`/help` 用分类卡片概览功能。
`bot_core/help_menu.py` 提供共用数据；`bot_core/help_image.py` 绘制分类目录、插件帮助卡片和参数表格。
指定分类时显示插件导航，指定插件时展开详情，`全部` 直接展开所有可见入口。末尾加 `文字` 可复制，图片失败回退对应文字。

`scripts/check_command_catalog.py` 用 Python 语法树逐个核对本地插件的注册名称、
别名和管理员路由角色；不进入 data、运行时或依赖目录。
社区包主命令另外使用 `scripts/check_community_plugins.py --check-search` 在隔离环境实际加载后核对。
`scripts/sync_command_docs.py` 生成全部插件 README 的标记小节、主 README 的速查表和
[完整参考](COMMAND_REFERENCE.md)，保留配置、依赖和排错的手写部分。修改清单后运行同步，
再用 `--check` 或 `tests/test_command_catalog.py` 确认文档没有滞后。

### 社区互动插件

- `fortune`、`who_at_me` 等社区包的命令前缀与实际匹配方式在 `command_catalog.py` 声明。`_Viewer` 使用本次查看者的群身份、管理员角色、白名单和插件开关筛选条目。显示菜单不会授予执行权限。
- `antirecall` 走 `group_settings` 的 opt-in（`OPT_IN_PLUGINS`），**默认全群关闭**。
