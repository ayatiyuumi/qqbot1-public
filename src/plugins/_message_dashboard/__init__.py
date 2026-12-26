"""群消息监控台：查看消息与附件、向群发送文字、管理全局及本群插件。详见 README.md。

这是插件加载入口：声明插件信息，并导入 recorder 安装消息记录与启动/停止回调。
想看收到消息后如何入库，请读 recorder.py；想看浏览器接口，请读 web.py。
"""

from nonebot import get_plugin_config
from nonebot.plugin import PluginMetadata

from src.command_catalog import plugin_title

from .config import Config

__plugin_meta__ = PluginMetadata(
    name=plugin_title("message_dashboard"),
    description="浏览器按群查消息、展开图片/转发、发送文字及管理全局和本群插件",
    usage="打开 http://127.0.0.1:端口/message-dashboard/",
    type="application",
    config=Config,
    supported_adapters={"~onebot.v11"},
)

if get_plugin_config(Config).message_dashboard_enabled:
    from . import recorder  # noqa: F401
