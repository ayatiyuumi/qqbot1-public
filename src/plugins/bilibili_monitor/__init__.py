"""B站 UP主动态监控插件入口。

导入 handlers 会注册管理命令和后台轮询钩子；具体职责分别位于 config、api、
forward、handlers，入口本身不再承载业务实现。

理解主流程可依次看 handlers._fetch_once、api._fetch_dynamics 和
forward._deliver_one。新动态与游标一起保存，真正投递交给共享订阅队列。
"""

from . import handlers as handlers
