"""推特（X）博主更新监控插件

功能
----
定时去 RSSHub 拉取「指定推特博主」的最新推文（**仅带图片的推文**），
一旦有更新，就自动转发到「指定的群聊」里，不用任何人 @ 机器人。

纯文字推文会被自动跳过，以节省 token 和避免刷屏。

数据来源
--------
监控通过 RSSHub 获取时间线；登录凭证和上游访问条件由独立 RSSHub 服务维护。
昵称订阅另通过 user_search 查询公开用户资料，复用服务的登录凭证。
订阅地址长这样：

    https://你的RSSHub地址/twitter/user/博主名

配置方式（两种，可混用）
----------------------
1. 直接编辑本目录的 config.json（改完不用重启，机器人下一轮轮询会重新读）。
2. 在群里用命令管理（命令会实时读写 config.json）：
      /twitter sub @账号名   订阅并推送更新到当前群；不带 @ 时搜索昵称候选
      /twitter unsub 博主名   取消当前群的推送
      /推特列表         查看所有订阅
      /twitter test 博主名   手动抓最新一条发到当前群测试

依赖
----
只用项目已装好的 httpx；XML 解析用 Python 标准库 xml.etree，无需额外安装。
图片下载优先使用统一出站代理，config.json 的历史 proxy 值作后备。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   config.json / state.json 的读写，以及配置小工具
- feed.py     RSS / Atom / JSON 的解析与拉取
- names.py    账号名与显示昵称的对应、重名检查
- user_search.py  全站昵称搜索与公开资料（粉丝数等）
- forward.py  拿机器人实例、下载图片、合并转发发送
- handlers.py 管理命令注册 + 后台轮询循环

后台抓取和投递分开运行：handlers 生成待发事件，共享 SubscriptionQueue
维护确认和重试，forward._deliver_one 负责实际合并转发。delivery.json
保存新版游标与队列，state.json 仅是旧数据迁移来源。
"""

# handlers 在被导入时就会注册管理命令，并挂上启动钩子启动后台轮询。
from . import config  # noqa: F401
from . import feed  # noqa: F401
from . import forward  # noqa: F401
from . import handlers  # noqa: F401
