# 浏览器登录态管理

适用于北邮人、B站订阅、微博、知乎和 X。无需在浏览器开发者工具里复制 Cookie。

## 首次使用

在 `qqbot1/` 目录执行：

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[cookies]'
.\.venv\Scripts\python.exe scripts\login_cookies.py
```

选择网站后，脚本会打开**独立的 Edge 浏览器窗口**。在窗口中登录，完成后回到终端按回车。每个需要的网站各操作一次。Edge 已安装在本机，Playwright 使用系统 Edge，不需要下载另一个浏览器。

脚本只收集所选网站的 Cookie，保存到被 `.gitignore` 排除的 `qqbot1/.browser_cookies.json`。独立浏览器的资料保存在 `qqbot1/.cookie_browser_profile/`，也已排除。两个路径都包含登录凭证，不能分享或提交。

机器人读取保存的 Cookie；原有 `.env.prod` 配置仍可作为后备。Cookie 过期时重新运行脚本并登录对应网站。一般插件下一次请求就会读取更新结果，不需要重启机器人。X 用户搜索和单帖解析都会立即读取新登录态；**X 时间线的本地 RSSHub 是独立进程，更新 X 登录态后要重启 RSSHub**，再启动机器人时 launcher 才会把新凭证传给它。若 RSSHub 是手动启动的，也可以在其启动环境中继续使用原有 `TWITTER_AUTH_TOKEN`。

登录只提供账号本来能访问的内容，不能绕过网站的权限、风控或限流。网站改变登录流程或主动吊销会话后，需要再次登录。抖音的匿名 `ttwid` 由插件自动申请，无需使用此脚本。
