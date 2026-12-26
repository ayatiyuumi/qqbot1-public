# 闲鱼商品解析（xianyu_parser）

群里或私聊里出现闲鱼商品分享时，我会自动整理标题、价格、地区和商品图。
（**不需要 @ 机器人**）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd xianyu_parser` 显示自己可用的普通入口；`/adm cmd xianyu_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送闲鱼 App 分享短链、goofish 商品页或分享卡片：自动解析标题、价格和商品图。

使用说明：

- 淘宝短链需带「闲鱼」字样才会解析，避免误伤淘宝/天猫分享。
<!-- command-catalog:end -->

## 支持识别的形式

1. App「复制链接」口令（最常见）：`【闲鱼】https://m.tb.cn/h.xxxx?tk=... 「标题」`
2. 同类短链：`https://e.tb.cn/h.xxxx?tk=...`（同一条消息里需要出现「闲鱼」）
3. 闲鱼网页：`https://www.goofish.com/item?id=...`、`https://h5.m.goofish.com/item?itemId=...`
4. 旧版网页：`https://2.taobao.com/item.htm?id=...`
5. QQ 分享卡片（从卡片里取跳转链接）

淘宝/天猫也使用 `m.tb.cn` 短链。没有「闲鱼 / 咸鱼 / goofish」字样时，本插件不会去抢这些链接。

## 回复方式

1. 只发一条**合并转发（聊天记录）**，放完整描述和全部商品图，不再另发简介。
2. 聊天记录发不出去时，改发带商品图的简介。

## 原理简述

闲鱼没有公开免登录商品 API。本插件走：

短链页里的 `var url` 取出 `itemId` → 请求 `mtop.taobao.idle.item.info`
（公开 H5 接口，不需要 Cookie）→ 可选补充卖家昵称和想要数 → 组织成文字 + 图片回发。

## 依赖

- `httpx`（项目已装，无需额外安装）

## 说明

- 自动触发（`rule=_has_xianyu`），无命令。
- 已删除、下架或风控拦截的商品会返回简短提示，不会把登录页当成商品正文。
- 商品图来自 `img.alicdn.com`；某一张下载失败不影响文字回复。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-xianyu-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。
