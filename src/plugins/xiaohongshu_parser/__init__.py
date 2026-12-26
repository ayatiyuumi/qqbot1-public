"""小红书笔记解析插件

功能
----
群里/私聊里只要出现小红书笔记相关的内容，机器人就自动解析并回复笔记详情，
**不需要 @ 机器人**。支持识别：完整链接、发现页链接、短链接（xhslink.com）、
QQ 分享的小红书小程序卡片。

原理
----
走「抓网页」路线：短链跟随重定向拿 xsec_token → 请求笔记网页 →
从 window.__INITIAL_STATE__ 抠出详情 → 兜底用 og 元标签 / JSON-LD。图文只发聊天记录，视频只发带封面的简介。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   链接/短链正则、请求头、图片上限、正文截断等常量
- parser.py   链接收集、短链还原、网页解析、兜底解析、格式化与下载/合并转发
- handlers.py 规则函数 + on_message 响应器 + 主处理函数
"""

# handlers 在被导入时就会注册 on_message 响应器。
from . import config  # noqa: F401
from . import parser  # noqa: F401
from . import handlers  # noqa: F401
