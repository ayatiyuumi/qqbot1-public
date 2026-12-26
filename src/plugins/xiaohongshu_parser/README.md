# 小红书笔记解析（xiaohongshu_parser）

群里或私聊里出现小红书笔记时，我会自动整理标题、作者和正文。
（**不需要 @ 机器人**）。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd xiaohongshu_parser` 显示自己可用的普通入口；`/adm cmd xiaohongshu_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送小红书 App 分享短链或分享卡片：自动解析；网页链接需带有效 xsec_token。
<!-- command-catalog:end -->

## 支持识别的形式

1. 完整链接：`https://www.xiaohongshu.com/explore/{note_id}`
2. 发现页链接：`https://www.xiaohongshu.com/discovery/item/{note_id}`
3. 短链接（App“复制链接”最常见）：`https://xhslink.com/xxxx`、`https://xhslink.cn/xxxx`
4. QQ 分享的小红书小程序卡片（从卡片里取跳转链接）

## 原理简述

小红书没有公开免登录 API，本插件走“抓网页”路线：

短链跟随重定向（拿到 `xsec_token`）→ 请求笔记网页 → 从 `window.__INITIAL_STATE__`
抠出详情 → 兜底用 og 元标签 / JSON-LD → 组织成文字 + 封面图回发。

## 依赖

- `httpx`（项目已装，无需额外安装）

## 说明

- 视频笔记只展示平台原始内容。视频类型、视频字段及网页回退中的 VideoObject、视频元标签
  都会跳过 AI 摘要。普通图文须取得至少 800 个非空白字符的正文才生成最多 100 字的摘要。
- 小红书笔记**必须带 `xsec_token`** 才能访问。短链重定向后自带 token，所以一般正常。
- 直接发不带 token 的“干净链接”（网页地址栏复制的 `.../explore/{id}`）会返回 404，
  机器人会提示改用 App「复制链接」或小程序卡片。
- 需登录、已删除、私密或触发风控的笔记会返回“无法解析”提示。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-xiaohongshu-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

异形卡片不再导致规则崩溃；网页 JSON 的正文不会因出现 undefined、NaN、Infinity 而被改写。以 // 开头的图片地址会先补 https，再下载。
