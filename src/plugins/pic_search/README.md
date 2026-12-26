# 图片搜源（pic_search）

接入 [YetAnotherPicSearch](https://github.com/lgc-NB2Dev/YetAnotherPicSearch) 2.0.10，以 SauceNAO、Ascii2D 等搜索引擎寻找图片出处。

入口改为 `/搜源`，已有图库的 `/搜图` 继续用于本地图片。发送命令并附图、引用图片，或按提示补图；`/搜源 -h` 查看上游的搜索引擎参数。默认关闭无命令自动搜图，避免普通群图片触发联网搜索。

上游要求 `SAUCENAO_API_KEY`。在 [SauceNAO 账户页面](https://saucenao.com/user.php?page=search-api) 申请后写入 `.env.prod` 并重启；不要把密钥贴入公开文档。未配置时仍可启动机器人，`/搜源` 会显示设置提示。

默认借用项目统一出站代理；显式配置上游 `PROXY` 时以用户配置为准。反查需要访问外部服务；结果、额度和响应速度取决于搜索引擎。上游缓存及配置按包实现存储，不应当作源码批量修改。

PicImageSearch 的兼容 wheel 仅放宽 lxml 的旧版本上限，重建方法与验证范围见 [社区插件接入说明](../../../docs/COMMUNITY_PLUGINS.md)。

管理名为 `pic_search`：支持全局/本群开关、普通命令白名单和 `/cmd pic_search`；群安静时暂停命令响应。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd pic_search` 显示自己可用的普通入口；`/adm cmd pic_search` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

| 主命令与参数 | 功能 | 别名（参数相同） | 使用条件 |
|---|---|---|---|
| `/搜源 [图片]` | 联网查图片出处，可附图、引用图片或随后补图 | — | `pic_search` 普通命令白名单 |
| `/搜源 -h` | 查看搜索引擎、参数和缓存清理帮助 | 同上 | `pic_search` 普通命令白名单 |

使用说明：

- 需配置 SAUCENAO_API_KEY；未配置时只回复设置提示。
- 网络搜源使用 /搜源，本地图库继续使用 /搜图。
<!-- command-catalog:end -->

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-pic-search)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
