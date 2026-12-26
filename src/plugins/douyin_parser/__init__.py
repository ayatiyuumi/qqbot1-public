"""抖音分享解析插件

功能
----
群里/私聊里只要出现抖音分享相关的内容，机器人就自动解析平台返回的视频/图文/文章详情，
**不需要 @ 机器人**。支持识别以下几种形式：

1. App 复制分享文本里最常见的形式：https://v.douyin.com/xxxxxxx/（短链接）
   例如：``3.82 春游风景 # 示例 ...  https://v.douyin.com/DemoVideo02/ 复制此链接...``
2. 网页版完整链接：https://www.douyin.com/video/{aweme_id}、https://www.douyin.com/note/{aweme_id}
3. 分享落地页：https://www.iesdouyin.com/share/video/{aweme_id}/、.../share/note/{aweme_id}/
4. QQ 里分享的抖音「小程序卡片」（json 消息片段，从 meta.detail_1.qqdocurl 里取链接）
5. 文章网页链接：https://www.douyin.com/article/{aweme_id}
6. 「【标题】长按复制打开抖音，即可阅读文章 ➝➝口令ˇˇ」：识别标题与口令，
   当前无法免费还原纯口令时明确提示，不能把标题冒充正文。

解析成功后按作品类型只发一种回复：

- 图文作品、文章：只发一条**合并转发（聊天记录）**。图文按「文字 / 图片 / 图片 …」拆开（图片最多 9 张，可调）。文章在平台返回正文时拆成多个文字气泡，并附文章图片。
- 视频作品：只发一条带封面的文字简介，不另发聊天记录，也不下载视频文件。
- 聊天记录发不出去时，改发带封面的简介。

原理
----
1. 遍历消息里所有文本/json 片段，用正则找出抖音链接
2. 短链接（v.douyin.com）先跟随重定向，拿到带 aweme_id 的真实链接
3. 请求 iesdouyin 分享落地页，从页面里的 `window._ROUTER_DATA`（服务端直出的
   JSON）里抠出作品详情（标题、作者、点赞/评论/分享/收藏/播放、封面等）
4. 兜底 1：页面里若是老式的 `RENDER_DATA`（URL 编码 JSON），解码后同样递归找作品
5. 兜底 2：iesdouyin 页面被 WAF 限速 / 结构变化时，降级到抖音详情 JSON 接口
   （aweme/v1/web/aweme/detail，必要时自动注册匿名 ttwid cookie）
6. 图文和文章打成合并转发；视频只回带封面的简介
7. 合并转发里的图片下载成内存字节

依赖
----
仅用到项目已安装的 httpx，无需额外安装。

说明
----
- 抖音接口/页面结构会不定期变化，个别作品（已删除、仅自己可见、触发风控）可能解析失败，
  此时会给出友好提示。

代码结构（按功能拆分到本目录的子模块）
----------------------------------------
- config.py   常量（正则、请求头、超时、图片数量上限等调参开关）
- parser.py   链接提取、作品 ID / 类型识别、页面内嵌 JSON 解析、抓取作品
- handlers.py 格式化输出、下载封面 / 视频临时文件、合并转发、注册响应器
"""

# handlers 在被导入时就会注册响应器（on_message）。
from . import config  # noqa: F401
from . import parser  # noqa: F401
from . import handlers  # noqa: F401
