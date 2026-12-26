# 本地测试代码阅读说明

测试给某一行为设定输入和环境，再核对输出、调用顺序及状态变化。用例名称和断言说明需要保留的边界，业务约定不清时可对照对应模块的 README 和源码。
Python 测试模块和前端脚本的文件数见[源码索引](../docs/SOURCE_INDEX.md)。实际运行的用例数以测试结果为准。

`unittest.TestCase` 用于同步用例，`IsolatedAsyncioTestCase` 给异步用例各自建立事件循环。
`setUp`/`tearDown` 配对准备、恢复状态；`patch` 临时替换配置、网络、模型和消息接口。
断言失败表示这个输入下的约定被打破，并不自动说明外部平台当前不可用。

## 先按功能定位

| 功能 | 测试入口 | 重点检查 |
|---|---|---|
| QQ 附件和收藏 | `test_qq_image.py`、`test_private_bookmarks.py`、`test_ai_chat_message_parser.py` | 图片来源、大小限制、转发层数、文字中的 CQ 代码、失败及取消 |
| 缓存和原子写入 | `test_sqlite_lifecycle.py`、`test_json_store.py`、`test_ai_chat_sqlite_store2.py` | 只读访问、延迟提交失败、同秒备份、事务回滚和重试 |
| 图库与相似检索 | `test_image_store_indexing.py`、`test_vector_store.py` | 索引中途删除、按用户过滤、同分次序、旧图失效和损坏回退 |
| 防撤回 | `test_antirecall.py`、`test_debug_trace.py` | 群开关、发送者和消息编号、缓存清除、撤回正文不入诊断记录 |
| 模型配置与聊天匹配 | `test_ai_chat_model_routing.py`、`test_content_summary.py`、`test_ai_chat_matching.py` | 缺密钥、模型顺序、表情标注与梗词边界 |
| 媒体下载 | `test_video_gif_source.py`、`test_hls_clip.py` | 引用优先级、大小限制、超时与临时文件 |
| 维护脚本 | `test_maintenance_scripts.py`、`test_compat_wheel.py` | 合成安装包校验、索引和命令文档、模拟 Steam 诊断 |
| 页面状态和权限 | `test_dashboard_session.cjs`、`test_dashboard_health.cjs`、`test_sticker_audit_page.cjs` | 退出后清屏、旧请求晚返回、预览释放和保存失败 |
| 查询与配置 | `test_query_session.py`、`test_runtime_settings.py` | 会话隔离、冷却、损坏文件和保存失败、配置读取顺序 |
| 群开关与后台推送 | `test_group_switch_private.py`、`test_group_push_settings.py` | 群号校验、管理员检查、防撤回同步、跨午夜和单次快照 |
| 链接与转发 | `test_share_card.py`、`test_qq_outbound.py`、`test_x_metadata.py` | 卡片字段顺序、嵌套深度、群聊与私聊发送、单帖和搜索元数据 |
| 管理角色与直接业务入口 | `test_admin_console.py` | 空名单默认拒绝、最长子路由匹配、个人/管理清除与人设查看/切换分流 |
| 帮助权限与展示 | `test_ai_chat_help.py`、`test_command_catalog.py` | 普通与管理菜单分离、分类查询不放宽权限、清单与生成文档一致 |
| 猜群友 | `test_quote_quiz.py`、`test_quote_quiz_history.py`、`test_quote_quiz_game.py`、`test_quote_quiz_dispatch.py` | 六种玩法、真实题卡、临时 ChatRecorder 表、授权和撤回、计时结算、真实 NoneBot 分发与模拟 QQ API |
| 菜单发送 | `test_ai_chat_menu_delivery.py` | 文字后缀、渲染无结果、页内回退、CQ 字面文字和任务取消 |
| 个人与管理清除 | `test_ai_chat_memory_commands.py`、`test_clear_command_registration.py` | 角色分流、改名复用、群和成员选择、操作别名、无效参数不写入 |
| 语音和独立生图 | `test_ai_chat_media_commands.py`、`test_plugin_audit_content.py` 的 `VoiceCleanupTests` | 文字先发、语音上传与清理、引擎切换、参考图、取消和错误提示 |
| AI 人设文件与切换 | `test_ai_chat_persona.py` | 各人设独立加载、按群覆盖、损坏状态回退、真实千花正文只读加载 |
| 图片帮助菜单 | `test_help_image.py` | 真实 PNG 绘制、像素分页、长参数续页、原文逐字符保留 |
| AI 提示、记忆和消息表情 | `test_ai_chat_thinking.py`、`test_ai_chat_qq_faces.py` | 提示文字/引用参数、清除范围、模型标记不进入回复与记忆 |
| 普通聊天切换与独立提问 | `test_ai_chat_command_images.py` | 维护者权限、模型选择保存与恢复、切换后的普通聊天路由、独立请求只含当条内容 |
| 接口思考与 `/think` | `test_ai_chat_model_thinking.py` | 模拟接口参数、普通回复移除标记、直接发送角色台词、内部推理不进入 QQ 或聊天记忆 |
| 引用、转发与图片整理 | `test_ai_chat_message_parser.py` | 转发接口兼容与截断、递归上限、异常卡片、跨消息图片额度和附件顺序、命令与改图的引用范围 |
| QQ 提及账号与消息解析 | `test_ai_chat_mentions.py` | 原始消息与命令中的 @、群名片/QQ、重复查询与失败回退、引用/转发作者、旁听记录和真实模型输入 |
| AI 并发记忆保存 | `test_ai_chat_concurrent_memory.py` | 不同会话在途引用保留、首次会话写入、规范化快照与历史上限 |
| 聊天模型选择 | `test_ai_chat_model_routing.py` | 同名配置、空白字段、手动选择、备用顺序、切换权限、识图和生图的模型选择 |
| 独立模型命令 | `test_ai_chat_model_commands.py` | 用合成配置核对实际注册数量、命令绑定、文字分段、生图失败和取消后恢复旁听 |
| 自然聊天与续话 | `test_ai_chat_message_rules.py`、`test_ai_chat_followup.py` | 命令前缀、引用与提及、文件回执、表情、续话窗口、旁听和模型参数 |
| 连发消息合并 | `test_ai_chat_burst_lifecycle.py` | 机器人账号隔离、首条失败后接手、等待时取消、跨批次、慢图去重、原图缺失和引用末条 |
| 群旁听与续话 | `test_ai_chat_context_render.py`、`test_ai_chat_own_send.py` | 历史排重、同名判断、图片占位、队列淘汰、发送回声与私聊账号隔离 |
| 图片追问 | `test_ai_chat_context_images.py`、`test_ai_chat_recent_image.py` | 地址过滤、私聊容量与时限、群内普通图筛选和描述回填 |
| 群摘要与清除 | `test_ai_chat_group_diary.py`、`test_ai_chat_sqlite_store2.py`、`test_ai_chat_memory_commands.py` | 旧摘要迁移、读写失败、按群提交、重启后去重和管理命令回执 |
| 聊天工具调用 | `test_ai_chat_tool_rounds.py` | 搜索与读页顺序、首轮参数、失败标记阻止后续工具和错误摘要写入 |
| 回复内容与记忆 | `test_ai_chat_reply_outcomes.py` | 模型自带人设、角色想法、占位句、表情配文、清除期间的历史和话题记录 |
| 回复任务与发送顺序 | `test_ai_chat_response_lifecycle.py` | 空消息与人设保护、取消提示和绘图、图文同时失败、群聊与私聊发送后的动作 |
| 图文发送与绘图确认 | `test_ai_chat_delivery.py` | 图文并行、分段引用、私聊和合并群聊、确认过期、异常与取消后的任务清理 |
| 聊天与发图历史 | `test_ai_chat_history_turns.py` | 群聊说话人、合并消息编号、图文送达后补记、临时 SQLite 读回、在途清除与跨群隔离 |
| 表情采集与复核 | `test_ai_chat_sticker_ingestion.py` | 临时图库、并发查重、待审容量、判定重试、补标取消与人工改标保护 |
| 表情检索与配文 | `test_ai_chat_sticker_ranking.py`、`test_ai_chat_contextual_sticker.py` | 短名和图中文字、向量分数、相近候选轮换、异常判定与配文回退 |
| 表情发送与引用 | `test_ai_chat_sticker_delivery.py` | 路径失败后发字节、途中禁用、使用次数、群聊私聊隔离和引用改标 |
| 头像表情 | `test_meme_commands.py`、`test_avatar_meme.py`、`test_poke_avatar_meme.py`、`test_ai_chat_avatar_meme.py` | 命令分流、模板权限、冷却、头像顺序、回戳与 AI 发图 |
| 表情图库与审核页 | `test_ai_chat_sqlite_store.py`、`test_sticker_audit.py` | 迁移回滚、损坏行写入保护、使用统计、改标页鉴权和批量补标 |
| 表情管理命令 | `test_ai_chat_sticker_commands.py` | 管理路由、改标别名、权限拒绝、启用禁用及写入失败 |
| 命令集中改名 | `test_command_registry.py` | 名称与别名规范化、非法名称回退 |
| 本地 JSON、后台协程 | `test_json_store.py`、`test_background.py` | 临时文件原子更新、重复启动、取消后的 finally 清理 |
| 插件目录与 QQ/Web 开关 | `test_plugin_catalog.py`、`test_command_boundaries.py` | 单层发现、历史名称、内置 echo、目录数据保留、并发改名、保护范围与接口权限 |
| 任务观测和运行钩子 | `test_runtime_workload.py`、`test_runtime_hooks.py`、`test_phased_workload.py`、`test_x_parser_parallel.py` | 同用户/同群连续请求、真实推特并行分发、阶段观测、重复帖去重、取消/发送后的收尾；下载期间的 B站链接/短链/卡片预览 |
| 后台停止与旧限流配置退役 | `test_runtime_lifecycle_regressions.py`、`test_background.py` | 旧任务清理期间禁止重启、重复停止与取消、旧配置及其编码不影响自由并行 |
| 后台群设置与时区 | `test_group_push_settings.py` | UTC+8 夜间判断、一次检查只读一份设置、损坏单群记录容错 |
| 分享去重与公开预览 | `test_parsed_share.py`、`test_platform_previews.py` | 短链与作品身份、不同会话隔离、失败不记已发送、公共流程衔接 |
| B站视频、直播与用户主页 | `test_bilibili_parser_errors.py`、`test_bilibili_parser_live.py`、`test_bilibili_parser_space.py` | 不可访问原因、直播间地址与房间卡片、用户空间链接和资料卡 |
| 论坛、仓库、社交与视频号 | `test_byr_parser.py`、`test_gitee_parser.py`、`test_social_link_parsers.py`、`test_video_description_parser.py`、`test_xianyu_parser.py` | 编码、公开元数据、登录页回退、损坏输入、闲鱼短链与商品字段 |
| HLS 与视频 GIF | `test_hls_clip.py`、`test_media_features.py` | 覆盖区间、下载/输出上限、FFmpeg 实际转码、子进程超时与取消 |
| 图库与近邻检索 | `test_image_vectors.py`、`test_vector_store.py` | 群/用户隔离、向量模型切换、持久化、精确与图索引搜索 |
| 图库图片取得与回退 | `test_image_store_image_fetch.py` | 图片段自带引用优先、QQ 接口 15 秒超时、接口返回 file/url 与重复引用去重 |
| Pixiv 搜索与选号 | `test_content_search.py`、`test_plugin_audit_parsers.py` | 普通作品筛选、个人清单隔离、作品 ID 与清单序号、受限或缺少分级时停止读取 |
| SauceNAO 密钥读取 | `test_content_search.py` | 临时 dotenv 加载、系统环境优先、框架配置回退、空值和未初始化提示 |
| 群聊安静模式 | `test_shut_up_quiet_mode.py` | 引用撤回允许主动触发，自动复读受安静模式限制 |
| 社区接入、缓存与共享工作 | `test_new_community_plugins.py`、`test_community_boundaries.py`、`test_community_optimizations.py` | 真实注册、空配置、缓存过期、并发共享、分阶段重试 |
| MOJi、提醒时间 | `test_moji_dict.py`、`test_reminder_time_parser.py` | API 数据整理、回复内容、固定北京时间下的时间/周期解析 |
| B站/X 监控 | `test_bilibili_monitor.py`、`test_twitter_monitor.py`、`test_twitter_user_search.py` | 动态提取、受控发送、风控回退、昵称资料结构 |
| Steam 监控与卡片 | `test_steam_monitor.py`、`test_steam_network.py`、`test_steam_features.py` | 开始/结束确认、重启与部分发送、失败缓存、真实 Pillow 卡片 |
| 订阅队列与摘要 | `test_subscription_queue.py`、`test_subscription_digest.py`、`test_monitor_delivery_integration.py` | 先落盘、逐目标确认、退订代次、安静模式、部分成功与失败重试；推特异常 Unicode 的解析、队列保存与发送确认 |
| NapCat/外部服务 | `test_napcat_launcher.py`、`test_launcher_services.py` | 实例识别、隐藏 CMD 编码、跨进程锁、重复启动、Windows 延迟连接拒绝与服务观测 |
| Oopz 网络接入 | `test_oopz_network.py` | 真实 SDK/aiohttp 的 DNS 与连接层协作，测试不登录账号 |
| 监控台后端 | `test_message_dashboard.py` | SQLite 查询、访问控制、消息段预算、发送回执及插件开关 |
| 提醒与网页发送持久化 | `test_reminders_dashboard_persistence.py` | 写盘失败保留提醒旧状态、周期推进落盘、取消后的提醒身份、占位取消收尾与回执归属 |
| 监控台前端 | `test_dashboard_plugins.cjs`、`test_dashboard_health.cjs` | 主动安排异步返回顺序、保存中按钮锁定、7 列健康数据、退出后清理 |

消息面板可在隔离副本中执行 `python scripts/check_runtime_dashboard.py`。需要已安装的 Playwright 浏览器。脚本用临时 SQLite 文件和进程内的 ASGI 请求模拟健康数据，检查桌面与窄屏布局、长错误名、凭证失效后的清理。无需启用正式面板插件。

## 怎样看替身与真实验证的边界

多数网络与 QQ 调用由替身接住，可以断言“没有调用”“只调用一次”“参数是指定群号”。
渲染测试实际用 Pillow 打开图片，部分媒体测试实际执行 FFmpeg；启动器的进程测试使用
临时路径和替身程序。这些验证与真正启动 QQ、登录平台、调用模型是不同范围。

前端回归使用 Node 内置 `vm` 执行生产脚本。最小 DOM 替身记录子元素、文字与事件，
并拒绝 `innerHTML`；手动控制 Promise 完成顺序能稳定重现切群后的迟到结果。
它能验证脚本行为，像素外观则应查看实际浏览器或图片预览。

## 如何选择和运行测试

独立模型命令测试通过 `model_fixtures.py` 在导入时提供合成配置，生图转发测试模拟本地转换程序。无需为测试填写真实密钥或启动外部网关。

- 小改验证对应行为，修改插件时覆盖相关模块、权限和异常分支。共享存储、并发、模型路由、注册机制或关键接口变化时扩大覆盖，必要时分模块完成全量回归。
- 导入插件可能注册响应器。涉及导入或完整回归时，在监听范围外的隔离副本运行。仅复制源码、前端文件、公开文档与依赖声明。用例自行准备数据，真实环境文件、模型配置、角色、聊天历史、订阅、Cookie 和数据库留在原项目。
- 单元测试每次运行一个短模块，显式设置 120–180 秒超时。下例在隔离副本根目录用原项目的解释器执行，超过 150 秒中止该次测试。换模块时替换末尾的文件名。

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -B -c "import subprocess, sys; subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests', '-t', '.', '-p', sys.argv[1], '-v'], check=True, timeout=150)" 'test_ai_chat_wait_hint.py'
```

`-t .` 让模块统一使用 `tests.*` 包名。部分测试复用 `tests.test_new_community_plugins` 的夹具，省略它可能导致插件重复注册。

## 联网和验证范围

开发和验证可按需直接或批量调用 Grok API，无须逐次确认。使用测试数据，凭证通过现有安全配置提供，避免写入测试副本、日志或报告。若调用链会切换到其他模型，在测试端关闭或模拟回退。例如调用 `src/bot_core/search_model.py` 的 `ordered_models` 时传入 `fallbacks=()`，保留正式聊天配置。

其他模型和外部网络请求默认使用 mock 或跳过。真实 QQ 收发、登录或重启服务须另有授权。明确要求离线或只读巡检时遵循当次范围。分别报告离线结果、Grok 实测结果以及未验证的线上行为。

## 历史验证记录

2026-10-07 取消统一业务限流并修复 Windows 服务探测后，隔离全量 **558 项 Python 用例通过**，
包含真实 NoneBot 的连续推特分发、旧配置不再开启限流的回归；两组网页回归通过。
范围及生效状态见 修改与验证记录（本地报告，未随源码发布）。

2026-10-07 的项目优化记录了 **527 项 Python 用例通过**，包含新增的 35 项并发、持久化和
取消回归；范围和日志见 项目优化记录（本地报告，未随源码发布）。
这个数量来自该轮历史验证，本次学习文档更新没有重新运行完整业务回归。

2026-10-06 的插件结构整理通过 **492 项 Python 用例和两组前端回归**；新增目录表和
QQ/Web 开关的 18 项回归包含在完整用例中。改动清单、隔离范围和日志见
插件结构整理报告（本地报告，未随源码发布）。

2026-10-05 的 433 项 Python 用例及两组前端回归全部通过。该轮完整验证日志和结构核对结果见
2026-10-05 注释核对报告（本地报告，未随源码发布）。
代码总览见 [从零开始读代码](../docs/CODE_READING.md) 与 [完整源码索引](../docs/SOURCE_INDEX.md)。

## 2026-10-08 逐插件审查回归

新增 `test_plugin_audit_content.py`、`test_plugin_audit_parsers.py`、`test_plugin_audit_monitors.py`、`test_plugin_audit_utilities.py` 与 `test_plugin_audit_lifecycle.py`，共70个测试方法。分别覆盖内容/临时文件、卡片/页面解析、缓存/投递、群协作/时间，以及重复启动和停机。测试使用临时文件与假接口；全量入口阻断 HTTPX 的真实传输，保留 Mock/ASGI 传输。逐项结果和最终数据见 本轮审查记录（本地报告，未随源码发布）。
