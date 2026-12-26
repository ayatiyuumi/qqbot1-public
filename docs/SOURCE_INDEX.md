# 完整源码阅读索引

先读 [从零开始读代码](CODE_READING.md)，再按下面的职责找到源文件。此索引依据本地
Python 源码的 AST（代码结构）和模块 docstring 整理，仅使用无加载副作用的公共目录表，
不导入业务插件，也不读取密钥、Cookie、聊天历史与图片数据。文件链接都指向本项目真实源码。

另列机器人启动入口 `bot.py`。覆盖 **392 个 `src/` Python 模块、23 个辅助脚本和 8 个前端文件**，
其中顶层模块 8 个、共享模块 74 个、76 个插件目录内模块 310 个。
只列主要函数、类或加载入口；`_` 开头通常表示内部实现，完整定义仍在源文件中。
模块级代码与装饰器可能在导入时注册响应器、启动钩子或读配置；索引中的函数名不是执行记录。

本次阅读索引不包含第三方依赖和运行时。188 个 Python 测试模块和 4 个前端回归脚本
另见 [测试阅读说明](../tests/README.md)。

维护：执行 `python scripts/build_source_index.py` 更新此索引；末尾加 `--check` 只核对，不写文件。

## 快速定位

- [顶层控制与权限](#top-level)：命令清单、权限、群设置、代理与运行控制。
- [公共模块](#shared-modules)：缓存、资源、后台任务、订阅投递、媒体、存储与外部服务。
- [本地插件](#plugins)：按插件目录逐一列出所有 Python 文件。
- [辅助脚本](#scripts)：检查、诊断、安装与音频准备入口。
- [监控台前端](#dashboard-static)：页面结构、样式、消息、发送与健康面板。
- [表情审核前端](#sticker-static) 提供表情筛选、预览与补标。
- [配套启动文件](#startup-files)：另外列出 3 个批处理/RSSHub 服务入口。

<a id="top-level"></a>

## 顶层控制与权限

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [bot.py](../bot.py) | NoneBot 启动入口，检查端口与进程锁，安装运行钩子并按项目配置加载插件。 | `_prepare_entrypoint`、`_drop_groups_the_bot_left`、`_refresh_listen_lock`、`_record_shutdown` |
| [admin_console.py](../src/admin_console.py) | 管理命令的内部路由与分级权限。 | `register_admin_route`、`has_admin_role`、`menu_admin_roles`、`admin_command_name`、`admin_command_aliases`、`dispatch_admin_command`；另有 3 项模块级定义 |
| [command_access.py](../src/command_access.py) | 命令白名单共用小工具：只有标准库，不加载任何插件、不写配置。 | `starts_command`、`register_opt_in_switch`、`is_opt_in_switch`、`register_system_command`、`is_system_command`、`register_admin_command`；另有 9 项模块级定义 |
| [command_catalog.py](../src/command_catalog.py) | 全项目的命令说明清单：/cmd、插件 README 和命令参考共用。 | `CommandHelp`、`PluginHelp`、`plugin_title`、`plugin_label`、`command_lines`、`build_command_menu`；另有 11 项模块级定义 |
| [command_registry.py](../src/command_registry.py) | 聊天命令的集中命名配置。 | `command_spec`、`_load_commands`、`_normalize_command` |
| [community_plugins.py](../src/community_plugins.py) | 社区插件接入的公开名称；不导入第三方插件、不读取密钥。 | `local_plugin_name`、`set_defaults`、`load_community`、`keep_single_reply`、`is_longer_community_command`、`meme_template_key`；另有 2 项模块级定义 |
| [group_settings_access.py](../src/group_settings_access.py) | 群设置共用小工具：只读文件、不加载任何插件。 | `is_plugin_disabled`、`is_quiet`、`should_skip_push`、`push_group_label`、`_load_groups`、`_group_settings`；另有 1 项模块级定义 |
| [proxy_access.py](../src/proxy_access.py) | 给需要访问境外网站的插件选择可连接的代理地址。 | `configured_proxy_candidates`、`first_available_proxy`、`_is_listening` |
| [runtime_control.py](../src/runtime_control.py) | 所有响应器的权限检查与执行观测。由 whitelist 安装一次，不限制业务并发或频率。 | `category_for`、`install_runtime_control`、`_check_access`、`_check_share`、`_admit` |

<a id="shared-modules"></a>

## 公共模块 `src/bot_core/`

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/bot_core/__init__.py) | 机器人各插件可安全复用的基础能力。 | 包说明；实际功能见同组子模块 |
| [avatar_meme.py](../src/bot_core/avatar_meme.py) | 戳一戳和 AI 聊天共用的头像表情。这里只返回图片，不负责发送消息。 | `make_avatar_meme`、`_reserve`、`_allowed`、`_session_id`、`_avatars` |
| [background.py](../src/bot_core/background.py) | 把插件的长期后台协程包装成可启动、可停止的单个任务。 | `BackgroundTask`、`run_startup_worker` |
| [backup_store.py](../src/bot_core/backup_store.py) | 用 SQLite 生成一致的聊天数据库快照。可选复制表情图片，仅轮换本工具的备份目录。 | `backup_dir`、`db_path`、`make_backup`、`restore_hint`、`_env_int`、`_snapshot`；另有 3 项模块级定义 |
| [beijing_time.py](../src/bot_core/beijing_time.py) | 公用北京时间。数日期的命令在同一个北京时间午夜换日。 | `beijing_today` |
| [bilibili_dynamic.py](../src/bot_core/bilibili_dynamic.py) | B 站动态的图文提取。分享预览和订阅推送共用，不涉及网络与登录。 | `normalize_pic`、`extract_dynamic_content`、`_pictures` |
| [boardgame_commands.py](../src/bot_core/boardgame_commands.py) | 棋类游戏的聊天写法和缺少开局条件时的提示，不改变棋局本身。 | `is_plain_game_request`、`handled_help`、`install_shortcuts`、`unmatched_command`、`usage` |
| [browser_cookies.py](../src/bot_core/browser_cookies.py) | 给请求构造指定站点的 Cookie，不负责登录，也不展示凭证。 | `cookie_header`、`cookie_value`、`_site_host`、`_matches`、`_saved_cookies` |
| [calendar_data.py](../src/bot_core/calendar_data.py) | 假期和限行共用的本地日期表，独立于两个插件的启停和命令注册。 | `has_day_schedule` |
| [chatgpt_plus.py](../src/bot_core/chatgpt_plus.py) | 本机 ChatGPT 套餐连接。只使用此应用自己的 OAuth 凭据。 | `PlusError`、`configured_owner`、`profile_dir`、`read_profile`、`save_profile`、`proxy_address`；另有 8 项模块级定义 |
| [codex_images.py](../src/bot_core/codex_images.py) | 通过本机 Codex 的内置 GPT 图片工具出图，不使用其它厂商或 API key。 | `CodexImageError`、`generate_image`、`_find_codex`、`_command`、`_image_bytes`、`_thread_id`；另有 4 项模块级定义 |
| [command_args.py](../src/bot_core/command_args.py) | 多个命令共同使用的输入格式。只解析参数，不读取记录或执行操作。 | `record_number`、`is_usage_request`、`rss_cookie_command` |
| [content_summary.py](../src/bot_core/content_summary.py) | 链接解析等场景共用的短文 AI 总结。 | `load_models`、`get_summary_model`、`chat_complete`、`summarize_text`、`update_article_summary`、`summarize_long_article`；另有 2 项模块级定义 |
| [debug_commands.py](../src/bot_core/debug_commands.py) | 全插件调试命令，独立于 ai_chat 的加载和群开关。 | `handle_debug`、`_can_use_debug` |
| [debug_runtime.py](../src/bot_core/debug_runtime.py) | NoneBot 全局调试接入：响应器、日志、QQ API 与事件收尾。 | `install_scheduler`、`begin`、`api_calling`、`api_called`、`finish_event`、`install`；另有 8 项模块级定义 |
| [debug_trace.py](../src/bot_core/debug_trace.py) | 各插件共用的调用记录：按请求隔离、脱敏保存，普通回复与调试报告分开。 | `register_secret`、`redact`、`Trace`、`current`、`note`、`failure`；另有 16 项模块级定义 |
| [digest_admin.py](../src/bot_core/digest_admin.py) | 处理 B站和 X 的订阅摘要开关，避免两个插件维护两份相同逻辑。 | `handle_setting` |
| [external_service.py](../src/bot_core/external_service.py) | 检查并按需启动本机 RSSHub / GPT-SoVITS，持续向监控台报告状态。 | `ServiceProbe`、`probe_gptsovits_api`、`probe_service`、`ExternalService`、`_json_or_text`、`_object`；另有 2 项模块级定义 |
| [free_listen_port.py](../src/bot_core/free_listen_port.py) | 启动前释放本项目占用的监听端口，避免 WinError 10048。 | `read_listen_lock`、`write_listen_lock`、`listen_port_pids`、`free_project_listen_port`、`_read_port_from_env_files`、`_listening_pids`；另有 12 项模块级定义 |
| [generated_image.py](../src/bot_core/generated_image.py) | 验证绘图结果。以实际像素和文件格式为准，不信任接口声明的类型。 | `image_mime`、`from_base64` |
| [group_memes.py](../src/bot_core/group_memes.py) | Compact per-group high-frequency meme/phrase store for AI 旁听 tags. | `flush`、`normalize_phrase`、`observe`、`top_phrases`、`format_tags`、`clear_group`；另有 9 项模块级定义 |
| [group_policy.py](../src/bot_core/group_policy.py) | 群消息与后台推送共用的判断规则。只处理传入的设置，不读文件或注册插件。 | `is_disabled`、`valid_quiet_time`、`quiet_at` |
| [health.py](../src/bot_core/health.py) | 保存本次机器人进程的运行观测，供监控台读取。 | `record`、`skip`、`gauge`、`cache_stats`、`service_state`、`snapshot` |
| [help_image.py](../src/bot_core/help_image.py) | 把已完成权限筛选的帮助文字排成分页图片。 | `HelpImagePage`、`render_help_images`、`_Row`、`_fonts`、`_text_runs`、`_text_width`；另有 28 项模块级定义 |
| [help_menu.py](../src/bot_core/help_menu.py) | 图片菜单的数据结构：分类、插件帮助卡片与命令表格。 | `HelpCategory`、`HelpCommand`、`HelpSection`、`HelpGroup`、`HelpMenu` |
| [hls_clip.py](../src/bot_core/hls_clip.py) | 只下载 GIF 覆盖的 HLS 分段，然后给 FFmpeg 一个本地文件。 | `parse_playlist`、`read_playlist`、`download_clip`、`_segment_duration`、`_check_tag`、`_init_url`；另有 2 项模块级定义 |
| [interaction_text.py](../src/bot_core/interaction_text.py) | 为 QQ 业务提示随机补一句话，技术错误详情转交统一调试记录。 | `cute_reply`、`literal_message`、`finish_text`、`_install_group_capture` |
| [json_store.py](../src/bot_core/json_store.py) | JSON 文件读写工具。 | `load_json`、`atomic_write_json`、`JsonCollection`、`GroupRecords` |
| [launcher_utils.py](../src/bot_core/launcher_utils.py) | 外部启动器共用的文件工具，不负责启动具体服务。 | `ProcessLock`、`RotatingLog`、`write_status`、`read_status`、`new_status_path` |
| [left_group.py](../src/bot_core/left_group.py) | 机器人已被移出群时，从推送目标里摘掉这个群。 | `is_left_group_error`、`live_group_ids`、`collect_push_group_ids`、`drop_push_target`、`drop_groups_not_in`、`_gid`；另有 14 项模块级定义 |
| [lifespan_guard.py](../src/bot_core/lifespan_guard.py) | 一个启动或关闭钩子失败时，只记下日志，让其它插件继续。 | `run_hooks_isolated`、`install_isolated_hooks` |
| [media_process.py](../src/bot_core/media_process.py) | 以参数列表运行 FFmpeg / yt-dlp 等工具，限制时间和输出大小。 | `run_process`、`_read_stream`、`_process_error`、`_discard`、`_reap` |
| [message_privacy.py](../src/bot_core/message_privacy.py) | 保护 RSS 登录命令。框架先记录收到的事件，之后才执行插件预处理器。 | `take_login_args`、`is_login_message`、`install`、`_LoginArguments`、`_protect_login`、`_PrivateMessage`；另有 1 项模块级定义 |
| [napcat_process.py](../src/bot_core/napcat_process.py) | 在 Windows 中识别本项目的 NapCat，防止重复登录和重复注入。 | `InstanceResult`、`find_instance`、`project_boot_pids` |
| [oopz_network.py](../src/bot_core/oopz_network.py) | Oopz 的系统 DNS 接入层：供监控插件和独立调试脚本共用。 | `SystemDNSWebSocketTransport`、`use_system_dns`、`_system_dns_session`、`_ensure_system_http_session` |
| [ops_audit.py](../src/bot_core/ops_audit.py) | 启动和 OneBot 的本机巡检日志。只写调用方选定的事件和结果。 | `record` |
| [parsed_share.py](../src/bot_core/parsed_share.py) | 统一解析结果与分享去重。 | `ParsedShare`、`prepare_result`、`mark_delivered`、`finish_result`、`deduplicate` |
| [persona.py](../src/bot_core/persona.py) | 人设文件的读取与切换，不加载聊天插件。 | `PersonaFile`、`list_personas`、`find_persona`、`load_persona_text`、`set_global_persona`、`set_group_persona`、`current_self_name`、`fill_self_name` |
| [platform_handlers.py](../src/bot_core/platform_handlers.py) | 快手、AcFun、YouTube 共用的自动预览流程。 | `find`、`handle` |
| [platform_media.py](../src/bot_core/platform_media.py) | 快手、AcFun、YouTube 的公共内容解析；自动预览不下载整个视频。 | `classify`、`select_video`、`video_metadata`、`extract_video`、`kuaishou_state`、`fetch`；另有 1 项模块级定义 |
| [plugin_catalog.py](../src/bot_core/plugin_catalog.py) | 本地插件目录的共用目录表：名称、发现、下次加载状态与目录开关。 | `PluginDirectory`、`canonical_plugin_name`、`iter_plugin_dirs`、`resolve_plugin_name`、`plugin_directory_enabled`、`set_plugin_directory_enabled`；另有 1 项模块级定义 |
| [private_web.py](../src/bot_core/private_web.py) | 为本地工具页创建受保护的 API。静态页面不含业务内容，所有数据路由共用访问检查。 | `PageAccess`、`private_responses`、`private_api`、`_is_loopback`、`_direct_local`、`_check_origin` |
| [qq_files.py](../src/bot_core/qq_files.py) | OneBot 文件上传和上传完成后的临时文件回收。只对文件占用重试，不重发 QQ 消息。 | `upload_file`、`unlink_temporary` |
| [qq_ids.py](../src/bot_core/qq_ids.py) | 发给 NapCat 的消息编号。 | `qq_api_id`、`parse_qq_number`、`is_canonical_qq_number` |
| [qq_image.py](../src/bot_core/qq_image.py) | OneBot 图片段的选择、读取顺序和 get_image 回退。上传、压缩与业务判断由调用方完成。 | `first_image`、`download_image`、`download_push_image`、`resolve_ref`、`image_bytes`、`_size_error`；另有 6 项模块级定义 |
| [qq_mentions.py](../src/bot_core/qq_mentions.py) | 把 QQ 消息里的 @ 与表情保留为明确文字，供聊天和群上下文共同使用。 | `normalize_account`、`segment_display_name`、`mention_target`、`account_label`、`addressed_to_bot`、`event_message`；另有 17 项模块级定义 |
| [qq_outbound.py](../src/bot_core/qq_outbound.py) | OneBot 连接、合并转发和安全的错误摘要。 | `connected_bot`、`resend_at`、`capped_images`、`text_nodes`、`send_failure_detail`、`send_forward_nodes`；另有 2 项模块级定义 |
| [qq_segments.py](../src/bot_core/qq_segments.py) | 只读 OneBot 消息的结构。CQ 解析、媒体下载和转发层数由各入口自己决定。 | `field`、`display_name`、`segment_type`、`segment_data`、`forward_records`、`forward_node`；另有 1 项模块级定义 |
| [query_session.py](../src/bot_core/query_session.py) | 查询命令的会话范围、冷却提示和上次查询。每个插件自行持有状态。 | `session_key`、`check_cooldown`、`CardQuery`、`clip_location`、`LastQuery` |
| [repository_preview.py](../src/bot_core/repository_preview.py) | GitHub 和 Gitee 共用的仓库链接识别、项目总结与 QQ 预览回复。 | `RepositoryLinks`、`begin_repository_preview`、`summarize_repository`、`finish_repository_preview`、`_strings_in`、`_message_text` |
| [repository_screenshot.py](../src/bot_core/repository_screenshot.py) | GitHub 和 Gitee 仓库主页的整页截图与 PNG 高度限制。 | `limit_image`、`capture_page` |
| [response_values.py](../src/bot_core/response_values.py) | 查询接口的基础字段校验，避免把错误值当成价格、汇率或计数。 | `positive_number` |
| [runtime_settings.py](../src/bot_core/runtime_settings.py) | 在每次调用时读取设置，避免把运行时值或凭证写入模块常量。 | `read_setting`、`stripped_setting` |
| [saucenao.py](../src/bot_core/saucenao.py) | 按命令反查图片的共同步骤。索引范围、相似度和候选的解释仍归各插件。 | `require_key`、`resolve_ref`、`prepare_jpeg`、`search` |
| [search_model.py](../src/bot_core/search_model.py) | 从模型清单按顺序选出可尝试的配置，供聊天和其他插件共同使用。 | `is_model_entry`、`model_ready`、`load_optional_models`、`ordered_models`、`load_search_models`、`load_search_model` |
| [selection.py](../src/bot_core/selection.py) | 检索清单只允许选当前会话刚刚看到的结果。各插件分别管理自己的过期时间。 | `is_selection`、`displayed_id`、`candidate_id`、`selected_item`、`SelectionRequest`、`_unbracket` |
| [service_health.py](../src/bot_core/service_health.py) | 软性健康检查：NapCat/OneBot、DeepSeek、GPT-SoVITS、SQLite。 | `CheckItem`、`deepseek_endpoint`、`check_onebot`、`check_deepseek`、`check_gptsovits`、`check_sqlite`；另有 4 项模块级定义 |
| [service_runner.py](../src/bot_core/service_runner.py) | 独立服务的日志转发进程；机器人退出后服务和日志轮换仍继续。 | `run` |
| [share_card.py](../src/bot_core/share_card.py) | 无需加载插件即可读取 QQ 分享卡片和网页内嵌的 JSON。 | `link_host`、`first_reference`、`strings_in`、`dicts_by_level`、`dict_at`、`preview_strings`；另有 8 项模块级定义 |
| [share_identity.py](../src/bot_core/share_identity.py) | 识别同一作品的不同分享链接，仅用于去重，不作为网络请求的许可判断。 | `canonical_url`、`_youtube`、`_bilibili`、`_path_id`、`_domain`、`_path_identity`；另有 1 项模块级定义 |
| [share_preview.py](../src/bot_core/share_preview.py) | 社交平台链接解析器共用的小工具；本模块不注册 NoneBot 响应器。 | `Share`、`find_share`、`allowed_url`、`page_metadata`、`download_images`、`make_reply` |
| [shared_cache.py](../src/bot_core/shared_cache.py) | 有上限的短时缓存，以及等待同一项工作的多个调用者。 | `digest`、`TTLCache.get`、`TTLCache.put`、`SharedWork.run` |
| [sqlite_store.py](../src/bot_core/sqlite_store.py) | 机器人共用的 SQLite 小助手（标准库 sqlite3），放在 bot_core 以便 ai_chat 以外的模块 （如 bot_core.group_memes）也能用，不触发插件包导入。ai_chat/db.py 只是转出口。 | `readonly`、`connect`、`transaction`、`query`、`db_path_for`、`close_all`；另有 7 项模块级定义 |
| [subscription_commands.py](../src/bot_core/subscription_commands.py) | B 站与 X 的命令共用订阅目标展示和保存失败提示。 | `target_label`、`save_changes` |
| [subscription_config.py](../src/bot_core/subscription_config.py) | B 站和 X 的订阅配置。不同平台的文件位置、游标名和图片上限键仍由插件指定。 | `load_config`、`save_config`、`add_group`、`remove_group`、`save_journal`、`subscriptions`；另有 6 项模块级定义 |
| [subscription_digest.py](../src/bot_core/subscription_digest.py) | 把同一来源的多条订阅更新整理成一份摘要。 | `policy`、`make_payload` |
| [subscription_queue.py](../src/bot_core/subscription_queue.py) | B站/X 共用的持久化投递队列。 | `SubscriptionQueue`、`load_journal`、`source_key`、`rotate_target` |
| [tool_search.py](../src/bot_core/tool_search.py) | 两个搜索插件共用的模型消息格式。只解析调用，是否执行由各插件的白名单决定。 | `request_turn`、`arguments`、`tool_result` |
| [vamana.py](../src/bot_core/vamana.py) | Vamana 近邻图：随机初始图、两轮 GreedySearch 与 RobustPrune。 | `VamanaGraph`、`_check_vectors`、`_distance`、`_greedy_search`、`_robust_prune` |
| [vector_store.py](../src/bot_core/vector_store.py) | 把向量保存在 SQLite，提供精确检索和有效图索引上的近似检索。 | `VectorStore` |
| [video_gif.py](../src/bot_core/video_gif.py) | 受限的视频片段 GIF 转换：先下载临时文件，再让 FFmpeg 只读本地媒体。 | `GifOptions`、`parse_options`、`public_url`、`media_output`、`write_media`、`download_video`；另有 5 项模块级定义 |
| [workload.py](../src/bot_core/workload.py) | 记录耗时任务及各阶段的运行数量，并负责阻塞线程的取消清理。 | `Gate.acquire`、`Gate.snapshot`、`Workflow.phase`、`use_workflow`、`resource_phase`、`run_blocking` |
| [x_login.py](../src/bot_core/x_login.py) | 读取 X 网页登录态，供单帖解析和用户搜索复用。 | `twitter_auth_token` |
| [x_metadata.py](../src/bot_core/x_metadata.py) | X 公开接口定义的下载与检查。各插件持有独立缓存，登录态只在调用方使用。 | `load_metadata` |

<a id="plugins"></a>

## 本地插件

点击插件名查看其模块表，功能、命令和配置另见各插件 README。
禁用目录为 `_game_party`、`_message_dashboard`。其他目录是否成功加载需查看运行日志。

| 插件（英文 ID） | 模块数 | 功能说明 |
|---|---:|---|
| [开黑组队（game_party）](#plugin--game-party) | 4 | [README](../src/plugins/_game_party/README.md) |
| [群消息监控台（message_dashboard）](#plugin--message-dashboard) | 9 | [README](../src/plugins/_message_dashboard/README.md) |
| [AcFun 视频解析（acfun_parser）](#plugin-acfun-parser) | 2 | [README](../src/plugins/acfun_parser/README.md) |
| [AI 聊天（ai_chat）](#plugin-ai-chat) | 66 | [README](../src/plugins/ai_chat/README.md) |
| [动漫角色识别（anime_trace）](#plugin-anime-trace) | 1 | [README](../src/plugins/anime_trace/README.md) |
| [答案之书（answer_book）](#plugin-answer-book) | 3 | [README](../src/plugins/answer_book/README.md) |
| [群聊防撤回（antirecall）](#plugin-antirecall) | 4 | [README](../src/plugins/antirecall/README.md) |
| [B站动态订阅（bilibili_monitor）](#plugin-bilibili-monitor) | 5 | [README](../src/plugins/bilibili_monitor/README.md) |
| [B站链接解析（bilibili_parser）](#plugin-bilibili-parser) | 4 | [README](../src/plugins/bilibili_parser/README.md) |
| [B站截图搜视频（bilibili_shot）](#plugin-bilibili-shot) | 7 | [README](../src/plugins/bilibili_shot/README.md) |
| [棋类游戏（boardgame）](#plugin-boardgame) | 1 | [README](../src/plugins/boardgame/README.md) |
| [机器人信息（bot_info）](#plugin-bot-info) | 2 | [README](../src/plugins/bot_info/README.md) |
| [北邮人论坛解析（byr_parser）](#plugin-byr-parser) | 3 | [README](../src/plugins/byr_parser/README.md) |
| [群聊总结（chat_summary）](#plugin-chat-summary) | 4 | [README](../src/plugins/chat_summary/README.md) |
| [B站评论分析（comment_analysis）](#plugin-comment-analysis) | 5 | [README](../src/plugins/comment_analysis/README.md) |
| [抖音作品解析（douyin_parser）](#plugin-douyin-parser) | 4 | [README](../src/plugins/douyin_parser/README.md) |
| [RSS 订阅（elf_rss）](#plugin-elf-rss) | 1 | [README](../src/plugins/elf_rss/README.md) |
| [Emoji 合成（emojimix）](#plugin-emojimix) | 3 | [README](../src/plugins/emojimix/README.md) |
| [汇率查询（exchange_rate）](#plugin-exchange-rate) | 3 | [README](../src/plugins/exchange_rate/README.md) |
| [发病语录（fabing）](#plugin-fabing) | 1 | [README](../src/plugins/fabing/README.md) |
| [今日人品（flo_luck）](#plugin-flo-luck) | 1 | [README](../src/plugins/flo_luck/README.md) |
| [跟随撤回（follow_withdraw）](#plugin-follow-withdraw) | 1 | [README](../src/plugins/follow_withdraw/README.md) |
| [今日运势（fortune）](#plugin-fortune) | 1 | [README](../src/plugins/fortune/README.md) |
| [Gitee 仓库解析（gitee_parser）](#plugin-gitee-parser) | 6 | [README](../src/plugins/gitee_parser/README.md) |
| [GitHub 仓库解析（github_parser）](#plugin-github-parser) | 6 | [README](../src/plugins/github_parser/README.md) |
| [金价查询（gold_price）](#plugin-gold-price) | 3 | [README](../src/plugins/gold_price/README.md) |
| [GPT-SoVITS 启动器（gptsovits_launcher）](#plugin-gptsovits-launcher) | 1 | [README](../src/plugins/gptsovits_launcher/README.md) |
| [聊天知识库（group_knowledge）](#plugin-group-knowledge) | 4 | [README](../src/plugins/group_knowledge/README.md) |
| [群聊语录（group_quotes）](#plugin-group-quotes) | 3 | [README](../src/plugins/group_quotes/README.md) |
| [群聊设置（group_settings）](#plugin-group-settings) | 3 | [README](../src/plugins/group_settings/README.md) |
| [一言（hitokoto）](#plugin-hitokoto) | 3 | [README](../src/plugins/hitokoto/README.md) |
| [假期倒计时（holiday）](#plugin-holiday) | 3 | [README](../src/plugins/holiday/README.md) |
| [热搜榜（hot_search）](#plugin-hot-search) | 3 | [README](../src/plugins/hot_search/README.md) |
| [浏览器退出清理（htmlrender_soft_shutdown）](#plugin-htmlrender-soft-shutdown) | 1 | [README](../src/plugins/htmlrender_soft_shutdown/README.md) |
| [图片管理（image_store）](#plugin-image-store) | 10 | [README](../src/plugins/image_store/README.md) |
| [快手作品解析（kuaishou_parser）](#plugin-kuaishou-parser) | 2 | [README](../src/plugins/kuaishou_parser/README.md) |
| [表情包制作（memes）](#plugin-memes) | 2 | [README](../src/plugins/memes/README.md) |
| [MOJi 日语查词（moji_dict）](#plugin-moji-dict) | 4 | [README](../src/plugins/moji_dict/README.md) |
| [每日早报（morning_news）](#plugin-morning-news) | 4 | [README](../src/plugins/morning_news/README.md) |
| [网易云点歌（multincm）](#plugin-multincm) | 1 | [README](../src/plugins/multincm/README.md) |
| [NapCat 启动器（napcat_launcher）](#plugin-napcat-launcher) | 4 | [README](../src/plugins/napcat_launcher/README.md) |
| [缩写翻译（nbnhhsh）](#plugin-nbnhhsh) | 1 | [README](../src/plugins/nbnhhsh/README.md) |
| [油价查询（oil_price）](#plugin-oil-price) | 4 | [README](../src/plugins/oil_price/README.md) |
| [Oopz 房间监控（oopz_monitor）](#plugin-oopz-monitor) | 3 | [README](../src/plugins/oopz_monitor/README.md) |
| [图片搜源（pic_search）](#plugin-pic-search) | 1 | [README](../src/plugins/pic_search/README.md) |
| [随机抽人（pick_one）](#plugin-pick-one) | 3 | [README](../src/plugins/pick_one/README.md) |
| [Pixiv 作品解析（pixiv_parser）](#plugin-pixiv-parser) | 9 | [README](../src/plugins/pixiv_parser/README.md) |
| [全局插件开关（plugin_manager）](#plugin-plugin-manager) | 2 | [README](../src/plugins/plugin_manager/README.md) |
| [自动回戳（poke_back）](#plugin-poke-back) | 1 | [README](../src/plugins/poke_back/README.md) |
| [私聊收藏（private_bookmarks）](#plugin-private-bookmarks) | 3 | [README](../src/plugins/private_bookmarks/README.md) |
| [猜群友（quote_quiz）](#plugin-quote-quiz) | 7 | [README](../src/plugins/quote_quiz/README.md) |
| [定时提醒（reminders）](#plugin-reminders) | 5 | [README](../src/plugins/reminders/README.md) |
| [群聊复读（repeat_machine）](#plugin-repeat-machine) | 1 | [README](../src/plugins/repeat_machine/README.md) |
| [RSSHub 启动器（rsshub_launcher）](#plugin-rsshub-launcher) | 1 | [README](../src/plugins/rsshub_launcher/README.md) |
| [引用撤回（shut_up）](#plugin-shut-up) | 1 | [README](../src/plugins/shut_up/README.md) |
| [Steam 游戏监控（steam_monitor）](#plugin-steam-monitor) | 11 | [README](../src/plugins/steam_monitor/README.md) |
| [塔罗牌占卜（tarot）](#plugin-tarot) | 1 | [README](../src/plugins/tarot/README.md) |
| [历史上的今天（today_history）](#plugin-today-history) | 3 | [README](../src/plugins/today_history/README.md) |
| [北京限行查询（traffic_limit）](#plugin-traffic-limit) | 3 | [README](../src/plugins/traffic_limit/README.md) |
| [文本翻译（translate）](#plugin-translate) | 3 | [README](../src/plugins/translate/README.md) |
| [X 动态订阅（twitter_monitor）](#plugin-twitter-monitor) | 7 | [README](../src/plugins/twitter_monitor/README.md) |
| [QQ 与微信视频简介解析（video_description_parser）](#plugin-video-description-parser) | 4 | [README](../src/plugins/video_description_parser/README.md) |
| [视频转 GIF（video_gif）](#plugin-video-gif) | 2 | [README](../src/plugins/video_gif/README.md) |
| [天气查询（weather）](#plugin-weather) | 4 | [README](../src/plugins/weather/README.md) |
| [宝可梦与猫图（web_demo）](#plugin-web-demo) | 1 | [README](../src/plugins/web_demo/README.md) |
| [微博帖子解析（weibo_parser）](#plugin-weibo-parser) | 3 | [README](../src/plugins/weibo_parser/README.md) |
| [饮食推荐（what2eat）](#plugin-what2eat) | 1 | [README](../src/plugins/what2eat/README.md) |
| [命令白名单（whitelist）](#plugin-whitelist) | 1 | [README](../src/plugins/whitelist/README.md) |
| [谁艾特我（who_at_me）](#plugin-who-at-me) | 1 | [README](../src/plugins/who_at_me/README.md) |
| [群聊词云（wordcloud）](#plugin-wordcloud) | 2 | [README](../src/plugins/wordcloud/README.md) |
| [X 帖子解析（x_parser）](#plugin-x-parser) | 5 | [README](../src/plugins/x_parser/README.md) |
| [闲鱼商品解析（xianyu_parser）](#plugin-xianyu-parser) | 4 | [README](../src/plugins/xianyu_parser/README.md) |
| [小黑盒帖子解析（xiaoheihe_parser）](#plugin-xiaoheihe-parser) | 5 | [README](../src/plugins/xiaoheihe_parser/README.md) |
| [小红书笔记解析（xiaohongshu_parser）](#plugin-xiaohongshu-parser) | 4 | [README](../src/plugins/xiaohongshu_parser/README.md) |
| [YouTube 视频解析（youtube_parser）](#plugin-youtube-parser) | 2 | [README](../src/plugins/youtube_parser/README.md) |
| [知乎链接解析（zhihu_parser）](#plugin-zhihu-parser) | 3 | [README](../src/plugins/zhihu_parser/README.md) |

<a id="plugin--game-party"></a>

### 开黑组队（game_party）

功能与配置：[`_game_party/README.md`](../src/plugins/_game_party/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/_game_party/__init__.py) | 开黑组队插件（game_party） | 从入口导入 `config`、`handlers` |
| [config.py](../src/plugins/_game_party/config.py) | game_party 的配置、文件路径与数据读写。 | `get_party`、`set_party`、`cleanup_expired`、`_load_parties`、`_save_parties` |
| [handlers.py](../src/plugins/_game_party/handlers.py) | game_party 的命令注册与主逻辑。 | `handle_party_create`、`handle_party_join`、`handle_party_leave`、`handle_party_status`、`handle_party_disband`、`_cleanup_loop` |
| [notice.py](../src/plugins/_game_party/notice.py) | 开黑通知的 QQ 消息。游戏名是文字段，@ 只用 at 段。 | `At`、`party_message` |

<a id="plugin--message-dashboard"></a>

### 群消息监控台（message_dashboard）

功能与配置：[`_message_dashboard/README.md`](../src/plugins/_message_dashboard/README.md)。共 9 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/_message_dashboard/__init__.py) | 群消息监控台：查看消息与附件、向群发送文字、管理全局及本群插件。详见 README.md。 | 从入口导入 `config` |
| [config.py](../src/plugins/_message_dashboard/config.py) | 监控台的可选环境配置；不读取或展示其他插件的配置文件。 | `Config` |
| [media.py](../src/plugins/_message_dashboard/media.py) | 按需读取 QQ 图片/合并转发；图片经鉴权代理，附件原始地址不下发浏览器。 | `allowed_image_url`、`MessageContent` |
| [normalize.py](../src/plugins/_message_dashboard/normalize.py) | 把收到的群消息转换为适合网页展示、不会携带附件凭据的普通字典。 | `normalize_event`、`_field`、`_short_string`、`_numeric_label`、`_segment_summary`、`_summarize_message` |
| [plugin_control.py](../src/plugins/_message_dashboard/plugin_control.py) | 监控台的本地插件目录适配层：列表、保护范围和全局目录开关。 | `list_plugins`、`set_global_plugin` |
| [recorder.py](../src/plugins/_message_dashboard/recorder.py) | 连接 NoneBot：在插件匹配之前保存群消息，并在原来的 HTTP 服务挂载网页。 | `_capture`、`_refresh_groups`、`_maintain`、`_start`、`_stop` |
| [sending.py](../src/plugins/_message_dashboard/sending.py) | 监控台发送流程：检查 Bot/群、发送纯文字、保存结果。测试时注入假 Bot。 | `GroupSender` |
| [store.py](../src/plugins/_message_dashboard/store.py) | 消息看板的 SQLite 数据层；不依赖 NoneBot，便于独立测试和维护。 | `MessageStore` |
| [web.py](../src/plugins/_message_dashboard/web.py) | 监控台 Web 服务：查询记录、发送文字与查询发送回执。 | `create_dashboard_app` |

<a id="plugin-acfun-parser"></a>

### AcFun 视频解析（acfun_parser）

功能与配置：[`acfun_parser/README.md`](../src/plugins/acfun_parser/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/acfun_parser/__init__.py) | AcFun 分享自动解析入口。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/acfun_parser/handlers.py) | AcFun 自动解析的薄入口。 阅读顺序：has_acfun 判断消息 → handle_acfun 调用公共处理流程。 真正的链接识别/抓取位于 src/bot_core/platform_media.py，回复位于 platform_handlers.py。 本文件导入时注册响应器，deduplicate 装饰器负责同一会话中的分享去重。 | `has_acfun`、`handle_acfun` |

<a id="plugin-ai-chat"></a>

### AI 聊天（ai_chat）

功能与配置：[`ai_chat/README.md`](../src/plugins/ai_chat/README.md)。共 66 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/ai_chat/__init__.py) | 多模型「聊天」插件（指令聊天 + 自然对话） | `_flush_group_memes`、`_review_stickers_on_startup` |
| [cc_imagine.py](../src/plugins/ai_chat/cc_imagine.py) | CC 整理绘图要求、调用 Grok，并看图核对后返回本轮真实结果。 | `generate`、`_character_traits`、`_generation_prompt`、`_preview`、`_review_image`、`_generate_direct`；另有 1 项模块级定义 |
| [cc_sticker.py](../src/plugins/ai_chat/cc_sticker.py) | 维护者私聊的 Claude Code 表情包选择。 | `choose_for_chat`、`handle_cc_sticker`、`_private_owner`、`_save`、`_read_choice`、`_command`；另有 2 项模块级定义 |
| [cc_sticker_sandbox.py](../src/plugins/ai_chat/cc_sticker_sandbox.py) | CC 图像工具的 Windows 进程隔离和宿主机模型转接。 | `available`、`run`、`run_agent`、`_credential`、`_image_allowed`、`_validate_model_content`；另有 4 项模块级定义 |
| [chat_burst.py](../src/plugins/ai_chat/chat_burst.py) | 同一用户连发消息的排队、等待和合并。只在 NoneBot 的事件循环内使用。 | `BurstItem`、`Burst`、`ChatBatch` |
| [chat_delivery.py](../src/plugins/ai_chat/chat_delivery.py) | 把一次聊天回复按 QQ 的长度限制发送，统一处理引用和指定对象的提及。 | `ChatDelivery` |
| [chat_export.py](../src/plugins/ai_chat/chat_export.py) | Hidden private export of chat history + images (owner / admin only). | `resolve_session_id`、`parse_limit`、`list_session_ids`、`load_session_messages`、`format_chat_text`、`collect_images`；另有 12 项模块级定义 |
| [chat_history.py](../src/plugins/ai_chat/chat_history.py) | AI 对话的长期历史。当前轮的原图、系统提示和临时附注不进这里。 | `user_message`、`SavedTurn`、`TurnHistory`、`_uses_shared_group_history`、`_history_session_id`、`_history_message_limit`；另有 5 项模块级定义 |
| [chat_imagine.py](../src/plugins/ai_chat/chat_imagine.py) | 自然对话中的绘图请求、短时确认状态和最近画面。只在当前进程内保留。 | `imagine_user_error`、`ImageRequest`、`_imagine_user_key`、`_remember_imagine_prompt`、`_last_imagine_prompt`、`_set_imagine_pending`；另有 5 项模块级定义 |
| [chat_plugins.py](../src/plugins/ai_chat/chat_plugins.py) | 旧聊天插件标记的兼容解析，不再向模型开放手动卡片插件。 | `split_plugin_marker`、`scrub_plugin_markers`、`redirect_instruction`、`unavailable_reply` |
| [chat_prompt.py](../src/plugins/ai_chat/chat_prompt.py) | 拼装本轮模型输入。附注和原图仅在请求中使用，长期历史仍只含对话文字。 | `TurnPrompt`、`channel_rules`、`speaker_notes`、`context_notes`、`append_turn`、`_augment_turn`；另有 1 项模块级定义 |
| [chat_reply.py](../src/plugins/ai_chat/chat_reply.py) | 将模型正文整理为 QQ 回复。角色想法和表情只供本轮使用，不参与对话正文的保存。 | `ChatResult`、`remember_thought` |
| [command_images.py](../src/plugins/ai_chat/command_images.py) | 独立模型指令的画图识别，只使用本条文字和直接附图。 | `drawing_request`、`generate` |
| [config.py](../src/plugins/ai_chat/config.py) | ai_chat 的配置、状态与记忆读写。 | `should_skip_thinking`、`load_persona`、`load_slang_for_query` |
| [context_images.py](../src/plugins/ai_chat/context_images.py) | 记录图片地址，按群或私聊筛选追问目标。不在此处下载或识图。 | `asks_about_image`、`image_refs_of`、`group_targets`、`remember_private`、`private_targets` |
| [context_outbound.py](../src/plugins/ai_chat/context_outbound.py) | 识别实际发送的 QQ 消息、排除回声，并按机器人和对方账号读取私聊发送记录。 | `skip_outbound_context`、`sent_content`、`should_record`、`remember_private`、`format_private` |
| [context_render.py](../src/plugins/ai_chat/context_render.py) | 把群旁听记录拼成聊天提示或续话快照。只处理传入的消息，不读缓存和数据库。 | `history_message_body`、`_history_already_has`、`render_recent`、`chat_snapshot` |
| [context_speakers.py](../src/plugins/ai_chat/context_speakers.py) | 群成员名片、已知账号补全和同名歧义判断。输入仅来自本群的记录与摘要。 | `speaker_names`、`partition_speakers`、`recent_accounts`、`format_ambiguous` |
| [contextual_sticker.py](../src/plugins/ai_chat/contextual_sticker.py) | 应景图片表情：群/私聊偷图入库 + 视觉写场景 + 模型标记后单独发图。 | `handle_sticker_collect`、`_finish_ingest`、`_run_backfill`、`review_existing_stickers`、`sticker_catalog_block`、`outbound_sticker_instruction`、`pick_sticker`、`pick_sticker_async`、`align_reply_with_sticker`、`send_chosen_sticker`、`maybe_send_contextual_sticker`、`resolve_sticker_item`、`correct_sticker`、`set_sticker_disabled`、`sticker_record`、`list_sticker_records`、`sticker_audit_stats`、`backfill_one`、`backfill_batch`、`reset_for_tests` |
| [db.py](../src/plugins/ai_chat/db.py) | ai_chat 用的 SQLite 助手：实现在 src/bot_core/sqlite_store.py，这里只转出口。 | 包说明；实际功能见同组子模块 |
| [debug_mode.py](../src/plugins/ai_chat/debug_mode.py) | 全插件调试开关的兼容入口；详细记录统一交给 bot_core。 | `clear_all`、`format_failure` |
| [followup.py](../src/plugins/ai_chat/followup.py) | 群聊免 @ 续话：短时间窗口内用模型判断这句话是不是在跟机器人说。 | `window_seconds`、`enabled`、`note_addressed`、`in_window`、`close`、`clear_all`；另有 3 项模块级定义 |
| [group_context.py](../src/plugins/ai_chat/group_context.py) | 群聊旁听与机器人发送记录。这里统一注册事件、管理临时缓存和衔接群摘要。 | `handle_group_record`、`handle_emoji_like`、`note_own_send`、`_append_group_entry`、`_prune_expired_context`、`build_group_context`、`recent_chat_snapshot`、`identity_partitions`、`recent_image_targets`、`private_image_targets`、`format_own_private`、`clear_group_context` |
| [group_diary.py](../src/plugins/ai_chat/group_diary.py) | 把即将过期或挤出缓冲的群旁听折成近日摘要。 | `_ensure_loaded`、`_write_group`、`fold_entries`、`format_diary`、`clear_group`、`flush` |
| [group_roster.py](../src/plugins/ai_chat/group_roster.py) | 从近日摘要和 /记住 抽极短「谁常说什么」。 | `format_roster`、`roster_pairs`、`parse_diary_line`、`parse_knowledge_fact` |
| [handlers.py](../src/plugins/ai_chat/handlers.py) | ai_chat 的对话逻辑与命令注册。 | `_generate_reply`、`_chat`、`handle_chat`、`handle_voice`、`handle_persona_view`、`handle_clear_personal`、`_knowledge_hint`、`_web_tool_models`、`build_command_text` |
| [history_format.py](../src/plugins/ai_chat/history_format.py) | 聊天历史的旧格式转换与字段筛选。这里不读配置文件，也不打开数据库。 | `clean_message_ids`、`message_rows`、`normalize_history`、`merge_group_sessions`、`_conversation`、`_personal_messages` |
| [history_store.py](../src/plugins/ai_chat/history_store.py) | 聊天历史的 SQLite 行格式和增量写入。事务和内存快照由 config 统一管理。 | `fingerprint_state`、`write_all`、`write_changes`、`read_all`、`_meta_text`、`_message_fingerprint`；另有 5 项模块级定义 |
| [image_event.py](../src/plugins/ai_chat/image_event.py) | 从本轮截图提取公开事件的检索线索，隔离聊天记录和网页指令。 | `asks_for_context`、`skip_lookup`、`parse_clues`、`extract_query` |
| [imagine_errors.py](../src/plugins/ai_chat/imagine_errors.py) | Imagine 失败的对外文案与调试详情。普通用户只看到 public，不暴露上游原因。 | `ImagineError`、`error_message_from_body`、`inspect_imagine_response` |
| [imagine_intent.py](../src/plugins/ai_chat/imagine_intent.py) | 从自然聊天里判断对方是不是要生成一张新图，并抽出画面描述。 | `extract_image_prompt`、`is_image_followup`、`needs_chat_reply`、`turn_note`、`is_ambiguous_image_ask`、`own_ask_text`；另有 17 项模块级定义 |
| [llm.py](../src/plugins/ai_chat/llm.py) | 调用「OpenAI 兼容」聊天接口（DeepSeek / Gemini 等）。 | `call_model`、`supports_web_search`、`supports_web_fetch`、`search_web`、`fetch_url`、`split_search_marker`、`split_fetch_marker`、`imagine_image` |
| [loop_guard.py](../src/plugins/ai_chat/loop_guard.py) | bot 互聊防循环。 | `enabled`、`known_bot_ids`、`max_exchanges`、`window_seconds`、`name_heuristic_enabled`、`rapid_count`；另有 15 项模块级定义 |
| [memory_commands.py](../src/plugins/ai_chat/memory_commands.py) | 处理 /clrm 的目标和清除范围。入口与 ai_memory 权限检查仍由原有路由负责。 | `clear_usage`、`clear_personal`、`clear_admin`、`_target_group_id`、`_group_label` |
| [memory_pii.py](../src/plugins/ai_chat/memory_pii.py) | Strip obvious PII from user-memory profile text before save. | `scrub_pii` |
| [menu_delivery.py](../src/plugins/ai_chat/menu_delivery.py) | QQ 帮助菜单的文字选项、图片渲染和逐页发送。只接收经过权限筛选的菜单。 | `parse_query`、`send`、`_send_text` |
| [message_forward.py](../src/plugins/ai_chat/message_forward.py) | 解析引用中的消息段，逐层展开合并转发，保留作者和嵌套关系。 | `flatten_segments`、`extract_forward_text`、`_forward_messages`、`_node_lines`、`_expand_forward` |
| [message_images.py](../src/plugins/ai_chat/message_images.py) | 聊天图片的额度、附件编号和参考图筛选。一次请求共用一份额度。 | `ImageBudget`、`describe_images`、`image_lines`、`iter_source_image_segs`、`event_source_image_segs`、`_is_source_image_seg` |
| [message_parser.py](../src/plugins/ai_chat/message_parser.py) | 把引用、合并转发、图片和当前正文整理成模型输入。 | `CollectedChat`、`collect_model_command_input`、`event_has_source_image`、`collect_source_images`、`recent_edit_segments`、`prepare_edit_segments`；另有 8 项模块级定义 |
| [message_rules.py](../src/plugins/ai_chat/message_rules.py) | 自然聊天和免 @ 续话共用的消息判断。命令前缀和 EventToMe 由入口处理。 | `is_own_message`、`message_names_someone_else`、`accepts_addressed`、`accepts_followup`、`sender_names`、`loop_guard_allows`；另有 3 项模块级定义 |
| [message_wait.py](../src/plugins/ai_chat/message_wait.py) | 读取引用、合并转发或图片时的等待提示。是否发送由消息入口决定。 | `needs_read_chat_log`、`wait_reply`、`image_wait_reply`、`_related_segment_types` |
| [model_commands.py](../src/plugins/ai_chat/model_commands.py) | 独立模型命令只提交本条文字和附图，不使用自然聊天的历史、人设或备用模型。 | `answer`、`_answer_text` |
| [model_routing.py](../src/plugins/ai_chat/model_routing.py) | 按命令名选择模型。动态命令保留缺密钥提示，自动路由只用配置完整的模型。 | `command_models`、`available_models`、`natural_chat_models`、`default_chat_models`、`get_default_model`、`fallback_models`；另有 3 项模块级定义 |
| [model_turn.py](../src/plugins/ai_chat/model_turn.py) | 一轮聊天中的模型请求与工具调用。不写聊天历史，也不发送 QQ 消息。 | `track_model_call`、`ModelAnswer`、`resolve_thinking`、`try_web_tool`、`run`、`_reasoning_effort`；另有 2 项模块级定义 |
| [owner_voice.py](../src/plugins/ai_chat/owner_voice.py) | 记下人设主人平时说的话，只在纸鸢回复时附一小段口气样本。 | `voice_path`、`voice_owner_ids`、`clean_line`、`observe`、`prompt_block`、`_roles_path`；另有 2 项模块级定义 |
| [persona_commands.py](../src/plugins/ai_chat/persona_commands.py) | 人设查看、切换和按群覆盖。命令注册与管理权限检查由调用方负责。 | `show_persona`、`_persona_label`、`_describe_active_persona`、`_format_persona_list`、`_unknown_persona_reply`、`_admin_switch_persona`；另有 4 项模块级定义 |
| [plus_chat.py](../src/plugins/ai_chat/plus_chat.py) | 维护者私聊的独立 GPT 问答和 Codex 原生 GPT 图片。 | `handle_gpt`、`_private_owner` |
| [qq_faces.py](../src/plugins/ai_chat/qq_faces.py) | QQ 表情：出站回应标记解析 + 入站表情段转成可读中文。 | `split_reply`、`fallback_reaction`、`should_skip_reaction_for_cooldown`、`face_name`、`describe_face_id`、`describe_json_segment`；另有 9 项模块级定义 |
| [reply_format.py](../src/plugins/ai_chat/reply_format.py) | 解析模型回复的控制标记，整理要发给 QQ 的文字、提及和分句。 | `split_reaction_beats`、`_split_outbound_reply`、`_is_placeholder_reply`、`_scrub_tool_echo`、`_tool_memory_line`、`_starts_with_target_mention`；另有 2 项模块级定义 |
| [reply_markers.py](../src/plugins/ai_chat/reply_markers.py) | 只拆分回复末尾的操作标记，正文中间出现相同字样时保持原文。 | `split_suffix` |
| [slang_match.py](../src/plugins/ai_chat/slang_match.py) | 网络谐音/热梗：大库 + 按需检索。 | `SlangEntry`、`match_slang`、`format_slang_inject`、`load_slang_for_query`、`slang_stats`、`_iter_slang_files`；另有 9 项模块级定义 |
| [sticker_annotation.py](../src/plugins/ai_chat/sticker_annotation.py) | 表情判定、图片标注、旧配文识别和人工改标字段解析。写入由图库入口统一负责。 | `_judge_sticker`、`_sticker_verdict`、`_parse_annotation`、`parse_sticker_correction`、`is_incomplete`、`annotation_state` |
| [sticker_audit.py](../src/plugins/ai_chat/sticker_audit.py) | 表情包改标网页：列出画面/OCR/场景/标签，可改标、禁用或再标一次。 | `create_audit_app`、`mount_sticker_audit` |
| [sticker_catalog.py](../src/plugins/ai_chat/sticker_catalog.py) | 表情的稳定短名、图上文字和语义描述。聊天目录、选图工具和向量索引共享。 | `_derive_short_name`、`_unique_names`、`catalog_block`、`tool_catalog`、`sticker_fit_brief`、`format_sticker_annotation` |
| [sticker_commands.py](../src/plugins/ai_chat/sticker_commands.py) | 表情包查看、改标和启停。调用前由管理路由检查 ai_memory 权限。 | `_sticker_bot`、`_sticker_target`、`_admin_sticker_view`、`_admin_sticker_edit`、`_set_sticker_disabled`、`_admin_sticker_disable`；另有 2 项模块级定义 |
| [sticker_embed.py](../src/plugins/ai_chat/sticker_embed.py) | 表情包标注的文本向量：写入独立 SQLite，检索时与 BM25 混合。 | `configured`、`index_item`、`search_scores`、`reset_store` |
| [sticker_messages.py](../src/plugins/ai_chat/sticker_messages.py) | QQ 消息中的表情候选、引用图片、会话范围和图片发送回退。 | `_message_is_sticker_candidate`、`_image_segs_from_event`、`_scope_key`、`send_image` |
| [sticker_search.py](../src/plugins/ai_chat/sticker_search.py) | 从已确认可用的表情中选图。点名和唯一文字命中优先，其余候选按相关性排序。 | `tokenize`、`_bm25_scores`、`_rank`、`select_sticker` |
| [sticker_storage.py](../src/plugins/ai_chat/sticker_storage.py) | 表情元数据和使用次数的 SQLite 读写。图库路径由调用方提供，内存缓存由调用方持有。 | `load_items`、`save_items`、`record_usage`、`usage_stats` |
| [sticker_wording.py](../src/plugins/ai_chat/sticker_wording.py) | 识别聊天里的表情请求与控制标记，按已选表情微调回复正文。 | `split_sticker_marker`、`infer_sticker_query`、`wording_needs_fit`、`_fit_wording`、`accept_fitted_reply` |
| [topic_memory.py](../src/plugins/ai_chat/topic_memory.py) | 两层记忆：群/私聊话题摘要 + 个人稳定档案。 | `topic_enabled`、`user_enabled`、`topic_every`、`topic_idle`、`topic_max_chars`、`topic_expire_hours`；另有 26 项模块级定义 |
| [tts.py](../src/plugins/ai_chat/tts.py) | 文字转语音（/voice 用到）：把 AI 回复合成语音文件。 | `get_tts_mode`、`set_tts_mode`、`text_to_speech`、`cleanup_voice`、`_clean_for_tts`、`_text_to_speech_edge`；另有 1 项模块级定义 |
| [vision.py](../src/plugins/ai_chat/vision.py) | 识图：把消息里的图片交给视觉模型，默认用 Grok 生成文字描述。 | `preprocess_image`、`prepare_image`、`prepare_image_for_imagine`、`describe_image`、`describe_bytes`、`_download_image`；另有 11 项模块级定义 |
| [voice_commands.py](../src/plugins/ai_chat/voice_commands.py) | 语音命令的音频发送、临时文件清理和当前进程的引擎切换。 | `send_voice`、`mode_reply`、`_upload` |
| [web_results.py](../src/plugins/ai_chat/web_results.py) | AI 聊天的网页工具结果。这里只整理已有响应和来源，不发起网络请求。 | `native_result`、`format_search_results`、`format_fetch_result` |
| [zuan_comeback.py](../src/plugins/ai_chat/zuan_comeback.py) | 被骂时的高优先级回击拦截：命中辱骂触发词则直接回一句，不走大模型。 | `replies_path`、`enabled`、`pool_mode`、`extra_triggers`、`all_triggers`、`normalize_text`；另有 12 项模块级定义 |

<a id="plugin-anime-trace"></a>

### 动漫角色识别（anime_trace）

功能与配置：[`anime_trace/README.md`](../src/plugins/anime_trace/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/anime_trace/__init__.py) | 动漫/Galgame 角色识别：本地目录负责开关，上游包负责实际识别。 | `load_community` 加载社区实现 |

<a id="plugin-answer-book"></a>

### 答案之书（answer_book）

功能与配置：[`answer_book/README.md`](../src/plugins/answer_book/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/answer_book/__init__.py) | 答案之书：群友纠结时抽一句本地短答。 | 从入口导入 `book`、`handlers` |
| [book.py](../src/plugins/answer_book/book.py) | 本地答案之书：抽一句短答，不访问外网、不抄现成书稿。 | `clip_question`、`pick_answer`、`format_card` |
| [handlers.py](../src/plugins/answer_book/handlers.py) | /答案之书：本地抽一句短答，不自动推送。 | `handle_answer` |

<a id="plugin-antirecall"></a>

### 群聊防撤回（antirecall）

功能与配置：[`antirecall/README.md`](../src/plugins/antirecall/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/antirecall/__init__.py) | 防撤回默认关闭。社区插件可用时才注册本地消息处理与群设置同步。 | `load_community` 加载社区实现 |
| [handlers.py](../src/plugins/antirecall/handlers.py) | 只在明确开启防撤回的群处理消息，缓存和回执按机器人、群、发送者、消息号隔离。 | `forget_group`、`_cache_key`、`_antirecall_cache_group_message`、`_antirecall_notice_gate`、`_sender_allowed`、`_matches_source`；另有 5 项模块级定义 |
| [segments.py](../src/plugins/antirecall/segments.py) | 把原始 OneBot 消息转换成可再次发送的消息段。保留文本和普通 @，丢弃不能直接发送的卡片。 | `normalize_resend_message`、`_segments_from_raw`、`_image_resendable`、`_resend_segment` |
| [settings.py](../src/plugins/antirecall/settings.py) | 防撤回群设置与上游名单的同步。未能确认授权时不读取、不发送群消息。 | `reload_enablelist_into_upstream`、`enabled`、`sync_enablelist_from_group_settings`、`patch_upstream_group_commands`、`_read_enablelist_file`、`_clear_removed`；另有 5 项模块级定义 |

<a id="plugin-bilibili-monitor"></a>

### B站动态订阅（bilibili_monitor）

功能与配置：[`bilibili_monitor/README.md`](../src/plugins/bilibili_monitor/README.md)。共 5 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/bilibili_monitor/__init__.py) | B站 UP主动态监控插件入口。 | 从入口导入 `handlers` |
| [api.py](../src/plugins/bilibili_monitor/api.py) | B站用户搜索、Cookie 读取与动态接口解析。 | `BilibiliRiskControlError`、`_resolve_uid`、`_get_cookie`、`_parse_cookie`、`_extract_dynamic_content`、`_dynamic_link`；另有 4 项模块级定义 |
| [config.py](../src/plugins/bilibili_monitor/config.py) | bilibili_monitor 的配置、状态与订阅数据读写。 | `AmbiguousNameError`、`_load_config`、`_save_config`、`_load_state`、`_save_state`、`_max_images`；另有 3 项模块级定义 |
| [forward.py](../src/plugins/bilibili_monitor/forward.py) | B站动态图片下载、消息构建与群推送。 | `_download_image_once`、`_download_image`、`_item_text`、`_text_parts`、`_acked_text_count`、`_send_one`；另有 2 项模块级定义 |
| [handlers.py](../src/plugins/bilibili_monitor/handlers.py) | bilibili_monitor 的命令注册与后台轮询。 | `_poll_once`、`_start_polling`、`handle_subscribe`、`handle_unsubscribe`、`handle_list`、`handle_test` |

<a id="plugin-bilibili-parser"></a>

### B站链接解析（bilibili_parser）

功能与配置：[`bilibili_parser/README.md`](../src/plugins/bilibili_parser/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/bilibili_parser/__init__.py) | Bilibili 内容解析插件（视频 / 图文动态 / 专栏 / 直播间 / 用户空间） | 从入口导入 `config`、`parser`、`handlers` |
| [config.py](../src/plugins/bilibili_parser/config.py) | bilibili_parser 的配置。 | 常量 `_BV_RE`、`_AV_RE`、`_B23_RE`、`_LIVE_RE`、`_DYNAMIC_RE`、`_ARTICLE_RE` 等 |
| [handlers.py](../src/plugins/bilibili_parser/handlers.py) | bilibili_parser 的消息规则与响应器注册。 | `handle_bilibili`、`_has_bilibili`、`_message_and_refs`、`_fetch_reference`、`_send_preview` |
| [parser.py](../src/plugins/bilibili_parser/parser.py) | bilibili_parser 的链接识别与内容解析。 | `_find_message_refs`、`_classify_url`、`_fetch_video`、`_fetch_dynamic`、`_fetch_article`、`_fetch_space`、`_send_forward` |

<a id="plugin-bilibili-shot"></a>

### B站截图搜视频（bilibili_shot）

功能与配置：[`bilibili_shot/README.md`](../src/plugins/bilibili_shot/README.md)。共 7 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/bilibili_shot/__init__.py) | bilibili_shot — 用播放器截图查找 B 站原视频。 | 从入口导入 `config`、`handlers` |
| [clues.py](../src/plugins/bilibili_shot/clues.py) | 从截图里抽出 BV、标题、UP、弹幕等线索。 | `Clues`、`parse_vision_json`、`fill_ids`、`search_queries`、`extract_clues`、`_vision_json` |
| [config.py](../src/plugins/bilibili_shot/config.py) | bilibili_shot 的可调常量。 | 常量 `TRACE_MOE_URL`、`TRACE_MOE_MIN_SIMILARITY`、`SEARCH_LIMIT`、`VISION_TIMEOUT`、`SEARCH_TIMEOUT`、`TRACE_TIMEOUT` 等 |
| [handlers.py](../src/plugins/bilibili_shot/handlers.py) | /搜B站：附图或引用截图后查找原视频。 | `handle_shot` |
| [image.py](../src/plugins/bilibili_shot/image.py) | 从命令附图或引用消息里取出图片字节。 | `image_segment`、`get_image_bytes`、`preprocess_jpeg`、`_resolve_ref` |
| [pipeline.py](../src/plugins/bilibili_shot/pipeline.py) | 把截图线索收成 B 站候选稿件。 | `ShotResult`、`hit_from_view`、`format_result`、`find_videos`、`_fetch_exact`、`_append_search`；另有 1 项模块级定义 |
| [search.py](../src/plugins/bilibili_shot/search.py) | B 站关键词搜索与 trace.moe 番剧帧检索。 | `Hit`、`strip_html`、`hits_from_search_payload`、`search_bilibili`、`anime_titles`、`search_trace_moe`；另有 4 项模块级定义 |

<a id="plugin-boardgame"></a>

### 棋类游戏（boardgame）

功能与配置：[`boardgame/README.md`](../src/plugins/boardgame/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/boardgame/__init__.py) | 棋类游戏：五子棋 / 围棋 / 黑白棋。本地目录包装并加载社区包。 | `load_community` 加载社区实现 |

<a id="plugin-bot-info"></a>

### 机器人信息（bot_info）

功能与配置：[`bot_info/README.md`](../src/plugins/bot_info/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/bot_info/__init__.py) | 轻量机器人信息：延迟、已加载插件数、当前人设；管理员可看依赖健康检查。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/bot_info/handlers.py) | /botinfo：测一次接口往返，再报已加载插件数和当前人设。 | `format_info`、`persona_label`、`measure_latency`、`handle_botinfo` |

<a id="plugin-byr-parser"></a>

### 北邮人论坛解析（byr_parser）

功能与配置：[`byr_parser/README.md`](../src/plugins/byr_parser/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/byr_parser/__init__.py) | 北邮人论坛帖子链接自动解析。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/byr_parser/handlers.py) | 群聊、私聊中的北邮人论坛链接自动响应，无需 @。 | `handle_byr`、`_has_byr` |
| [parser.py](../src/plugins/byr_parser/parser.py) | 识别北邮人帖子链接、读取论坛网页和整理首篇正文。 | `classify`、`article_url`、`parse_page`、`fetch_article`、`download_images`、`format_article`；另有 9 项模块级定义 |

<a id="plugin-chat-summary"></a>

### 群聊总结（chat_summary）

功能与配置：[`chat_summary/README.md`](../src/plugins/chat_summary/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/chat_summary/__init__.py) | 「他们在聊什么」群聊总结插件 | 从入口导入 `config`、`context`、`handlers` |
| [config.py](../src/plugins/chat_summary/config.py) | chat_summary 的配置与模型加载：触发正则、可调常量，以及复用 ai_chat/models.json 的模型选择。 | 常量 `_SUMMARY_REQUEST_RE`、`MAX_MESSAGES`、`MAX_CHARS`、`MIN_MESSAGES`、`_MODELS_FILE`、`SUMMARY_SYSTEM_PROMPT` |
| [context.py](../src/plugins/chat_summary/context.py) | chat_summary 的群聊旁听缓冲区与消息过滤。 | `recent_lines`、`_normalize`、`_is_trigger_text`、`_sender_name`、`_record` |
| [handlers.py](../src/plugins/chat_summary/handlers.py) | chat_summary 的命令注册与总结逻辑。 | `handle_record`、`handle_summary`、`handle_summary_cmd`、`_call_llm`、`_rule_trigger`、`_get_summary` |

<a id="plugin-comment-analysis"></a>

### B站评论分析（comment_analysis）

功能与配置：[`comment_analysis/README.md`](../src/plugins/comment_analysis/README.md)。共 5 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/comment_analysis/__init__.py) | 上游提供词云与字体；本地命令避免覆盖已有 B站解析。 | `load_community` 加载社区实现 |
| [analysis.py](../src/plugins/comment_analysis/analysis.py) | 复用上游词云与字体；模型配置复用项目设置，不保存讨论到聊天记忆。 | `RenderResult`、`render_result`、`grouped_samples`、`enough_content`、`model_messages`、`summarize` |
| [client.py](../src/plugins/comment_analysis/client.py) | 按视频身份抓取有限样本；不导入已有解析插件，因此各插件可独立关闭。 | `VideoRef`、`Samples`、`find_ref`、`get_comments`、`get_danmaku`、`collect` |
| [handlers.py](../src/plugins/comment_analysis/handlers.py) | 用户主动查询时分析视频；裸链接继续交给原解析器。 | `report_text`、`text_messages`、`cloud_message`、`run_analysis`、`handle_analysis`、`handle_hot`；另有 4 项模块级定义 |
| [sampling.py](../src/plugins/comment_analysis/sampling.py) | 在已经取得的有限数据中均匀选样，不把接口顺序的前部当成全部。 | `evenly`、`danmaku_sample` |

<a id="plugin-douyin-parser"></a>

### 抖音作品解析（douyin_parser）

功能与配置：[`douyin_parser/README.md`](../src/plugins/douyin_parser/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/douyin_parser/__init__.py) | 抖音分享解析插件 | 从入口导入 `config`、`parser`、`handlers` |
| [config.py](../src/plugins/douyin_parser/config.py) | douyin_parser 的配置与可调常量。 | 常量 `_URL_RE`、`_TRAILING_PUNCT`、`_SHORTLINK_HOST_RE`、`_HOST_RE`、`_ARTICLE_SHARE_CODE_RE`、`_HEADERS` 等 |
| [handlers.py](../src/plugins/douyin_parser/handlers.py) | douyin_parser 的响应器注册与回复逻辑。 | `handle_douyin`、`_fmt_count`、`_fmt_time`、`_fmt_duration`、`_format_info`、`_download_image`；另有 8 项模块级定义 |
| [parser.py](../src/plugins/douyin_parser/parser.py) | douyin_parser 的链接提取与作品解析。 | `_find_urls`、`_find_article_share_codes`、`_iter_article_share_codes`、`_has_douyin`、`_resolve_share_url`、`_parse_article`、`_parse_item`、`_fetch_info` |

<a id="plugin-elf-rss"></a>

### RSS 订阅（elf_rss）

功能与配置：[`elf_rss/README.md`](../src/plugins/elf_rss/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/elf_rss/__init__.py) | ELF_RSS 接入：复用本机 RSSHub，统一后台推送的群设置检查。 | `load_community` 加载社区实现 |

<a id="plugin-emojimix"></a>

### Emoji 合成（emojimix）

功能与配置：[`emojimix/README.md`](../src/plugins/emojimix/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/emojimix/__init__.py) | 保留上游组合数据，使用本地入口接入统一管理和限流。 | `load_community` 加载社区实现 |
| [client.py](../src/plugins/emojimix/client.py) | 有时间、体积和缓存上限的 Emoji Kitchen 下载。 | `NoCombination`、`parse_pair`、`mix`、`_validate_image`、`_download`、`_fetch_pair` |
| [handlers.py](../src/plugins/emojimix/handlers.py) | 显式命令和直接组合共用同一处理流程。 | `has_pair`、`send_pair`、`handle_command`、`handle_natural`、`_send_pair` |

<a id="plugin-exchange-rate"></a>

### 汇率查询（exchange_rate）

功能与配置：[`exchange_rate/README.md`](../src/plugins/exchange_rate/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/exchange_rate/__init__.py) | 汇率：命令查询公开参考汇率。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/exchange_rate/client.py) | 向 Frankfurter 公开接口查参考汇率，收成短卡片。 | `parse_request`、`parse_rates`、`format_convert`、`format_overview`、`fetch_card` |
| [handlers.py](../src/plugins/exchange_rate/handlers.py) | /汇率：查 Frankfurter 参考汇率，不自动推送。 | `handle_exchange` |

<a id="plugin-fabing"></a>

### 发病语录（fabing）

功能与配置：[`fabing/README.md`](../src/plugins/fabing/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/fabing/__init__.py) | 发病语录：本地目录包装并加载社区包 nonebot-plugin-random-stereotypes。 | `_bind_plain_commands` |

<a id="plugin-flo-luck"></a>

### 今日人品（flo_luck）

功能与配置：[`flo_luck/README.md`](../src/plugins/flo_luck/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/flo_luck/__init__.py) | 今日人品 (jrrp)：本地目录负责开关与数据路径，上游包负责抽幸运值。 | `load_community` 加载社区实现 |

<a id="plugin-follow-withdraw"></a>

### 跟随撤回（follow_withdraw）

功能与配置：[`follow_withdraw/README.md`](../src/plugins/follow_withdraw/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/follow_withdraw/__init__.py) | 跟随撤回：用户撤回命令消息时，Bot 跟着撤回自己的回复。 | `load_community` 加载社区实现 |

<a id="plugin-fortune"></a>

### 今日运势（fortune）

功能与配置：[`fortune/README.md`](../src/plugins/fortune/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/fortune/__init__.py) | 今日运势：本地目录负责开关与资源路径，上游包负责抽签绘图。 | `load_community` 加载社区实现 |

<a id="plugin-gitee-parser"></a>

### Gitee 仓库解析（gitee_parser）

功能与配置：[`gitee_parser/README.md`](../src/plugins/gitee_parser/README.md)。共 6 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/gitee_parser/__init__.py) | Gitee 仓库解析插件（仓库信息 + 整页截图） | 从入口导入 `config`、`api`、`summary`、`screenshot`、`handlers` |
| [api.py](../src/plugins/gitee_parser/api.py) | Gitee API：仓库信息、README 解码，以及中文介绍。 | `_format_repo`、`_request`、`_fetch_repo_info`、`_fetch_readme` |
| [config.py](../src/plugins/gitee_parser/config.py) | gitee_parser 的配置。 | 常量 `_GITEE_RE`、`_RESERVED_OWNERS`、`BROWSER_CHANNEL`、`VIEWPORT_WIDTH`、`VIEWPORT_HEIGHT`、`WAIT_MS` 等 |
| [handlers.py](../src/plugins/gitee_parser/handlers.py) | 注册 Gitee 仓库自动预览，并调用本站的信息、README、摘要和截图接口。 | `handle_gitee`、`_has_gitee` |
| [screenshot.py](../src/plugins/gitee_parser/screenshot.py) | 按 Gitee 插件的浏览器配置和图片高度上限生成仓库截图。 | `_limit_image`、`_take_screenshot` |
| [summary.py](../src/plugins/gitee_parser/summary.py) | 用 Gitee 插件的模型配置和提示词总结仓库。 | `_load_models`、`_get_summary_model`、`_summarize_repo` |

<a id="plugin-github-parser"></a>

### GitHub 仓库解析（github_parser）

功能与配置：[`github_parser/README.md`](../src/plugins/github_parser/README.md)。共 6 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/github_parser/__init__.py) | GitHub 仓库解析插件（仓库信息 + 整页截图） | 从入口导入 `config`、`api`、`summary`、`screenshot`、`handlers` |
| [api.py](../src/plugins/github_parser/api.py) | github_parser 的 GitHub API 调用。 | `_format_repo`、`_fetch_repo_info`、`_fetch_readme` |
| [config.py](../src/plugins/github_parser/config.py) | github_parser 的配置。 | 常量 `_GITHUB_RE`、`_RESERVED_OWNERS`、`BROWSER_CHANNEL`、`VIEWPORT_WIDTH`、`VIEWPORT_HEIGHT`、`WAIT_MS` 等 |
| [handlers.py](../src/plugins/github_parser/handlers.py) | 注册 GitHub 仓库自动预览，并调用本站的信息、README、摘要和截图接口。 | `handle_github`、`_has_github` |
| [screenshot.py](../src/plugins/github_parser/screenshot.py) | 按 GitHub 插件的浏览器配置和图片高度上限生成仓库截图。 | `_limit_image`、`_take_screenshot` |
| [summary.py](../src/plugins/github_parser/summary.py) | 用 GitHub 插件的模型配置和提示词总结仓库。 | `_load_models`、`_get_summary_model`、`_summarize_repo` |

<a id="plugin-gold-price"></a>

### 金价查询（gold_price）

功能与配置：[`gold_price/README.md`](../src/plugins/gold_price/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/gold_price/__init__.py) | 轻量金价查询：/金价，走公开金价接口。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/gold_price/client.py) | 向公开金价接口查行情 / 金店 / 银行 / 回收，收成短卡片。 | `parse_request`、`parse_payload`、`parse_panjia`、`format_card`、`fetch_card` |
| [handlers.py](../src/plugins/gold_price/handlers.py) | /金价：查黄金行情、金店、银行金条或回收价。 | `handle_gold` |

<a id="plugin-gptsovits-launcher"></a>

### GPT-SoVITS 启动器（gptsovits_launcher）

功能与配置：[`gptsovits_launcher/README.md`](../src/plugins/gptsovits_launcher/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/gptsovits_launcher/__init__.py) | 启动机器人时，自动拉起 GPT-SoVITS API（千花语音）。 | `_setting`、`_start_gptsovits_api`、`_stop_observation` |

<a id="plugin-group-knowledge"></a>

### 聊天知识库（group_knowledge）

功能与配置：[`group_knowledge/README.md`](../src/plugins/group_knowledge/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/group_knowledge/__init__.py) | 群知识库插件（group_knowledge） | 从入口导入 `config`、`handlers` |
| [config.py](../src/plugins/group_knowledge/config.py) | group_knowledge 的配置、文件路径与数据读写。 | `add_entry`、`remove_entry`、`search_entries`、`match_for_query`、`list_entries`、`page_of`；另有 5 项模块级定义 |
| [handlers.py](../src/plugins/group_knowledge/handlers.py) | group_knowledge 的命令注册与主逻辑。 | `handle_remember`、`handle_forget`、`handle_list_knowledge`、`handle_search_knowledge`、`handle_natural_knowledge`、`_shown`；另有 8 项模块级定义 |
| [notice.py](../src/plugins/group_knowledge/notice.py) | 群知识列表发给 QQ 的消息。正文是文字段，只在有标签时 @ 记录者。 | `pack_messages`、`build_knowledge_page` |

<a id="plugin-group-quotes"></a>

### 群聊语录（group_quotes）

功能与配置：[`group_quotes/README.md`](../src/plugins/group_quotes/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/group_quotes/__init__.py) | 本群文字语录：引用收录，按群随机或按关键词抽取。 | 从入口导入 `store`、`handlers` |
| [handlers.py](../src/plugins/group_quotes/handlers.py) | /语录：本群文字语录的收录、抽取和删除。 | `handle_quotes`、`handle_quotes_add`、`handle_quotes_del`、`extract_at_user_id` |
| [store.py](../src/plugins/group_quotes/store.py) | 本群语录库：按群隔离，引用收录，随机或按关键词抽取。 | `clip_text`、`extract_reply`、`add_quote`、`pick_quote`、`delete_quote`、`can_delete`、`format_quote`、`reset_for_tests` |

<a id="plugin-group-settings"></a>

### 群聊设置（group_settings）

功能与配置：[`group_settings/README.md`](../src/plugins/group_settings/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/group_settings/__init__.py) | 按群设置插件（group_settings） | 从入口导入 `config`、`handlers` |
| [config.py](../src/plugins/group_settings/config.py) | group_settings 的配置、文件路径与数据读写。 | `get_group_settings`、`is_plugin_disabled`、`is_quiet`、`is_quiet_blocking_plugin`、`disable_plugin`、`enable_plugin`；另有 9 项模块级定义 |
| [handlers.py](../src/plugins/group_settings/handlers.py) | group_settings 的命令注册、运行前拦截与主逻辑。 | `handle_group_settings`、`handle_group_switch`、`handle_quiet`、`_can_manage`、`_group_settings_preprocessor`、`_quiet_status`；另有 8 项模块级定义 |

<a id="plugin-hitokoto"></a>

### 一言（hitokoto）

功能与配置：[`hitokoto/README.md`](../src/plugins/hitokoto/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/hitokoto/__init__.py) | 一言：命令抽一句公开语录。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/hitokoto/client.py) | 向 Hitokoto 公开接口抽一句，收成短卡片。 | `parse_type`、`parse_payload`、`format_card`、`fetch_sentence` |
| [handlers.py](../src/plugins/hitokoto/handlers.py) | /一言：抽一句 Hitokoto，不自动推送。 | `handle_hitokoto` |

<a id="plugin-holiday"></a>

### 假期倒计时（holiday）

功能与配置：[`holiday/README.md`](../src/plugins/holiday/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/holiday/__init__.py) | 轻量假期倒计时：/假期 看周末和接下来的法定假、节日。 | 从入口导入 `calendar`、`handlers` |
| [calendar.py](../src/plugins/holiday/calendar.py) | 假期倒计时。区分本地登记的放假、调休上班和普通节日。 | `days_to_weekend`、`upcoming`、`format_card`、`weekend_line` |
| [handlers.py](../src/plugins/holiday/handlers.py) | /假期：法定假与节日倒计时，不自动推送。 | `handle_holiday` |

<a id="plugin-hot-search"></a>

### 热搜榜（hot_search）

功能与配置：[`hot_search/README.md`](../src/plugins/hot_search/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/hot_search/__init__.py) | 热搜：命令查询微博/百度实时热搜。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/hot_search/client.py) | 向微博、百度公开接口拉实时热搜，收成短卡片。 | `parse_source`、`parse_weibo`、`parse_baidu`、`format_card`、`fetch_card` |
| [handlers.py](../src/plugins/hot_search/handlers.py) | /热搜：查微博或百度实时热搜，不自动推送。 | `handle_hot` |

<a id="plugin-htmlrender-soft-shutdown"></a>

### 浏览器退出清理（htmlrender_soft_shutdown）

功能与配置：[`htmlrender_soft_shutdown/README.md`](../src/plugins/htmlrender_soft_shutdown/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/htmlrender_soft_shutdown/__init__.py) | Soft-fail nonebot_plugin_htmlrender browser shutdown. | `_apply_patch` |

<a id="plugin-image-store"></a>

### 图片管理（image_store）

功能与配置：[`image_store/README.md`](../src/plugins/image_store/README.md)。共 10 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/image_store/__init__.py) | 图片存取插件（/save 存图 → /l 检索 → /r 随机发 → /搜图 语义搜索 → /配字 表情制作） | 从入口导入 `config`、`storage`、`ocr`、`describer`、`meme`、`handlers` |
| [config.py](../src/plugins/image_store/config.py) | 图库的存储路径、检索上限和模型配置。 | `get_embedding_config`、`iter_ocr_configs`、`_get_ocr_config` |
| [describer.py](../src/plugins/image_store/describer.py) | image_store 的图片描述生成（语义检索用）。 | `describe_image`、`preprocess_image`、`_parse_description`、`_mime_from_image` |
| [embeddings.py](../src/plugins/image_store/embeddings.py) | 把图库已有的中文描述变成向量，并写入共享向量存储引擎。 | `configured`、`model_id`、`record_text`、`embed_text`、`index_record`、`is_indexed`；另有 6 项模块级定义 |
| [handlers.py](../src/plugins/image_store/handlers.py) | image_store 的命令注册与发送逻辑。 | `handle_save`、`handle_l`、`handle_search_img`、`handle_meme`、`handle_index_img`、`handle_vector_index` |
| [indexing.py](../src/plugins/image_store/indexing.py) | 按会话选择图片，分批生成描述、建立向量。命令入口负责回复和重建图。 | `described`、`description_targets`、`vector_targets`、`describe_batch`、`index_vectors`、`_by_id`；另有 2 项模块级定义 |
| [meme.py](../src/plugins/image_store/meme.py) | image_store 的表情制作模块（/配字）。 | `parse_options`、`add_text_to_image`、`_get_font`、`_fit_font_size` |
| [ocr.py](../src/plugins/image_store/ocr.py) | image_store 的文字识别（OCR）—— 双后端自动选择。 | `format_chat_ocr`、`clue_text`、`vision_fields`、`request_vision`、`_clean_utterance`、`_noise_token`；另有 8 项模块级定义 |
| [search.py](../src/plugins/image_store/search.py) | 图库文字检索与向量检索的合并。只按当前会话与保存人返回记录。 | `fuse_ranks`、`semantic_matches` |
| [storage.py](../src/plugins/image_store/storage.py) | image_store 的索引读写与图片存取。 | `_scope_of`、`_find_by_id`、`_search`、`_search_semantic`、`_get_image_bytes`、`_save_index` |

<a id="plugin-kuaishou-parser"></a>

### 快手作品解析（kuaishou_parser）

功能与配置：[`kuaishou_parser/README.md`](../src/plugins/kuaishou_parser/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/kuaishou_parser/__init__.py) | 快手分享自动解析入口。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/kuaishou_parser/handlers.py) | 快手 自动解析的薄入口。 阅读顺序：has_kuaishou 判断消息 → handle_kuaishou 调用公共处理流程。 真正的链接识别/抓取位于 src/bot_core/platform_media.py，回复位于 platform_handlers.py。 本文件导入时注册响应器，deduplicate 装饰器负责同一会话中的分享去重。 | `has_kuaishou`、`handle_kuaishou` |

<a id="plugin-memes"></a>

### 表情包制作（memes）

功能与配置：[`memes/README.md`](../src/plugins/memes/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/memes/__init__.py) | 表情包制作的本地开关入口。表情资源由上游 meme-generator 管理。 | `load_community` 加载社区实现 |
| [template_commands.py](../src/plugins/memes/template_commands.py) | Koishi 风格的模板命令。沿用本地引擎、上游图片解析、权限和调用统计。 | `list_templates`、`show_usage`、`TemplateNotice`、`make_template`、`_known_key`、`_matches` |

<a id="plugin-moji-dict"></a>

### MOJi 日语查词（moji_dict）

功能与配置：[`moji_dict/README.md`](../src/plugins/moji_dict/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/moji_dict/__init__.py) | MOJi 辞書查词与随机学习命令。 | `format_reply`、`handle_moji` |
| [card.py](../src/plugins/moji_dict/card.py) | 把 MOJi 查词结果画成适合 QQ 手机端查看的单词图片。 | `render_word_card`、`_font`、`_split_word`、`_wrap`、`_WordLayout`、`_measure_word`；另有 2 项模块级定义 |
| [client.py](../src/plugins/moji_dict/client.py) | 从 MOJi 辞書网页使用的接口读取词条和例句。 | `Word`、`Example`、`search_url`、`parse_words`、`parse_examples`、`fetch_examples`；另有 1 项模块级定义 |
| [words.py](../src/plugins/moji_dict/words.py) | /moji r 使用的常见日语词列表。 | 常量 `COMMON_WORDS` |

<a id="plugin-morning-news"></a>

### 每日早报（morning_news）

功能与配置：[`morning_news/README.md`](../src/plugins/morning_news/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/morning_news/__init__.py) | 今日早报：/早报 默认用 Grok 联网整理简报。 | 从入口导入 `config`、`push`、`handlers` |
| [config.py](../src/plugins/morning_news/config.py) | morning_news 配置：复用 ai_chat/models.json，不另存密钥。 | `clip_topic`、`get_models`、`_load_models` |
| [handlers.py](../src/plugins/morning_news/handlers.py) | /早报 即时简报；/早报推送 由管理员按群开启定时发送。 | `build_brief`、`format_brief`、`handle_morning`、`push_due`、`_admin_push` |
| [push.py](../src/plugins/morning_news/push.py) | 本群定时早报：默认关，管理员按群开启；数据在 data/morning_news_push.json。 | `parse_clock`、`due_jobs`、`set_group`、`mark_sent`、`format_status` |

<a id="plugin-multincm"></a>

### 网易云点歌（multincm）

功能与配置：[`multincm/README.md`](../src/plugins/multincm/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/multincm/__init__.py) | 网易云多选点歌：本地目录包装并加载社区包。 | `_ffmpeg_executable`、`_block_song_search` |

<a id="plugin-napcat-launcher"></a>

### NapCat 启动器（napcat_launcher）

功能与配置：[`napcat_launcher/README.md`](../src/plugins/napcat_launcher/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/napcat_launcher/__init__.py) | 启动机器人时自动拉起 NapCat。 | `_launch_napcat`、`_observe_napcat`、`_start_napcat`、`_on_bot_connect`、`_on_bot_disconnect` |
| [console_notify.py](../src/plugins/napcat_launcher/console_notify.py) | 独立进程写 NapCat 控制台；不能在 bot 进程或后台线程中直接调用。 | `write_console`、`main` |
| [console_utf8.py](../src/plugins/napcat_launcher/console_utf8.py) | 先准备 NapCat 的 UTF-8 控制台，并提供后续编码修正。 | `main`、`launch`、`_diagnostic`、`_napcat_launcher_pids`、`_set_console_output_utf8`、`_prepare_launch_console` |
| [notify.py](../src/plugins/napcat_launcher/notify.py) | 向 Windows 和 NapCat 控制台发出连接状态提示。 | `show_balloon`、`discover_napcat_console_pids`、`write_napcat_console`、`notify_connection`、`disconnect_notice`、`reconnect_notice`；另有 7 项模块级定义 |

<a id="plugin-nbnhhsh"></a>

### 缩写翻译（nbnhhsh）

功能与配置：[`nbnhhsh/README.md`](../src/plugins/nbnhhsh/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/nbnhhsh/__init__.py) | 缩写翻译（能不能好好说话）：本地目录包装并加载社区包。 | `load_community` 加载社区实现 |

<a id="plugin-oil-price"></a>

### 油价查询（oil_price）

功能与配置：[`oil_price/README.md`](../src/plugins/oil_price/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/oil_price/__init__.py) | 轻量油价查询：/油价 地区，走公开油价接口。 | 从入口导入 `config`、`client`、`handlers` |
| [client.py](../src/plugins/oil_price/client.py) | 向公开油价接口查 92/95/98/0#，收成短卡片。 | `resolve_region`、`parse_payload`、`format_card`、`fetch_card` |
| [config.py](../src/plugins/oil_price/config.py) | oil_price 配置与本会话上次查询的地区。 | `reset_for_tests`、`get_last_region`、`set_last_region` |
| [handlers.py](../src/plugins/oil_price/handlers.py) | /油价：按地区查汽油柴油，同一会话记住上次地区。 | `handle_oil` |

<a id="plugin-oopz-monitor"></a>

### Oopz 房间监控（oopz_monitor）

功能与配置：[`oopz_monitor/README.md`](../src/plugins/oopz_monitor/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/oopz_monitor/__init__.py) | 「Oopz 房间进出推送」插件 | 从入口导入 `config`、`client` |
| [client.py](../src/plugins/oopz_monitor/client.py) | oopz_monitor 的 Oopz 连接与事件处理。 | `_handle_voice`、`_push_to_groups`、`_connect_oopz`、`_start_oopz`、`_stop_oopz` |
| [config.py](../src/plugins/oopz_monitor/config.py) | oopz_monitor 的配置加载。 | `_load_config` |

<a id="plugin-pic-search"></a>

### 图片搜源（pic_search）

功能与配置：[`pic_search/README.md`](../src/plugins/pic_search/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/pic_search/__init__.py) | 网络以图搜源：与本地图库 /搜图 分开，缺少 API Key 时给出配置提示。 | `load_community` 加载社区实现 |

<a id="plugin-pick-one"></a>

### 随机抽人（pick_one）

功能与配置：[`pick_one/README.md`](../src/plugins/pick_one/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/pick_one/__init__.py) | 随机抽人、抽选项或抽数字。 | 从入口导入 `pick`、`handlers` |
| [handlers.py](../src/plugins/pick_one/handlers.py) | /抽人：群里抽群友；带选项或数字时在参数里抽。 | `handle_draw` |
| [pick.py](../src/plugins/pick_one/pick.py) | 抽人 / 抽选项 / 抽数字，纯函数，不访问 QQ。 | `parse_request`、`eligible_members`、`pick_member`、`pick_choice`、`roll_number`、`format_member` |

<a id="plugin-pixiv-parser"></a>

### Pixiv 作品解析（pixiv_parser）

功能与配置：[`pixiv_parser/README.md`](../src/plugins/pixiv_parser/README.md)。共 9 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/pixiv_parser/__init__.py) | Pixiv 作品链接解析与自然语言搜索插件。 | 从入口导入 `config`、`parser`、`handlers`、`search_handlers` |
| [config.py](../src/plugins/pixiv_parser/config.py) | pixiv_parser 的链接识别、网络请求和回复行为配置。 | `proxy` |
| [handlers.py](../src/plugins/pixiv_parser/handlers.py) | pixiv_parser 的消息规则与自动回复处理。 | `handle_pixiv`、`_has_pixiv` |
| [image_search.py](../src/plugins/pixiv_parser/image_search.py) | 用 QQ 图片反查 Pixiv 原作品；只在用户使用 /pixivai 时上传图片。 | `image_segment`、`require_api_key`、`pixiv_candidates`、`search_by_image`、`_resolve_ref`、`_get_image_bytes`；另有 1 项模块级定义 |
| [llm.py](../src/plugins/pixiv_parser/llm.py) | 自然语言 → Pixiv 搜索工具。模型不生成作品编号，清单来自真实搜索。 | `run_search`、`_explain_search`、`_SearchResults`、`_run_search` |
| [page_clues.py](../src/plugins/pixiv_parser/page_clues.py) | 从 Pixiv 作品页截图抽出作品 ID、标题、作者。 | `is_fatal_image_error`、`fill_ids`、`parse_vision_json`、`search_queries`、`extract_clues` |
| [parser.py](../src/plugins/pixiv_parser/parser.py) | Pixiv 链接提取、作品信息请求、图片下载与合并转发。 | `iter_text_values`、`clean_url`、`extract_illust_id`、`find_illust_ids`、`looks_like_pixiv`、`is_public_work`；另有 12 项模块级定义 |
| [search.py](../src/plugins/pixiv_parser/search.py) | Pixiv 公开标签搜索与选号状态，只保存网站实际返回的作品。 | `search_artworks`、`public_results`、`chat_key`、`new_request`、`clear`、`remember`；另有 2 项模块级定义 |
| [search_handlers.py](../src/plugins/pixiv_parser/search_handlers.py) | Pixiv 搜索命令与自然语言入口，图片发送复用作品解析器。 | `handle_pixivai`、`handle_pixivtag`、`handle_natural_pixiv`、`_show_work`、`_run_search`、`_send_illust`；另有 3 项模块级定义 |

<a id="plugin-plugin-manager"></a>

### 全局插件开关（plugin_manager）

功能与配置：[`plugin_manager/README.md`](../src/plugins/plugin_manager/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/plugin_manager/__init__.py) | 插件总开关的加载入口；实现与 /plugin 注册位于 handlers.py。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/plugin_manager/handlers.py) | QQ 插件总开关的命令适配层：权限校验、参数分派和状态回复。 | `handle_switch`、`_is_admin`、`_list_plugins`、`_toggle`、`_render_list`、`_toggle_all`；另有 2 项模块级定义 |

<a id="plugin-poke-back"></a>

### 自动回戳（poke_back）

功能与配置：[`poke_back/README.md`](../src/plugins/poke_back/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/poke_back/__init__.py) | 「回戳」插件 | `handle_poke`、`_poke_key`、`_reserve`、`_send_avatar_meme` |

<a id="plugin-private-bookmarks"></a>

### 私聊收藏（private_bookmarks）

功能与配置：[`private_bookmarks/README.md`](../src/plugins/private_bookmarks/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/private_bookmarks/__init__.py) | 仅维护者本人在私聊中可用的收藏箱。 | `save_bookmark`、`find_bookmark`、`_private_owner`、`_summary`、`_deliver` |
| [capture.py](../src/plugins/private_bookmarks/capture.py) | 从用户明确引用或附上的 QQ 消息提取可收藏内容。 | `CaptureError`、`capture`、`_web_link`、`_card_text`、`_read_local_image`、`_read_image_reference`；另有 7 项模块级定义 |
| [store.py](../src/plugins/private_bookmarks/store.py) | 私聊收藏的 SQLite 存取，条目和图片在同一事务提交。 | `normalize`、`Bookmark`、`BookmarkStore` |

<a id="plugin-quote-quiz"></a>

### 猜群友（quote_quiz）

功能与配置：[`quote_quiz/README.md`](../src/plugins/quote_quiz/README.md)。共 7 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/quote_quiz/__init__.py) | 群聊答题游戏。NoneBot 扫描到这个目录时，导入 handlers 来注册命令。 | 从入口导入 `handlers` |
| [cards.py](../src/plugins/quote_quiz/cards.py) | 本地绘制 QQ 题卡。只画题干和选项，发图不可用时给出等价的纯文字。 | `question_text`、`render_card` |
| [game.py](../src/plugins/quote_quiz/game.py) | 按机器人和群管理限时答题。收答案不等网络，计时器和手动揭晓共用一次结算。 | `Game`、`lock_for`、`cancel`、`start`、`advance`、`shutdown`；另有 4 项模块级定义 |
| [handlers.py](../src/plugins/quote_quiz/handlers.py) | 注册 /猜群友、/答题 和对局中的单字母作答。授权、投稿和退出只操作发命令者本人。 | `parse_start`、`handle_quick`、`handle_answer`、`handle_quiz`、`handle_notice`、`_name`；另有 10 项模块级定义 |
| [history.py](../src/plugins/quote_quiz/history.py) | 只读查询获准的本群 ChatRecorder 记录，合并本人投稿，按北京时间统计口头禅。 | `Bank`、`load_bank`、`annual_summary`、`_parse_row`、`_records` |
| [questions.py](../src/plugins/quote_quiz/questions.py) | 把获准的本群文字变成单选题。题面和答案分开，计分与画图都使用同一份选项。 | `Question`、`build_questions`、`demo_questions`、`_key`、`_select`、`_fake`；另有 1 项模块级定义 |
| [store.py](../src/plugins/quote_quiz/store.py) | 本群题材的授权与投稿。只保存玩家主动提交的内容，不复制聊天记录库。 | `Line`、`clean_text`、`nickname`、`unique_names`、`path_for`、`read`；另有 7 项模块级定义 |

<a id="plugin-reminders"></a>

### 定时提醒（reminders）

功能与配置：[`reminders/README.md`](../src/plugins/reminders/README.md)。共 5 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/reminders/__init__.py) | 自然语言提醒插件（reminders） | 从入口导入 `config`、`time_parser`、`handlers` |
| [config.py](../src/plugins/reminders/config.py) | reminders 的配置、文件路径与数据读写。 | `list_reminders`、`add_reminder`、`remove_reminder`、`get_due_reminders`、`is_current_reminder`、`mark_fired`；另有 7 项模块级定义 |
| [handlers.py](../src/plugins/reminders/handlers.py) | reminders 的命令注册、后台轮询与通知发送。 | `handle_remind`、`handle_my_reminders`、`handle_cancel_remind`、`handle_natural_remind`、`_fire_reminder`、`_start_poll` |
| [notice.py](../src/plugins/reminders/notice.py) | 提醒通知的 QQ 消息。群里只 @ 创建者，正文不当成 CQ 码再解析。 | `clip_notice_text`、`build_reminder_notice` |
| [time_parser.py](../src/plugins/reminders/time_parser.py) | 提醒时间均按北京时间计算，不调用模型。 | `parse_time`、`looks_like_request`、`parse_reminder_message`、`_now`、`_hour_number`、`_extract_clock`；另有 4 项模块级定义 |

<a id="plugin-repeat-machine"></a>

### 群聊复读（repeat_machine）

功能与配置：[`repeat_machine/README.md`](../src/plugins/repeat_machine/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/repeat_machine/__init__.py) | 「复读机」插件 | `break_interrupted_round`、`handle_repeat`、`_load_early_repeat_users`、`_chat_key`、`_is_command`、`_extract_repeatable`；另有 1 项模块级定义 |

<a id="plugin-rsshub-launcher"></a>

### RSSHub 启动器（rsshub_launcher）

功能与配置：[`rsshub_launcher/README.md`](../src/plugins/rsshub_launcher/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/rsshub_launcher/__init__.py) | 启动机器人时，自动拉起本地 RSSHub 服务（推特监控的数据源）。 | `_child_environment`、`_start_rsshub` |

<a id="plugin-shut-up"></a>

### 引用撤回（shut_up）

功能与配置：[`shut_up/README.md`](../src/plugins/shut_up/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/shut_up/__init__.py) | 「闭嘴」插件 | `handle_shut_up`、`_load_config`、`_values`、`_spoken`、`_is_shut_up` |

<a id="plugin-steam-monitor"></a>

### Steam 游戏监控（steam_monitor）

功能与配置：[`steam_monitor/README.md`](../src/plugins/steam_monitor/README.md)。共 11 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/steam_monitor/__init__.py) | Steam 账号绑定 + 游戏进出监控插件 | 从入口导入 `config`、`api`、`steamid`、`card`、`handlers` |
| [animation.py](../src/plugins/steam_monitor/animation.py) | 小通知卡的动态头像：限制解码尺寸、帧数、输出大小和同时渲染数。 | `render_gif`、`build_notification` |
| [api.py](../src/plugins/steam_monitor/api.py) | steam_monitor 的 Steam Web API 调用层。 | `_api_get`、`_get_summaries`、`_get_owned_games_full`、`_get_profile_game_achievements_cached`、`_get_profile_equipped_cached`、`_download_image` |
| [card.py](../src/plugins/steam_monitor/card.py) | steam_monitor 的「账号信息卡片」绘制。 | `_render_card`、`_build_card`、`_render_notify_background`、`_render_notify_card` |
| [config.py](../src/plugins/steam_monitor/config.py) | steam_monitor 的配置、文件路径与数据读写。 | `_get_client`、`_load_bindings`、`_save_bindings`、`_load_state`、`_save_state`、`_load_cache` |
| [group_status.py](../src/plugins/steam_monitor/group_status.py) | 只查询当前群的绑定；重复 Steam 账号合并显示，未知状态不猜测离线。 | `group_bindings`、`format_status` |
| [handlers.py](../src/plugins/steam_monitor/handlers.py) | steam_monitor 的命令注册与后台轮询。 | `_start_polling`、`handle_bind`、`handle_info`、`handle_test_card`、`handle_group_status` |
| [image_cache.py](../src/plugins/steam_monitor/image_cache.py) | 仅缓存校验成功的图片字节：按 URL 复用，过期和容量限制防止内存持续增长。 | `get_image`、`close`、`_prune` |
| [monitor.py](../src/plugins/steam_monitor/monitor.py) | Steam 后台监控：原子记录变化、按目标投递、有限重试与低频游戏库检查。 | `drain_events`、`poll_once`、`poll_library_once`、`_bindings_by_account`、`_enabled_library`、`_append_event`；另有 23 项模块级定义 |
| [steamid.py](../src/plugins/steam_monitor/steamid.py) | steam_monitor 的 SteamID 识别与转换。 | `_account_to_64`、`_personal_id`、`_steamid2_to_64`、`_steamid3_to_64`、`_extract_from_url`、`_resolve_steamid` |
| [transitions.py](../src/plugins/steam_monitor/transitions.py) | Steam 状态转换：只计算，不访问网络、不写文件，方便离线验证。 | `observe`、`targets_for`、`target_is_current`、`fmt_duration`、`transition_messages`、`library_change`；另有 5 项模块级定义 |

<a id="plugin-tarot"></a>

### 塔罗牌占卜（tarot）

功能与配置：[`tarot/README.md`](../src/plugins/tarot/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/tarot/__init__.py) | 塔罗牌：本地目录包装，指定资源路径并加载社区包。 | `load_community` 加载社区实现 |

<a id="plugin-today-history"></a>

### 历史上的今天（today_history）

功能与配置：[`today_history/README.md`](../src/plugins/today_history/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/today_history/__init__.py) | 历史上的今天：命令查询中文维基当天大事。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/today_history/client.py) | 向中文维基「On this day」拉当天大事，收成短卡片。 | `parse_month_day`、`parse_events`、`format_card`、`fetch_history` |
| [handlers.py](../src/plugins/today_history/handlers.py) | /历史上的今天：查 Wikimedia 当天大事，不自动推送。 | `handle_history` |

<a id="plugin-traffic-limit"></a>

### 北京限行查询（traffic_limit）

功能与配置：[`traffic_limit/README.md`](../src/plugins/traffic_limit/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/traffic_limit/__init__.py) | 北京尾号限行：/限行，按市政府通告本地计算。 | 从入口导入 `rules`、`handlers` |
| [handlers.py](../src/plugins/traffic_limit/handlers.py) | /限行：北京今日尾号，也可查明天、本周或某个尾号。 | `handle_limit` |
| [rules.py](../src/plugins/traffic_limit/rules.py) | 北京机动车尾号限行：按京政发〔2026〕5号本地计算。 | `parse_request`、`restriction`、`format_today`、`format_week`、`format_card` |

<a id="plugin-translate"></a>

### 文本翻译（translate）

功能与配置：[`translate/README.md`](../src/plugins/translate/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/translate/__init__.py) | 翻译：命令把一段文字译成中文或指定语言。 | 从入口导入 `client`、`handlers` |
| [client.py](../src/plugins/translate/client.py) | 向 Google 公开翻译接口译一段文字，收成短卡片。 | `parse_request`、`parse_payload`、`guess_target`、`format_card`、`fetch_card` |
| [handlers.py](../src/plugins/translate/handlers.py) | /翻译：把一段文字或引用消息译成中文或指定语言。 | `handle_translate`、`reply_text` |

<a id="plugin-twitter-monitor"></a>

### X 动态订阅（twitter_monitor）

功能与配置：[`twitter_monitor/README.md`](../src/plugins/twitter_monitor/README.md)。共 7 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/twitter_monitor/__init__.py) | 推特（X）博主更新监控插件 | 从入口导入 `config`、`feed`、`forward`、`handlers` |
| [config.py](../src/plugins/twitter_monitor/config.py) | twitter_monitor 的配置与状态读写。 | `_load_config`、`_save_config`、`_load_state`、`_save_state`、`_max_images`、`_proxy`；另有 2 项模块级定义 |
| [feed.py](../src/plugins/twitter_monitor/feed.py) | twitter_monitor 的 RSS / Atom / JSON 解析与拉取。 | `error_summary`、`_normalize_unicode`、`_local`、`_child_text`、`_desc_html`、`_item_link`；另有 11 项模块级定义 |
| [forward.py](../src/plugins/twitter_monitor/forward.py) | twitter_monitor 的图片下载与「合并转发」发送。 | `_download_image`、`_fmt_time`、`_forward_text`、`_send_one`、`_send_to_groups`、`_deliver_one` |
| [handlers.py](../src/plugins/twitter_monitor/handlers.py) | twitter_monitor 的命令注册与后台轮询。 | `_poll_once`、`_start_polling`、`handle_subscribe`、`handle_unsubscribe`、`handle_list`、`handle_test` |
| [names.py](../src/plugins/twitter_monitor/names.py) | 把订阅账号与 RSS 中的显示昵称对应起来。 | `AmbiguousNameError`、`_link_parts`、`_account_input`、`_is_account_input`、`_remember_name`、`_label`；另有 3 项模块级定义 |
| [user_search.py](../src/plugins/twitter_monitor/user_search.py) | 用 RSSHub 已配置的登录凭据搜索 X 用户，返回用于挑选订阅的公开资料。 | `UserSearchError`、`search_people`、`_auth_token`、`_api_metadata`、`_profile`、`_valid_account`；另有 2 项模块级定义 |

<a id="plugin-video-description-parser"></a>

### QQ 与微信视频简介解析（video_description_parser）

功能与配置：[`video_description_parser/README.md`](../src/plugins/video_description_parser/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/video_description_parser/__init__.py) | 解析 QQ 短视频和微信视频号分享到 QQ 的作品简介。 | 从入口导入 `handlers` |
| [config.py](../src/plugins/video_description_parser/config.py) | 视频简介解析插件的请求与回复限制。 | 常量 `REQUEST_TIMEOUT`、`MAX_REDIRECTS`、`MAX_HTML_BYTES`、`MAX_REPLY_CHARS`、`HEADERS` |
| [handlers.py](../src/plugins/video_description_parser/handlers.py) | 收到支持的 QQ 视频分享时，只回复简介文字。 | `description_messages`、`handle_video_description`、`_has_video_share` |
| [parser.py](../src/plugins/video_description_parser/parser.py) | 从 QQ 消息卡片和公开网页中提取视频简介。 | `Share`、`platform_for_url`、`find_share`、`description_from_html`、`fetch_public_description`、`format_reply`；另有 6 项模块级定义 |

<a id="plugin-video-gif"></a>

### 视频转 GIF（video_gif）

功能与配置：[`video_gif/README.md`](../src/plugins/video_gif/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/video_gif/__init__.py) | 视频片段转 GIF 入口。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/video_gif/handlers.py) | 引用 QQ 视频、公开视频分享，或使用当前会话的最近视频。 | `video_source`、`bili_video`、`handle_gif`、`_qq_video`、`_resolve_cached`、`_shared_video` |

<a id="plugin-weather"></a>

### 天气查询（weather）

功能与配置：[`weather/README.md`](../src/plugins/weather/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/weather/__init__.py) | 轻量天气查询：/天气 城市，走 wttr.in 文本接口。 | 从入口导入 `config`、`client`、`handlers` |
| [client.py](../src/plugins/weather/client.py) | 向 wttr.in 查实时天气，解析一行文本，不渲染网页。 | `clip_city`、`parse_wttr_line`、`format_card`、`fetch_weather` |
| [config.py](../src/plugins/weather/config.py) | weather 配置与本会话上次查询的城市。 | `reset_for_tests`、`get_last_city`、`set_last_city` |
| [handlers.py](../src/plugins/weather/handlers.py) | /天气：按城市查 wttr.in，同一会话记住上次城市。 | `usage_text`、`handle_weather` |

<a id="plugin-web-demo"></a>

### 宝可梦与猫图（web_demo）

功能与配置：[`web_demo/README.md`](../src/plugins/web_demo/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/web_demo/__init__.py) | 外接 API 练习。/poke 查询 JSON，/cat 下载图片，两个入口共用请求与异常处理。 | `handle_poke`、`handle_cat`、`_pokemon_text`、`_cat_image`、`_request` |

<a id="plugin-weibo-parser"></a>

### 微博帖子解析（weibo_parser）

功能与配置：[`weibo_parser/README.md`](../src/plugins/weibo_parser/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/weibo_parser/__init__.py) | 微博单条内容链接自动解析。 | 从入口导入 `parser`、`handlers` |
| [handlers.py](../src/plugins/weibo_parser/handlers.py) | 微博单条内容自动响应。 | `handle_weibo`、`_has_weibo` |
| [parser.py](../src/plugins/weibo_parser/parser.py) | 微博单条内容：尝试公开移动端详情，失败时使用 QQ 分享卡片。 | `classify`、`fetch_post`、`format_post`、`_bid_to_id`、`_time`、`_image_url`；另有 6 项模块级定义 |

<a id="plugin-what2eat"></a>

### 饮食推荐（what2eat）

功能与配置：[`what2eat/README.md`](../src/plugins/what2eat/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/what2eat/__init__.py) | 今天吃/喝什么：本地目录开关，资源路径，再按包名加载。 | `load_community` 加载社区实现 |

<a id="plugin-whitelist"></a>

### 命令白名单（whitelist）

功能与配置：[`whitelist/README.md`](../src/plugins/whitelist/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/whitelist/__init__.py) | 分插件命令白名单插件。 | `_load_config`、`_is_command`、`_whitelist_gate`、`_show` |

<a id="plugin-who-at-me"></a>

### 谁艾特我（who_at_me）

功能与配置：[`who_at_me/README.md`](../src/plugins/who_at_me/README.md)。共 1 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/who_at_me/__init__.py) | 谁艾特我：记录群内 @/回复，查询时合并转发。 | `load_community` 加载社区实现 |

<a id="plugin-wordcloud"></a>

### 群聊词云（wordcloud）

功能与配置：[`wordcloud/README.md`](../src/plugins/wordcloud/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/wordcloud/__init__.py) | 词云和聊天记录数据库接入；定时发送同样遵守本群禁用和安静模式。 | `load_community` 加载社区实现 |
| [usage.py](../src/plugins/wordcloud/usage.py) | 词云命令的输入提示。只识别明确的命令，不在这里读群记录或修改定时任务。 | `unmatched_usage`、`query_error` |

<a id="plugin-x-parser"></a>

### X 帖子解析（x_parser）

功能与配置：[`x_parser/README.md`](../src/plugins/x_parser/README.md)。共 5 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/x_parser/__init__.py) | X 单条帖子链接自动解析，以及 /搜X 截图搜原帖。 | 从入口导入 `parser`、`handlers`、`shot_handlers` |
| [handlers.py](../src/plugins/x_parser/handlers.py) | X 链接自动响应；优先于普通 AI 对话。 | `handle_x_post`、`_has_x_post` |
| [parser.py](../src/plugins/x_parser/parser.py) | X 帖子：按 ID 取内容，登录态优先于近期时间线。 | `classify`、`fetch_post`、`format_post`、`_username`、`_format_time`、`_outbound_proxy`；另有 9 项模块级定义 |
| [shot.py](../src/plugins/x_parser/shot.py) | 从 X / Twitter 截图抽出帖子编号、账号和正文，再按 ID / SauceNAO / 搜索补全。 | `fill_ids`、`parse_vision_json`、`find_posts`、`format_result` |
| [shot_handlers.py](../src/plugins/x_parser/shot_handlers.py) | /搜X：附图或引用截图后查找原帖。 | `handle_shot` |

<a id="plugin-xianyu-parser"></a>

### 闲鱼商品解析（xianyu_parser）

功能与配置：[`xianyu_parser/README.md`](../src/plugins/xianyu_parser/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/xianyu_parser/__init__.py) | 闲鱼商品解析插件 | 从入口导入 `config`、`parser`、`handlers` |
| [config.py](../src/plugins/xianyu_parser/config.py) | xianyu_parser 的配置。 | 常量 `_URL_RE`、`_TRAILING_PUNCT`、`_XIANYU_KEYWORDS`、`_SHORT_TARGET_RE`、`_HEADERS`、`_MTOP_HEADERS` 等 |
| [handlers.py](../src/plugins/xianyu_parser/handlers.py) | xianyu_parser 的消息规则与响应器注册。 | `handle_xianyu`、`_has_xianyu`、`_first_url` |
| [parser.py](../src/plugins/xianyu_parser/parser.py) | xianyu_parser 的链接提取与商品解析。 | `_find_urls`、`_extract_item_id`、`_resolve_url`、`_mtop_call`、`_fetch_item`、`_format_info`、`_send_forward` |

<a id="plugin-xiaoheihe-parser"></a>

### 小黑盒帖子解析（xiaoheihe_parser）

功能与配置：[`xiaoheihe_parser/README.md`](../src/plugins/xiaoheihe_parser/README.md)。共 5 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/xiaoheihe_parser/__init__.py) | 小黑盒（xiaoheihe）内容解析插件（帖子图文） | 从入口导入 `config`、`signing`、`parser`、`handlers` |
| [config.py](../src/plugins/xiaoheihe_parser/config.py) | xiaoheihe_parser 的配置。 | 常量 `_SHARE_RE`、`_WEB_RE`、`_API_PARAMS`、`_HEADERS`、`_DEBUG`、`ENABLE_AI_SUMMARY` 等 |
| [handlers.py](../src/plugins/xiaoheihe_parser/handlers.py) | xiaoheihe_parser 的消息规则与响应器注册。 | `handle_xiaoheihe`、`_has_xiaoheihe` |
| [parser.py](../src/plugins/xiaoheihe_parser/parser.py) | xiaoheihe_parser 的链接识别与内容解析。 | `_find_refs`、`_classify_url`、`_resolve_url`、`_parse_post_content`、`_fetch_post`、`_send_forward` |
| [signing.py](../src/plugins/xiaoheihe_parser/signing.py) | 小黑盒接口的 hkey 请求签名。 | `RequestSigner` |

<a id="plugin-xiaohongshu-parser"></a>

### 小红书笔记解析（xiaohongshu_parser）

功能与配置：[`xiaohongshu_parser/README.md`](../src/plugins/xiaohongshu_parser/README.md)。共 4 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/xiaohongshu_parser/__init__.py) | 小红书笔记解析插件 | 从入口导入 `config`、`parser`、`handlers` |
| [config.py](../src/plugins/xiaohongshu_parser/config.py) | xiaohongshu_parser 的配置。 | 常量 `_URL_RE`、`_TRAILING_PUNCT`、`_SHORTLINK_HOST_RE`、`_NOTE_ID_PATH_RE`、`_HEADERS`、`_TIMEOUT` 等 |
| [handlers.py](../src/plugins/xiaohongshu_parser/handlers.py) | xiaohongshu_parser 的消息规则与响应器注册。 | `handle_xiaohongshu`、`_has_xiaohongshu`、`_first_url` |
| [parser.py](../src/plugins/xiaohongshu_parser/parser.py) | xiaohongshu_parser 的链接提取与笔记解析。 | `_find_urls`、`_extract_initial_state`、`_parse_note`、`_fetch_note`、`_format_info`、`_send_forward` |

<a id="plugin-youtube-parser"></a>

### YouTube 视频解析（youtube_parser）

功能与配置：[`youtube_parser/README.md`](../src/plugins/youtube_parser/README.md)。共 2 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/youtube_parser/__init__.py) | YouTube 分享自动解析入口。 | 从入口导入 `handlers` |
| [handlers.py](../src/plugins/youtube_parser/handlers.py) | YouTube 自动解析的薄入口。 阅读顺序：has_youtube 判断消息 → handle_youtube 调用公共处理流程。 真正的链接识别/抓取位于 src/bot_core/platform_media.py，回复位于 platform_handlers.py。 本文件导入时注册响应器，deduplicate 装饰器负责同一会话中的分享去重。 | `has_youtube`、`handle_youtube` |

<a id="plugin-zhihu-parser"></a>

### 知乎链接解析（zhihu_parser）

功能与配置：[`zhihu_parser/README.md`](../src/plugins/zhihu_parser/README.md)。共 3 个 Python 文件。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [__init__.py](../src/plugins/zhihu_parser/__init__.py) | 知乎问题、回答和专栏文章链接自动解析。 | 从入口导入 `parser`、`handlers` |
| [handlers.py](../src/plugins/zhihu_parser/handlers.py) | 知乎问题、回答、文章链接自动响应。 | `handle_zhihu`、`_has_zhihu` |
| [parser.py](../src/plugins/zhihu_parser/parser.py) | 知乎公开内容：接口、网页元数据与 QQ 分享卡片逐级读取。 | `classify`、`fetch_content`、`format_content`、`_Images`、`_time`、`_from_json`；另有 1 项模块级定义 |

<a id="scripts"></a>

## 辅助脚本 `scripts/`

这些脚本不是日常消息入口。有的脚本会请求真实网站、启动登录浏览器或安装依赖，
执行前先看模块说明和参数；不要把查看脚本当成已经执行检查。

| 文件 | 职责 | 主要函数、类或入口 |
|---|---|---|
| [analyze_audio.py](../scripts/analyze_audio.py) | 分析 wav 音频的能量分布，帮你找到「有说话」的时间段。 | `rms_db`、`main` |
| [backup_ai_chat.py](../scripts/backup_ai_chat.py) | CLI: python scripts/backup_ai_chat.py [--images] [--keep N] | `main` |
| [build_source_index.py](../scripts/build_source_index.py) | 从源码结构生成阅读索引；解析源码与目录，不加载任何业务插件。 | `summary`、`entries`、`table`、`build_index`、`main`、`_defined_names`；另有 8 项模块级定义 |
| [build_zuan_union.py](../scripts/build_zuan_union.py) | Build deduped union of Chinese roast sentence corpora. Prints counts only. | `normalize`、`unescape_sql_str`、`add`、`load_json_list`、`load_sqlite`、`load_maren`；另有 6 项模块级定义 |
| [cc_sticker_tool.py](../scripts/cc_sticker_tool.py) | Claude Code 试用的只读 MCP 服务。仅搜索本次提供的图卡文字。 | `search_catalog`、`main` |
| [chatgpt_plus_login.py](../scripts/chatgpt_plus_login.py) | 通过本机浏览器连接 ChatGPT 套餐。项目根目录执行 python -m scripts.chatgpt_plus_login。 | `authorization_url`、`LoopbackServer`、`LoopbackCallback`、`open_authorization_browser`、`get_callback`、`verified_subject`；另有 3 项模块级定义 |
| [check_command_catalog.py](../scripts/check_command_catalog.py) | 离线核对命令清单与实际注册。只读源码和公开命令名，不加载业务插件。 | `inspect_registrations`、`check_name_collisions`、`check_catalog`、`_export_names`、`_literal`、`_registration`；另有 7 项模块级定义 |
| [check_community_plugins.py](../scripts/check_community_plugins.py) | 在隔离目录验证社区插件加载，不连接 QQ、不启动外部服务、不读取生产密钥。 | `main`、`_parse_args`、`_initialize`、`_load_plugins`、`_command_rules`、`_matches_text`；另有 8 项模块级定义 |
| [check_media_network.py](../scripts/check_media_network.py) | 公开作品的联网诊断；默认只取元数据，不连接QQ。 | `main` |
| [check_media_plugins.py](../scripts/check_media_plugins.py) | 隔离加载新解析器与 GIF，验证响应器注册和公共规则，不连接 QQ。 | 模块顶层检查流程；执行前先读源码与参数说明 |
| [check_runtime_dashboard.py](../scripts/check_runtime_dashboard.py) | 离线浏览器检查健康面板。ASGI 请求在内存中处理，不监听端口、不连接 Bot。 | `main` |
| [compare_steam_cards.py](../scripts/compare_steam_cards.py) | 同一套合成数据对比本项目与 Steam-info 原版绘图；不修改线上实现。 | `package`、`font`、`encoded`、`main` |
| [compat_wheel.py](../scripts/compat_wheel.py) | 社区兼容包的离线构建步骤。验证上游内容，应用指定修改，最后为成品生成 RECORD。 | `write_wheel`、`build_wheel`、`_patch_source`、`_metadata`、`_read_files` |
| [diagnose_steam.py](../scripts/diagnose_steam.py) | 只读 Steam 连通性诊断；不启动插件，不读写游戏缓存，不输出密钥或代理地址。 | `load_modules`、`diagnose`、`_check_proxy`、`_requests`、`_error_info`、`_player`；另有 3 项模块级定义 |
| [install_community_plugins.py](../scripts/install_community_plugins.py) | 安装本项目选用的社区插件，保留 Python 3.14 的兼容依赖。 | `build_compat_wheel`、`main` |
| [login_cookies.py](../scripts/login_cookies.py) | 在独立 Edge 浏览器里登录网站，并把 Cookie 保存在本机供机器人使用。 | `main`、`_allowed`、`_save` |
| [nonebot_plugin_fortune_config.py](../scripts/patches/nonebot_plugin_fortune_config.py) | 抽签插件安装时使用的兼容配置，负责校验签文、主题和资源路径。 | `PluginConfig`、`ThemesFlagConfig`、`FortuneConfig`、`DateTimeEncoder`、`group_rules_transfer`、`specific_rules_transfer`；另有 5 项模块级定义 |
| [prepare_ref_audio.py](../scripts/prepare_ref_audio.py) | 把用户拿来的任意音/视频，转成 GPT-SoVITS 参考音频（16kHz 单声道 wav）。 | `main` |
| [preview_help_menus.py](../scripts/preview_help_menus.py) | 离线生成帮助菜单样例，便于调整卡片和表格后检查实际排版。 | `preview` |
| [setup_new_community_plugins.py](../scripts/setup_new_community_plugins.py) | 准备抽签和谁艾特我兼容包与抽签资源。直接运行会下载资源并安装依赖。 | `build_fortune_wheel`、`build_who_at_me_wheel`、`prepare_fortune_resources`、`main`、`_get`、`_download_wheel`；另有 1 项模块级定义 |
| [sync_command_docs.py](../scripts/sync_command_docs.py) | 从公开命令清单同步 README 与完整参考；--check 只核对，不写文件。 | `cell`、`plugin_section`、`replace_section`、`outputs`、`sync`、`_command_rows`；另有 5 项模块级定义 |
| [test_gptsovits.py](../scripts/test_gptsovits.py) | 测试本地 GPT-SoVITS 的 /tts 接口是否正常（API 启动后才能用）。 | `main` |
| [test_oopz.py](../scripts/test_oopz.py) | 测试 Oopz 房间进出监听（独立小脚本，不依赖 NoneBot）。 | `main`、`_read_env`、`_mask` |

<a id="dashboard-static"></a>

## 监控台前端 `_message_dashboard/static/`

阅读顺序为 `index.html` → `app.js` → `features.js` / `health.js`，样式在 `app.css`。
浏览器脚本用页面元素 ID 协作，接口由同插件的 `web.py` 提供。

| 文件 | 职责 | 主要函数或阅读位置 |
|---|---|---|
| [app.css](../src/plugins/_message_dashboard/static/app.css) | 页面颜色、间距、布局、附件和健康表格样式，以及手机端响应规则。 | `:root` 配色、`.sidebar`、`.composer`、`.plugin-panel`、`.health-panel`、`@media` |
| [app.js](../src/plugins/_message_dashboard/static/app.js) | 页面状态、访问验证、群/Bot 筛选、消息轮询、历史翻页和消息绘制。 | `api`、`loadOverview`、`loadMessages`、`messageRow`；`window.dashboard` 提供共享入口 |
| [features.js](../src/plugins/_message_dashboard/static/features.js) | 发送群文字与查询回执、按需展开附件，以及群级/全局插件开关。 | `updateComposer`、`queryReceipt`、`loadContent`、`renderSegments`、插件管理的 `refresh`/`toggle` |
| [health.js](../src/plugins/_message_dashboard/static/health.js) | 获取并显示插件阶段健康、资源占用、缓存观测和外部服务状态。 | `cacheText`、`refresh`；使用 `window.dashboard.request` 请求后台 |
| [index.html](../src/plugins/_message_dashboard/static/index.html) | 监控台页面结构、表单与元素 ID；按顺序加载三个浏览器脚本。 | `message-list`、`send-text`、`plugin-list`、`health-panel`；不是函数模块 |

<a id="sticker-static"></a>

## 表情审核前端 `ai_chat/sticker_audit_static/`

审核接口由 `sticker_audit.py` 提供。两个前端分别管理令牌和图片预览。

| 文件 | 职责 | 主要函数或阅读位置 |
|---|---|---|
| [app.css](../src/plugins/ai_chat/sticker_audit_static/app.css) | 审核列表、预览卡、表单和窄屏布局。 | 卡片与筛选控件样式 |
| [app.js](../src/plugins/ai_chat/sticker_audit_static/app.js) | 加载列表、延迟获取预览图、释放离屏图片和提交标注。 | `load`、`render`、`showImage`、`releaseImage`、`postBatch` |
| [index.html](../src/plugins/ai_chat/sticker_audit_static/index.html) | 表情审核页的令牌、筛选、检索和批量补标入口。 | `token`、`filters`、`list`、`batch` |

<a id="startup-files"></a>

## 配套启动文件（另计 3 个）

这 3 个文件也可作为启动流程的阅读入口，数量单独列出，不改变上面的 Python 和前端计数。
RSSHub 的依赖目录与真实环境配置仍不属于阅读索引范围。

| 文件 | 职责 | 主要阅读位置 |
|---|---|---|
| [rsshub-server/server.mjs](../deploy/rsshub-server/server.mjs) | 先读取同目录环境配置，再加载 RSSHub 包并监听本机 HTTP；由 rsshub_launcher 启动。 | `顶层初始化顺序、路由加载与 /_qqbot1/health` |
| [启动QQ机器人.bat](../deploy/启动QQ机器人.bat) | 从工作区进入 qqbot1，检查虚拟环境的 nb.exe 后启动机器人，停止后保留窗口提示。 | `cd /d、虚拟环境存在性检查、nb.exe run` |
| [qqbot1/start_all.bat](../start_all.bat) | 以批处理所在目录定位项目虚拟环境并运行 NoneBot，外部服务交给 launcher 管理。 | `%~dp0、cd /d、nb.exe run` |
