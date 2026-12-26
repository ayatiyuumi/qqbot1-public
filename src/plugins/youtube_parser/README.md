# YouTube 视频解析（youtube_parser）

自动识别 `youtube.com/watch?v=...`、`youtu.be` 和 Shorts/embed/live 单视频链接，无需 @。
返回标题、作者、时长、封面和原链接；普通可下载视频可引用分享 `/转gif`。
频道与播放列表不触发，正在直播的视频不转换 GIF。

使用独立 `yt-dlp` 进程，最长 45 秒、元数据上限 2 MB，自动预览不下载整个视频。
优先使用共享出站代理；JS 挑战使用项目声明的 `yt-dlp-ejs` 与本机 Node.js。
受限、需登录、区域限制或网络不可达时提示重试，原链接仍保留。
接入统一 `ParsedShare`、同群发送成功后 10 分钟去重、`parser` 任务观测、群设置与 Web 健康记录。
没有新增帐号订阅。

入口：`handlers.py`；抓取：`src/bot_core/platform_media.py`；依赖 yt-dlp、yt-dlp-ejs。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd youtube_parser` 显示自己可用的普通入口；`/adm cmd youtube_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送 YouTube watch/Shorts 或 youtu.be 单视频链接：自动预览，无需 @。

使用说明：

- 需网络可达，JS 挑战使用 Node.js；登录或区域限制可能无法解析。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-youtube-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
