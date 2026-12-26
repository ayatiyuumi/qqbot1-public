# 小黑盒帖子解析（xiaoheihe_parser）

群里或私聊里出现小黑盒（Heybox）帖子链接时，我会自动整理内容；不用特意 `@` 我。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd xiaoheihe_parser` 显示自己可用的普通入口；`/adm cmd xiaoheihe_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送小黑盒帖子链接或分享卡片：图文发聊天记录，无配图的视频帖发简介，无需 @。
<!-- command-catalog:end -->

## 支持识别的形式

1. 分享链接：`https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id=xxx&...`
   （也兼容不带 `web/` 的版本，以及 `www.` / `m.` 开头的域名）
2. 网页链接：`https://www.xiaoheihe.cn/app/bbs/link/xxx`
3. QQ 分享的小程序卡片（从 `meta.detail_1.qqdocurl` / `url` / `jumpUrl` 取链接）

## 回复方式

1. 带配图的帖子只发一条**合并转发（聊天记录）**，放完整正文和全部图片。
2. 没有配图的视频帖发一条带封面的简介，并提示「暂不支持转发视频」。
3. 聊天记录发不出去时，改发简介。

带视频的帖子跳过 AI 摘要，包括同时带配图的帖子。普通长图文须取得至少 800 个非空白
字符的正文才生成最多 100 字的摘要。卡片和聊天记录均会忽略视频帖中的旧摘要字段。

## 依赖

- `httpx`（项目已装，无需额外安装）

## 说明

- 自动触发（`rule=_has_xiaoheihe`），无命令。
- 小黑盒接口要求 `hkey / nonce / _time` 签名，算法已在 `signing.py` 中实现。
- 公开帖子无需登录 Cookie 即可解析；小黑盒接口若改版可能导致解析失败，此时会给出友好提示。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-xiaoheihe-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

消息同时含无关分享卡片与正确帖子链接时，先核对卡片平台，避免取错目标；异形卡片字段安全跳过。
