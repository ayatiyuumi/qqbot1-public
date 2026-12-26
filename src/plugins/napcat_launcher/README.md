# NapCat 启动器（napcat_launcher）

机器人启动完成后，自动运行同级 `NapCat.Shell` 里的
`launcher-win10-user.bat`。因此以后只需执行 `nb run`，不必单独启动 NapCat。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd napcat_launcher` 显示自己可用的普通入口；`/adm cmd napcat_launcher` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 启动就绪后检查 QQ 连接并按需拉起 NapCat；登录失效时提示扫码，无 QQ 命令。
<!-- command-catalog:end -->

## 工作规则

- 没有 QQ 进程：自动启动 NapCat。若 `config/` 中恰好只有一个
  `onebot11_账号.json`，会使用 NapCat 已保存的登录记录快速登录；首次使用或
  多账号配置时仍会弹出二维码登录流程。
- 启动后的三分钟内会监视 `NapCat.Shell/cache/qrcode.png`。如果自动登录失效并
  生成了新二维码，插件会在 NoneBot 控制台打印醒目警告、自动打开二维码图片，
  并显示置顶的 Windows 提示框；正常快速登录时不会弹窗，也不会打开旧二维码。
- QQ 已运行：等待最多 15 秒让 bot 账号的 NapCat 重连 NoneBot；连接成功就不重复启动。
- 只有桌面 QQ 账号在运行、bot 尚未连接：自动另开 bot 的 NapCat QQ 实例，
  不需要退出桌面 QQ。若需要扫码，请扫描新生成的二维码登录 bot 账号。
- 单账号配置下，等待重连超时后还会检查本项目、同账号的 NapCat 注入器是否
  已在运行；如果是，则保留该实例，不重复启动 / 登录。如果一直连不上，检查
  现有 NapCat 的 OneBot 连接日志，而不是继续另开相同账号。
- 进程查询分为“找到 / 未找到 / 无法确认”。查询超时或权限不足时会再试一次，
  仍无法确认就停止本次自动启动。独立启动进程在跨进程锁中再检查一次，防止
  两个 `nb run` 同时拉起同账号；锁会随进程退出自动释放。
- **先准备独立 UTF-8 日志窗口，再启动 NapCat**，避免最早的中文输出已经按
  GBK 显示成乱码。之后再由独立进程监视三分钟，覆盖控制台重建或编码重置；
  不会改变桌面 QQ 或 NoneBot 日志窗口的代码页。
- 编码检查使用 Win32 快照与程序完整路径，只检查本项目注入器；同一项目最多
  一个编码监视器，不再每半秒运行 `tasklist`。二维码监视在 OneBot 连接成功或
  机器人关闭时结束，避免登录成功后再弹扫码提示。
- 启动检测与等待都在后台，关闭机器人只停止观测，不结束已运行的 QQ。
- 辅助进程的阶段、退出码与异常类型保存在项目 `.runtime/launchers/`；
  `napcat-helper.log` 为启动诊断，`napcat-encoding.log` 为编码诊断，每份最多
  2 MiB、保留三份备份。记录不含账号、子进程命令行或 WebUI Token。
- Web 监控台展示等待连接、等待扫码、已连接、断线、启动失败和无法确认等状态。
- 运行中若 OneBot 反向 WebSocket 断开，会在 NapCat 日志窗口打印醒目横幅，并弹出
  Windows 托盘通知；自动重连成功后再提示一次。新拉起 NapCat 的首次连接不提示，
  复用已有 NapCat 后首次恢复连接会提示。
  横幅由独立的 `console_notify.py` 辅助进程写入，超时为五秒；bot 只通过标准输入
  传入文字。`FreeConsole` / `AttachConsole` 会影响整个进程并重置信号处理器，
  禁止放进 bot 的后台线程，否则会导致原终端停止显示日志、Ctrl+C 无法停止 bot。
  同时在 `NapCat.Shell/napcat.mjs` 里补了官方缺失的「连接成功 / 已重新连接」日志，
  该补丁在下次启动 NapCat 后生效。
- 修改代码页只影响之后的输出，已经显示的乱码不会自动变回中文。
- NapCat 目录自动按项目相对位置定位，迁移整个 `Nonebot` 文件夹后无需改路径。

## 关闭自动启动

拥有 `plugin_manager` 角色的用户可在 QQ 中发送 `/plugin 关 napcat_launcher`，重启机器人后生效。
权限配置见 [COMMANDS.md](../../../docs/COMMANDS.md)。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-napcat-launcher)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
