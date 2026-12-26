# 动漫角色识别（anime_trace）

接入 [nonebot-plugin-anime-trace](https://github.com/tomorinao-www/nonebot-plugin-anime-trace) 0.2.3，调用 AnimeTrace 的角色识别接口。发送 `/识别角色` 并附图，或引用图片再发送命令；`/识别角色 gal` 使用 Galgame 模型。缺图时会等待补图。

本地入口把上游的宽泛关键词触发收紧为完整命令，防止普通消息中的网址和“识别角色”同时出现时误触发。默认优先级为 4。可在 `.env.prod` 覆盖 `ANIMETRACE_CMD`、`ANIMETRACE_KEYWORD`、`ANIMETRACE_PRIORITY` 及上游模型参数，改后重启。

识别要上传图片到外部识别服务，需要网络；结果取决于图库与图片质量。没有新增本地业务数据文件。依赖由项目安装脚本统一安装。

管理名为 `anime_trace`：支持 `/plugin`、本群开关、普通命令白名单和 `/cmd anime_trace`。群安静模式会暂停识别响应。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd anime_trace` 显示自己可用的普通入口；`/adm cmd anime_trace` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/识别角色 [gal\|动漫] [图片]` | 识别图片角色；可附图、引用图片或随后补图 | — | `anime_trace` 普通命令白名单 |

使用说明：

- 调用 AnimeTrace 网络接口；默认动漫模型，gal 切换 Galgame 模型。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-anime-trace)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
