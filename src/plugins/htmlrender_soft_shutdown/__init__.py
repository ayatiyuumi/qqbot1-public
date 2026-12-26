"""Soft-fail nonebot_plugin_htmlrender browser shutdown.

Playwright often raises ``Connection closed while reading from the driver``
when the process is already tearing down; that used to make uvicorn report
``Application shutdown failed``. Catch and log as warning instead.

IMPORTANT: must require() htmlrender as a NoneBot plugin before importing
it. A bare import of nonebot_plugin_htmlrender poisons sys.modules and makes
later require("nonebot_plugin_htmlrender") fail with
"Module ... is not loaded as a plugin" — which then breaks boardgame/multincm.
"""

from nonebot import get_driver, require
from nonebot.log import logger
from nonebot.plugin import PluginMetadata

from src.command_catalog import plugin_title

__plugin_meta__ = PluginMetadata(
    name=plugin_title("htmlrender_soft_shutdown"),
    description="htmlrender 关闭浏览器失败时只警告，避免 Application shutdown failed",
    usage="自动生效，无需命令",
    type="application",
)

_patched = False


def _apply_patch() -> None:
    global _patched
    if _patched:
        return
    try:
        # Load as plugin first — never bare-import before require.
        require("nonebot_plugin_htmlrender")
        import nonebot_plugin_htmlrender as hr
        import nonebot_plugin_htmlrender.browser as br
    except Exception as e:
        logger.warning(f"htmlrender 软关闭补丁跳过（htmlrender 未就绪）: {e}")
        return

    if getattr(hr.shutdown_browser, "_qqbot1_soft", False):
        _patched = True
        return

    original = br.shutdown_browser

    async def soft_shutdown_browser():
        try:
            await original()
        except Exception as e:
            logger.warning(f"htmlrender 关闭浏览器时出错（已忽略）: {e}")
        finally:
            # Ensure globals are cleared even if close() blew up mid-way.
            try:
                br._browser = None
                br._playwright = None
            except Exception:
                pass

    soft_shutdown_browser._qqbot1_soft = True  # type: ignore[attr-defined]
    br.shutdown_browser = soft_shutdown_browser
    hr.shutdown_browser = soft_shutdown_browser
    _patched = True
    logger.info("htmlrender 关闭已软化（连接失败仅警告）")


# require() registers htmlrender as a plugin before dependents (boardgame/multincm).
_apply_patch()
get_driver().on_startup(_apply_patch)
