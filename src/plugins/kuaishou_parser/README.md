# 快手作品解析（kuaishou_parser）

自动识别 `v.kuaishou.com` 短链、`kuaishou.com/short-video/` 和分享落地页
`*.m.chenzhongtech.com/fw/photo/`，无需 @。返回标题、作者、时长、封面/图片和原链接。
有普通视频地址时可引用分享 `/转gif`。

使用公开页面中的 `window.INIT_STATE`，不执行网页脚本；站点要求登录或风控时提示重试。
可选 `KUAISHOU_COOKIE` 使用现有配置读取工具，勿把真实值写入文档或 Git。
解析数据采用共享 `ParsedShare`，发送成功后同群 10 分钟去重；不同群分别处理。
接入 `parser` 任务观测、群设置和 Web 健康记录。没有定时监控或新增帐号订阅。

入口：`handlers.py`；抓取：`src/bot_core/platform_media.py`；依赖 httpx/Pillow。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd kuaishou_parser` 显示自己可用的普通入口；`/adm cmd kuaishou_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送快手视频链接或短链：自动返回公开标题、作者、图片和时长，无需 @。

使用说明：

- 平台要求登录或风控时可能无法取得作品；发送成功后同群 10 分钟去重。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-kuaishou-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
