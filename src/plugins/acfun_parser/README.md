# AcFun 视频解析（acfun_parser）

自动识别 `acfun.cn/v/ac编号`，无需 @。返回标题、作者、时长、封面和原链接。
可引用分享 `/转gif`；HLS 视频只下载覆盖所需片段的分段，不下载整段视频。

通过独立的 `yt-dlp` 进程获取公开元数据，不在自动预览时下载整个视频。
子进程限制为 45 秒，输出上限 2 MB，失败或取消后回收进程。
受限作品保留原链接并提示重试。使用统一 `ParsedShare`、同群成功发送后 10 分钟去重，
接入 `parser` 任务观测、群开关、Web 健康记录。没有新增帐号订阅。

入口：`handlers.py`；抓取：`src/bot_core/platform_media.py`；依赖项目声明的 yt-dlp。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd acfun_parser` 显示自己可用的普通入口；`/adm cmd acfun_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送 acfun.cn/v/ac编号：自动解析公开视频信息与封面，无需 @。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-acfun-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
