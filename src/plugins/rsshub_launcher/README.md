# RSSHub 启动器（rsshub_launcher）

启动机器人时，自动拉起本地 RSSHub 服务（`twitter_monitor` 的数据源）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd rsshub_launcher` 显示自己可用的普通入口；`/adm cmd rsshub_launcher` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 随机器人启动拉起或复用本地 RSSHub，无 QQ 命令；已有独立服务不随机器人重启退出。
<!-- command-catalog:end -->

## 效果

- 只需 `nb run`，就会同时启动「机器人 + RSSHub」。
- 已有服务通过身份检查时复用；其他程序占用端口时显示冲突，不重复启动或接管。

## 配置（`__init__.py` 顶部）

| 常量 | 含义 | 默认 |
|---|---|---|
| `RSSHUB_DIR` | RSSHub 目录 | 自动定位到与 `qqbot1` 同级的 `rsshub-server`，迁移后无需改 |
| `_PORT` | 监听端口（需与 `server.mjs` 的 PORT 一致） | 1200 |
| `_LOG_FILE` | 启动日志 | `rsshub-server/logs/launcher.log` |

## 说明

- 用 `subprocess.Popen` + `DETACHED_PROCESS` 让 node 成为独立后台进程，与机器人进程解耦，
  机器人热重载/重启时 RSSHub 不会被一起杀掉。
- 无命令，随 `driver.on_startup` 执行。
- 实际命令为 `node --use-env-proxy server.mjs`，Node.js 必须支持此启动参数。
- 启动前通过 `src/proxy_access.py` 选择统一代理，传入子进程的 `HTTP_PROXY` /
  `HTTPS_PROXY`，并让本机地址绕过代理。修改代理后需重启独立 RSSHub 服务，
  仅重启机器人会复用已有进程。
- 使用工作区根下的 `rsshub-server/`，不是 `qqbot1/rsshub-server/`。
- 启动与身份检查在后台完成：优先读取 `/_qqbot1/health`，只返回服务标识；
  旧版独立服务兼容检查首页 RSSHub 标题，因此更新代码无需强制终止已有服务。
- 新启动方式由独立 Python 转发器运行 Node 并轮换日志，每份最多 2 MiB、三份
  备份；机器人重启不会停止服务或日志转发器。已有旧进程仍使用原来的日志方式，
  下次该独立服务重启才会使用轮换方式。
- TCP 连接探测最多等待 5 秒，让 Windows 的关闭端口来得及返回连接拒绝；避免误判状态未知而跳过启动。
- 跨进程锁避免多个机器人同时启动服务；启动后最长等待 120 秒就绪，之后每
  30 秒只读检查。Web 监控台显示启动中、已就绪、断开、端口冲突或无法确认。
- 启动失败的 PID / 退出码 / 异常类型另保存在 `.runtime/launchers/`，不会把
  RSSHub 输出或认证信息送到监控台。

## 依赖

- 本地需装好 Node.js，且 `rsshub-server` 的依赖已 `npm install`。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-rsshub-launcher)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

共享 ExternalService 在停止并等待启动线程时拒绝重复 start，保留停止标记，防止迟来的启动线程提交新进程。停止仍只结束观测，不关闭已有独立服务。
