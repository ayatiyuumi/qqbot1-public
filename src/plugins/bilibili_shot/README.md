# B站截图搜视频（bilibili_shot）

把别人正在看的 B 站播放器截图发给我，我会尽量找回原视频。没有公开的全站帧检索，所以只走命令触发的漏斗：先读画面里的 BV / 标题 / UP / 弹幕，再搜 B 站；番剧画面会问 [trace.moe](https://trace.moe/)，用番名回搜投稿。

把截图和 `/搜B站` 一起发，或先引用截图再发命令。不会旁听普通群图。

识图复用图库的视觉配置，默认用 Grok。没有密钥时退回本地 OCR。B 站搜索可选用已有的 `BILIBILI_COOKIE`。trace.moe 只接受相似度达到门槛的结果。

管理名为 `bilibili_shot`：支持全局/本群开关、普通命令白名单和 `/cmd bilibili_shot`；群安静时暂停命令响应。Python 修改需要重启机器人。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd bilibili_shot` 显示自己可用的普通入口；`/adm cmd bilibili_shot` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/搜B站 [图片]` | 从播放器截图找原视频；可附图或引用截图 | `/原视频`、`/截图搜b站` | `bilibili_shot` 普通命令白名单 |

使用说明：

- 只在发送命令时运行，不会旁听普通群图。
- 先读画面里的 BV/标题/UP/弹幕，再搜索 B 站；番剧画面会走 trace.moe。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-bilibili-shot)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
