# Gitee 仓库解析（gitee_parser）

仿照 github_parser，群聊和私聊发送 Gitee 仓库链接时自动返回：仓库信息、中文 AI 项目总结、仓库主页整页截图。无需 @，每条消息只解析第一条有效仓库链接。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd gitee_parser` 显示自己可用的普通入口；`/adm cmd gitee_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送 Gitee 仓库链接：自动返回信息、AI 项目总结和整页截图，无需 @。
<!-- command-catalog:end -->

## 支持的链接

- `https://gitee.com/用户或组织/仓库`
- 仓库内的 `/tree/...`、`/blob/...`、issue 等子页面，统一解析仓库主页。
- 带 `.git` 的 HTTPS 克隆地址、`www.gitee.com` 和 JSON 分享卡片中的链接。
- 排除 API、搜索、登录等网站栏目，不支持自建 Gitee 域名及 SSH 地址。

## 配置和依赖

- `config.py`：截图默认使用系统 Edge（`BROWSER_CHANNEL = "msedge"`），最大图片高度 12000，README 最多交给模型 6000 字符。
- 总结优先复用 `ai_chat/models.json` 中的 `grok` 配置。缺少可用模型时跳过总结，禁用 ai_chat 导致文件路径变化时也会跳过。
- 可选环境配置 `GITEE_TOKEN`（系统环境变量或 `.env.prod`），作为官方 API 的 `access_token` 传递。不填先尝试匿名访问。不要使用有权读取敏感私有仓库的 token 来服务公开群聊。
- 依赖与 GitHub 插件相同：`httpx`、`Pillow`、`playwright`。缺少截图组件时安装：`.venv\Scripts\python.exe -m pip install playwright Pillow`。默认 Edge 无需下载 Chromium。
- 没装 Playwright、网页要求登录、API 限流等情况会降级；信息与截图能成功哪部分就返回哪部分。截图使用未登录浏览器，不携带 API token。
- 无本地持久化数据。新插件由 `src/plugins` 自动发现，重启机器人生效。

## 开关

- `/plugin 关 gitee_parser`：全局关闭，重启生效；需 `plugin_manager` 角色。
- `/group switch 关 gitee_parser`：本群立即关闭，需 `group_settings` 角色；安静模式同样会暂停自动解析。

## 模块

`config.py` 配置；`api.py` 仓库 API 与 Base64 README 解码；`summary.py` AI 总结；`screenshot.py` 整页截图；`handlers.py` 链接识别及回发。各模块独立于 github_parser，不会因其被关闭而失效。

接口依据：[Gitee 官方 API 文档](https://gitee.com/api/v5/swagger)。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-gitee-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
