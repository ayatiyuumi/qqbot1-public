# 浏览器退出清理（htmlrender_soft_shutdown）

启动辅助：在进程退出时更柔和地关闭 nonebot-plugin-htmlrender 的浏览器，减少残留。
无 QQ 命令；默认随本地插件目录加载。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd htmlrender_soft_shutdown` 显示自己可用的普通入口；`/adm cmd htmlrender_soft_shutdown` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 进程退出时柔和关闭 htmlrender 浏览器，减少残留；无 QQ 命令。
<!-- command-catalog:end -->
