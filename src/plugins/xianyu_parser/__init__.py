"""闲鱼商品解析插件

功能
----
群里/私聊里只要出现闲鱼商品相关的内容，机器人就自动解析并回复商品详情，
**不需要 @ 机器人**。支持识别：App 分享短链（m.tb.cn / e.tb.cn，需带「闲鱼」字样）、
闲鱼网页链接（goofish.com / 2.taobao.com）、QQ 分享卡片。

原理
----
走「短链还原 + 闲鱼 H5 接口」路线：请求淘宝短链页拿到 itemId →
调用 mtop.taobao.idle.item.info 取标题/价格/图集 → 可选补充卖家与想要数 →
商品图文打成一条合并转发；发不出去时再回带商品图的简介。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   链接/短链正则、请求头、图片上限、正文截断等常量
- parser.py   链接收集、短链还原、接口解析、格式化与下载/合并转发
- handlers.py 规则函数 + on_message 响应器 + 主处理函数
"""

# handlers 在被导入时就会注册 on_message 响应器。
from . import config  # noqa: F401
from . import parser  # noqa: F401
from . import handlers  # noqa: F401
