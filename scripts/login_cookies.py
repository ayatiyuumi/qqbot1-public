"""在独立 Edge 浏览器里登录网站，并把 Cookie 保存在本机供机器人使用。

运行：.venv\\Scripts\\python.exe scripts\\login_cookies.py
首次使用先安装可选依赖：.venv\\Scripts\\python.exe -m pip install -e .[cookies]

交互式浏览器登录工具：用户完成登录后，按平台域名筛选Cookie并原子保存。main 管理浏览器，_allowed 决定允许的域名，_save 保存凭据；不能把输出文件当源码公开。
"""

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from src.bot_core.browser_cookies import COOKIE_FILE  # noqa: E402


SITES = {
    "1": ("BYR_COOKIE", "北邮人论坛", "https://bbs.byr.cn/", ("bbs.byr.cn",)),
    "2": ("BILIBILI_COOKIE", "B站", "https://www.bilibili.com/", ("bilibili.com",)),
    "3": ("WEIBO_COOKIE", "微博", "https://m.weibo.cn/", ("weibo.com", "weibo.cn")),
    "4": ("ZHIHU_COOKIE", "知乎", "https://www.zhihu.com/", ("zhihu.com",)),
    "5": ("TWITTER_AUTH_TOKEN", "X", "https://x.com/", ("x.com", "twitter.com")),
}


def _allowed(cookie: dict, domains: tuple[str, ...]) -> bool:
    domain = str(cookie.get("domain", "")).lower().lstrip(".")
    return any(domain == allowed or domain.endswith("." + allowed) for allowed in domains)


# 只保存指定站点允许域名的 Cookie，并合并其它站点已有记录；不把凭证打印到终端。
def _save(site: str, cookies: list[dict]) -> None:
    try:
        data = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[site] = cookies
    temporary = COOKIE_FILE.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, separators=(",", ":"))
    os.replace(temporary, COOKIE_FILE)
    if os.name == "posix":
        COOKIE_FILE.chmod(0o600)


# 明确运行后打开独立 Edge 登录上下文，等待用户完成登录并确认，再按站点保存 Cookie。
# 不是导入即登录；保存值只供本机插件请求使用，Cookie 属于敏感运行配置。
def main() -> None:
    print("选择需要登录的网站：")
    for number, (_, title, _, _) in SITES.items():
        print(f"  {number}. {title}")
    choice = input("序号：").strip()
    if choice not in SITES:
        print("无效序号。")
        return

    site, title, url, domains = SITES[choice]
    profile = PROJECT / ".cookie_browser_profile"
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile), channel="msedge", headless=False,
        )
        try:
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded")
            print(f"请在弹出的浏览器中登录 {title}。完成后回到此窗口按回车。")
            input()
            cookies = [cookie for cookie in context.cookies() if _allowed(cookie, domains)]
            if site == "TWITTER_AUTH_TOKEN" and not any(
                c["name"] == "auth_token" for c in context.cookies("https://x.com/")
            ):
                print("未发现 X 的 auth_token；请确认登录成功。")
                return
            if site == "BILIBILI_COOKIE" and not any(
                c["name"] == "SESSDATA" for c in context.cookies("https://api.bilibili.com/")
            ):
                print("未发现 B站 的 SESSDATA；请确认登录成功。")
                return
            if not cookies:
                print("未发现该网站的 Cookie；请确认登录成功。")
                return
            _save(site, cookies)
            print(f"已保存 {title} 的登录态。Cookie 内容不会显示。")
            if site == "TWITTER_AUTH_TOKEN":
                print("X 的 RSSHub 时间线需要重启 RSSHub 服务以读取新登录态。")
        finally:
            context.close()


if __name__ == "__main__":
    main()
