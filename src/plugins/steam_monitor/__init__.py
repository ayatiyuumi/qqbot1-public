"""Steam 账号绑定 + 游戏进出监控插件

功能
----
1. /steambind <SteamID>   把某个 Steam 账号绑定到你（发命令的这个 QQ 号）身上。
   绑定之后，机器人会定时（每隔几十秒）去 Steam 查这个账号「现在在玩什么」，
   一旦发现它「开始玩游戏」或「退出游戏」，就发到绑定所在群或私聊，退出时还会算好这次已观测的时长。
2. /steaminfo [SteamID]   查账号信息（昵称、主页、头像、当前游戏、游戏总数/总时长等）。
   - 不写 SteamID：查你自己绑定的那个账号。
   - 写了 SteamID：查任意一个公开账号。
3. /steamunbind          解绑你绑定的 Steam 账号（不再监控）。
4. /steamtest [SteamID]   在当前会话预览「进入游戏」通知卡，不改变监控状态或群推送。
   - 不写 SteamID：用你自己绑定账号的头像和当前游戏生成预览。
   - 写了 SteamID：临时预览任意公开账号；不在游戏时会显示固定示例游戏名。

准备工作（重要）
----------------
本插件用的是 Steam 官方的 Web API，需要一个免费的 API Key：

1. 打开 https://steamcommunity.com/dev/apikey 登录后申请一个 Key。
2. 把 Key 填到项目根目录 .env.prod 里：STEAM_API_KEY=你的Key
3. 重启机器人。

> 另外，想监控「某人进入/退出游戏」，那个人的 Steam 资料里「游戏详情」隐私设置
> 必须是「公开」；否则机器人只能看到基础资料，看不到当前游戏（也就监控不到进出）。

代码结构（按功能拆分到本目录的子模块）
---------------------------------------
- config.py   文件路径、可调常量、配置读取、httpx 客户端、绑定/状态/缓存读写
- api.py      Steam Web API 调用（玩家摘要、游戏库、成就、背景图、下载图片）
- steamid.py  SteamID 的识别与转换（统一解析成 steamid64）
- card.py     账号信息卡片 / 进出游戏通知卡片的绘制（Pillow）
- handlers.py 命令注册 + 后台「游戏进出」轮询循环
- transitions.py 退出二次确认、状态转换、目标去重与绑定复核
- monitor.py 原子状态/通知队列、失败重试、按群的低频入库播报
- image_cache.py 按 URL 的有限内存缓存与并发下载合并

群内绑定的通知发回绑定群，私聊绑定才发私聊。补充模块：
- group_status.py 聚合本群绑定并显示当前游戏和已观测时长
- animation.py 将装备的动态头像合成 GIF 通知，失败回退静态卡
新手可沿 handlers → monitor/transitions → api/config 的顺序理解监控，
查看卡片则沿 handlers.handle_info → card._build_card → card._render_card。
"""

# handlers 在被导入时就会注册命令响应器，并挂上启动/停机钩子启动后台轮询。
from . import config  # noqa: F401
from . import api  # noqa: F401
from . import steamid  # noqa: F401
from . import card  # noqa: F401
from . import handlers  # noqa: F401
