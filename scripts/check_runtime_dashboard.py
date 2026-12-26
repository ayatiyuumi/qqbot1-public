"""离线浏览器检查健康面板。ASGI 请求在内存中处理，不监听端口、不连接 Bot。

main 用内存ASGI服务与模拟健康数据驱动浏览器，核对成功、失败、服务状态和脱敏显示。
它不检查真实平台是否连通，也不修改群设置或生产配置。
"""
import asyncio
import importlib
import sys
import tempfile
import types
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
package = types.ModuleType("_dashboard_runtime_check")
package.__path__ = [str(PROJECT / "src/plugins/_message_dashboard")]
sys.modules[package.__name__] = package
web = importlib.import_module(package.__name__ + ".web")
store_module = importlib.import_module(package.__name__ + ".store")


# 使用隔离 ASGI 应用和测试浏览器，检查页面加载及健康面板，不监听正式机器人端口。
# 浏览器资源/临时目录退出时清理；这是页面验证，不是启动生产 Bot。
async def main():
    import httpx
    from fastapi import FastAPI
    from playwright.async_api import async_playwright
    root = PROJECT / ".community-check"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        store = store_module.MessageStore(Path(tmp) / "check.sqlite3")
        store.initialize()
        health = {"started_at": 1780000000, "items": [
            {"name": "steam_monitor", "loaded": True, "enabled": True,
             "stages": {"fetch": {"last_success": 1780000200, "consecutive_failures": 0, "elapsed_ms": 245}}, "gauges": {"pending": 0}},
            {"name": "bilibili_monitor", "loaded": True, "enabled": True,
             "stages": {"delivery": {"last_success": 1780000150, "consecutive_failures": 2, "error_type": "TimeoutError"}}, "gauges": {"pending": 3}},
            {"name": "anime_trace", "loaded": True, "enabled": True, "stages": {}, "gauges": {}},
            {"name": "napcat_launcher", "loaded": True, "enabled": True, "stages": {}, "gauges": {"service_state": "waiting_login", "observed_at": 1780000210}},
            {"name": "gptsovits_launcher", "loaded": True, "enabled": True, "stages": {}, "gauges": {"service_state": "loading", "observed_at": 1780000210}},
            {"name": "rsshub_launcher", "loaded": True, "enabled": True, "stages": {}, "gauges": {"service_state": "conflict", "error_type": "ServiceIdentityMismatch", "observed_at": 1780000210}},
            {"name": '<img src=x onerror="window.__injected=1">', "loaded": False, "enabled": True, "stages": {}, "gauges": {}},
        ], "workload": {"active": {"ai": 1, "search": 0, "memes": 0, "video": 0}, "limits_enabled": False, "queries": 1}}
        subapp = web.create_dashboard_app(store, health_provider=lambda: health)
        app = FastAPI()
        app.mount("/message-dashboard", subapp)
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 10000))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client, async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(headless=True)
            except Exception as exc:
                if "Executable doesn't exist" not in str(exc):
                    raise
                # 可用系统 Edge 做同样的离线检查，不为预览另外下载浏览器。
                browser = await playwright.chromium.launch(channel="msedge", headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1380, "height": 1000})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                async def route(request_route):
                    request = request_route.request
                    response = await client.request(request.method, request.url, headers=request.headers)
                    await request_route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
                await page.route("**/*", lambda request: request.abort())
                await page.route("http://localhost/**", route)
                await page.goto("http://localhost/message-dashboard/")
                await page.locator("#health-panel summary").click()
                await page.locator("#health-rows tr").nth(6).wait_for()
                assert await page.locator("#health-rows tr").count() == 7
                assert "投递失败 2 次" in await page.locator("#health-rows").inner_text()
                assert "尚无操作观测" in await page.locator("#health-rows").inner_text()
                assert "等待扫码登录" in await page.locator("#health-rows").inner_text()
                assert "模型或服务加载中" in await page.locator("#health-rows").inner_text()
                assert "端口被其他服务占用" in await page.locator("#health-rows").inner_text()
                assert await page.evaluate("window.__injected === undefined")
                assert not errors, errors
                # 安全用例验证后，预览仅保留正常插件名称。
                health["items"].pop()
                await page.locator("#health-refresh").click()
                await page.wait_for_function("() => document.querySelectorAll('#health-rows tr').length === 6")
                await page.locator("#health-panel").screenshot(path=str(root / "health-desktop.png"))
                await page.set_viewport_size({"width": 390, "height": 844})
                await page.wait_for_function("() => document.getElementById('sidebar').getBoundingClientRect().right <= 1")
                assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile overflow"
                scroller = page.locator(".health-table-scroll")
                assert await scroller.evaluate("node => node.scrollWidth <= node.clientWidth"), "table overflow"
                assert await page.locator("#health-rows td").evaluate_all(
                    "cells => cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1)"
                ), "mobile cell overflow"
                assert await page.locator("#health-rows tr").first.locator("td").nth(2).get_attribute("data-label") == "状态"
                await page.locator("#health-panel").screenshot(path=str(root / "health-mobile.png"))
                # 切换到未授权状态后，不能继续留着旧健康信息。
                await page.evaluate("window.dashboard.context = () => ({unauthorized: true})")
                await page.locator("#health-refresh").click()
                assert await page.locator("#health-rows tr").count() == 0
                print("HEALTH_UI_OK: desktop; mobile; service states; failure; unknown; escaping; authorization cleanup")
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
