# GitHub 仓库解析（github_parser）

群里或私聊里出现 `github.com` 仓库链接时，我会自动帮你看一眼（不用特意 `@` 我）：
拉取仓库信息、用 AI 总结项目作用、打开仓库主页截一张整页长图，一起发回聊天。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd github_parser` 显示自己可用的普通入口；`/adm cmd github_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送 GitHub 仓库链接：自动返回信息、AI 项目总结和整页截图，无需 @。
<!-- command-catalog:end -->

## 触发方式

- 自动识别 `https://github.com/<用户或组织>/<仓库>` 链接（无命令）。
- 只解析第一条链接；仓库主页、`/tree/...`、`/blob/...`、带 `.git` 的克隆地址都能识别，
  统一按「仓库主页」处理。

## 做了什么

1. 调 GitHub 官方 API 拉取仓库信息：名称、简介、星标数、Fork 数、语言、License、标签、链接。
2. 拉取 README，交给 AI 模型生成一段中文「项目作用总结」（复用 ai_chat 的模型配置）。
3. 用无头浏览器（Playwright）打开仓库主页，**滚动触发懒加载后截整页长图**。
4. 发回「仓库信息 + 项目总结 + 截图」。

## 首次使用（重要）

1. 安装 playwright（截图依赖）：

   ```powershell
   .venv\Scripts\python.exe -m pip install playwright
   ```

   默认复用系统自带的 **Microsoft Edge**（`BROWSER_CHANNEL = "msedge"`），
   **不需要**再下载浏览器。

2. （可选）配置 token 提高 API 限额：在 `.env.prod` 写 `GITHUB_TOKEN=ghp_xxx`。
   不填也能用，只是限额从 5000 次/小时降到 60 次/小时。

3. 重启机器人，丢一个 GitHub 链接测试。

## 配置（`config.py`）

| 常量 | 含义 | 默认 |
|---|---|---|
| `BROWSER_CHANNEL` | 浏览器通道；`"msedge"`=系统 Edge，`None`=chromium（需 `playwright install chromium`） | `"msedge"` |
| `VIEWPORT_WIDTH` / `VIEWPORT_HEIGHT` | 截图时网页排版窗口大小 | 1280 / 900 |
| `WAIT_MS` | 滚动后等待懒加载渲染的时间（毫秒） | 3000 |
| `NAV_TIMEOUT_MS` | 页面加载超时（毫秒） | 30000 |
| `SCREENSHOT_MAX_HEIGHT` | 整页截图最大高度（像素），超过等比压矮 | 12000 |
| `SUMMARY_MODEL_COMMAND` | 项目总结用 ai_chat 里哪个模型（command 名） | `deepseek` |
| `README_MAX_CHARS` | 交给模型的 README 最大字符数（截断控 token） | 6000 |
| `GITHUB_TOKEN`（`.env.prod`） | 可选 token，提高 API 限额 | 空 |

## 依赖

- `httpx`（项目已装）
- `playwright`（需手动安装）
- `Pillow`（项目已装，用于超高截图的等比压缩）

## 说明

- 未安装 playwright 时插件仍能正常加载（不影响机器人启动），只是触发时截图失败、
  会给出安装提示；仓库信息部分仍会正常返回。
- 「项目作用总结」复用 `ai_chat/models.json` 里的模型（默认 `grok`），**无需单独配 Key**。
  若该配置不可用，机器人会跳过总结、照常返回仓库信息和截图。
- GitHub API 未登录限流是 60 次/小时，频繁使用时建议配置 `GITHUB_TOKEN`。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-github-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

QQ JSON 卡片先解码再识别仓库链接；无关栏目不会挡住后面的仓库链接，句尾标点和空克隆名称得到处理。未取得仓库证据时跳过 AI 总结；异常总结响应保留已有仓库信息和截图流程。
