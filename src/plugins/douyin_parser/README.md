# 抖音作品解析（douyin_parser）

群里或私聊里出现抖音分享时，我会自动整理平台返回的视频、图文或文章详情。
（**不需要 @ 机器人**）。

无网址的文章口令也会触发，但目前只能识别分享文本里的标题和口令，
**不能免费还原口令并读取文章正文**；机器人会明确说明这个限制。

<!-- command-catalog:start -->
## 命令与触发

本节由 `src/command_catalog.py` 生成。运行中 `/cmd douyin_parser` 显示自己可用的普通入口；`/adm cmd douyin_parser` 显示自己有角色权限的管理入口。菜单默认渲染为分页图片，末尾加 `文字` 可复制命令。`[参数]` 可省略，`a|b` 表示择一。

本插件没有 QQ 斜杠命令。

触发或后台行为：

- 发送抖音短链、作品/文章链接或分享卡片：自动解析平台返回的内容，无需 @。
- 纯文章口令会识别标题并说明限制；暂时无法免费还原口令并取得正文。
<!-- command-catalog:end -->

## 支持识别的形式

1. App 复制文本里的短链接：`https://v.douyin.com/xxxxxxx/`
2. 网页版完整链接：`https://www.douyin.com/video/{id}`、`https://www.douyin.com/note/{id}`
3. 分享落地页：`https://www.iesdouyin.com/share/video/{id}/`、`.../share/note/{id}/`
4. QQ 分享的抖音小程序卡片（从 `meta.detail_1.qqdocurl` 取链接）
5. 文章网页链接：`https://www.douyin.com/article/{id}`（是否取得正文取决于平台返回的数据）
6. 无网址的文章口令，例如：

   ```text
   8:/ 01/16 :7pm A@B.xy 【文章标题】长按复制打开抖音，即可阅读文章 ➝➝DemoTest1234ˇˇ
   ```

   也识别 `〖文章标题〗…︽︽口令︽︽` 形式与消息中的换行。
   这类文本只识别标题和口令，回复“暂时无法免费还原口令并读取正文”。
   口令不是作品编号，不能直接拼为 `v.douyin.com` 短链；只发送裸口令不会触发。

## 回复方式

- 图文作品、文章只发一条**合并转发（聊天记录）**，不再另发简介。
  图文按“文字/图片/图片…”拆开（图片最多 9 张，可调）。
  文章在平台返回真实正文时按多个文字气泡放正文，并附文章配图；正文不因摘要上限截断。平台标记 `has_more` 时注明“只返回了部分正文”。
- 视频只发一条带封面的文字简介，不下载视频文件。
- 聊天记录发不出去时，改发带封面的简介。
- 纯文章口令只发送限制说明，不冒充已读取正文，也不补发合并转发。

## 原理简述

短链跟随重定向 → 请求分享落地页 → 从页面内嵌 JSON（`window._ROUTER_DATA` /
`RENDER_DATA`）抠出详情 → 兜底降级到抖音详情 JSON 接口（必要时自动注册 ttwid cookie）。

文章详情使用 `article_info.article_title`、`article_content` JSON 中的 `markdown`，
以及 `fe_data` JSON 中的 `image_list`。没有正文时不会把标题当成完整文章。
分享页中的推荐作品会按作品编号排除，防止返回其它内容。

## 纯文章口令的当前限制（2026-10-11）

实测上面的口令拼成短链会跳到抖音首页，不能取得文章编号。
公开文章页也可能只返回网站配置，正文仍须由作品详情接口提供。
本轮没有找到可免费、匿名且实测成功的口令还原接口，没有接入收费服务。
如果 App 的分享菜单提供“复制链接”，可以发送带抖音网址的完整分享文本；
仍只有口令时，本插件会保留标题与口令并说明正文尚未取得。

字段依据为原作者公开的 [文章解析代码](https://github.com/ikenxuan/karin-plugin-kkk/blob/main/packages/core/src/platform/douyin/push/render.ts)
与 [文章响应类型](https://github.com/ikenxuan/amagi/blob/main/packages/response-types/src/generated/douyin/TextWork/TextWork_V0.ts)。
新增格式识别、文章字段和回复路径由 `tests/test_douyin_share_codes.py` 离线回归覆盖；
离线通过不代表这个具体口令已经取得正文，也不代表已在真实 QQ 中成功收发。

## 依赖

- `httpx`（项目已装，无需额外安装）

## 说明

- 抖音接口/页面结构不定期变化，已删除、仅自己可见或触发风控的作品可能解析失败，
  会给出友好提示。

## 源码阅读

第一次看代码可先读 [从零开始读代码](../../../docs/CODE_READING.md)，再看 [本插件的完整模块索引](../../../docs/SOURCE_INDEX.md#plugin-douyin-parser)。入口、配置、网络请求和处理函数的职责分别列在索引中；功能与配置仍以本页说明为准。

## 2026-10-08 插件边界检查

网页数据中的 undefined、NaN、Infinity 仅在字符串外转换，正文原文保留。异形分享卡片会安全跳过；下载取消时清理本次半截视频，完整成功的临时文件仍交给发送方。
