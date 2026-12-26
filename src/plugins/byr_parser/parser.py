"""识别北邮人帖子链接、读取论坛网页和整理首篇正文。

论坛网页使用 AJAX 和 GBK，不能直接把整个页面当 UTF-8 的文章正文。
这里只读取一页里的第一篇文章，不递归抓取回复，也不执行网页脚本。

主线：classify 核对论坛地址 → fetch_article 请求并解码 → parse_page 提取首篇正文 → format_article。
_Node / _Page 是 HTML 解析的小结构，帮助按帖子区域读取文字和附件，而不是整页菜单。
登录态由共享配置入口按请求地址读取；源码说明不包含真实 Cookie。
"""

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from src.bot_core.share_preview import Share, setting


_ARTICLE_RE = re.compile(r"^/article/([A-Za-z0-9_]+)/([1-9]\d*)/?$")
_HOST = "bbs.byr.cn"
_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Referer": "https://bbs.byr.cn/",
    "X-Requested-With": "XMLHttpRequest",
}
_LOGIN_HINT = "论坛需要登录，或登录已失效；请运行 scripts/login_cookies.py 重新登录北邮人论坛。"
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def classify(url: str):
    """只接受官方论坛文章地址；查询参数和页码不影响帖子身份。"""
    try:
        parsed = urlparse(url)
        if (parsed.scheme not in {"http", "https"} or parsed.hostname != _HOST
                or parsed.username or parsed.password or parsed.port not in {None, 80, 443}):
            return None
        # 旧网页版用 #!article/... 路由，也兼容 #!/article/...。
        path = parsed.path
        if parsed.fragment.startswith(("!article/", "!/article/", "/article/")):
            path = "/" + parsed.fragment.lstrip("!/").split("?", 1)[0]
        match = _ARTICLE_RE.fullmatch(path)
        return ("article", f"{match[1]}/{match[2]}") if match else None
    except ValueError:
        return None


def article_url(share: Share) -> str:
    """从核实过的板块和编号构造地址，不携带消息中的任意查询参数。"""
    identity = classify(share.url)
    if identity is None:
        raise ValueError("不是支持的北邮人论坛文章链接")
    return f"https://{_HOST}/article/{identity[1]}"


class _Node:
    """保存标签、属性和子内容，方便只提取文章区域。"""

    def __init__(self, tag="", attrs=()):
        self.tag = tag
        self.attrs = dict(attrs)
        self.children = []

    def has_class(self, name):
        return name in (self.attrs.get("class") or "").split()

    # 使用显式栈遍历子节点；按逆序压栈使弹出后的文字/节点顺序仍与文档一致。
    def walk(self):
        stack = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, _Node):
                yield item
                stack.extend(reversed(item.children))

    def text(self):
        parts = []
        stack = [self]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                parts.append(item)
            elif item.tag not in {"script", "style"}:
                if item.tag in {"br", "p", "div", "li", "tr"}:
                    parts.append("\n")
                stack.extend(reversed(item.children))
        return "\n".join(line for raw in "".join(parts).splitlines() if (line := " ".join(raw.split())))


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node()
        self.stack = [self.root]

    # 为受限 HTML 树建立节点并压入栈；限制节点数量，避免异常网页结构无限占用内存。
    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            if len(self.stack) >= 128:
                raise ValueError("论坛页面标签嵌套过深")
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _image_url(url: str, base: str) -> str:
    """只下载论坛自己的附件，Cookie 不发给外部图片站点。"""
    url = urljoin(base, url)
    if url.startswith("http://bbs.byr.cn/"):
        url = url.replace("http://", "https://", 1)
    try:
        parsed = urlparse(url)
        if (parsed.scheme == "https" and parsed.hostname == _HOST
                and parsed.port in {None, 443} and not parsed.username and not parsed.password
                and parsed.path.startswith("/att/")):
            return url
    except ValueError:
        pass
    return ""


def _article_nodes(root: _Node) -> tuple[_Node, _Node]:
    """只取第一张 article 表格。没有正文时分辨登录页、权限错误和页面结构变化。"""
    article = next((node for node in root.walk() if node.tag == "table" and node.has_class("article")), None)
    if article:
        content = next((node for node in article.walk() if node.has_class("a-content-wrap")), None)
        if content is not None:
            return article, content
    errors = "\n".join(node.text() for node in root.walk() if node.has_class("error"))
    if re.search(r"未登录|请.*登录|登录.*失效", errors) or any(
        node.tag == "input" and node.attrs.get("type") == "password" for node in root.walk()
    ):
        raise ValueError(_LOGIN_HINT)
    if errors:
        raise ValueError("论坛未提供帖子内容；帖子可能已删除，或当前账号没有该版块的访问权限。")
    raise ValueError("论坛没有返回可识别的帖子正文；请打开原链接确认帖子是否可访问。")


def _article_text(body: str, time_match) -> str:
    # 论坛把发信人、标题、发信站也放在正文里；这些已单独展示。
    if time_match:
        body = body[time_match.start():].partition("\n")[2]
    else:
        body = re.sub(r"(?m)^(?:发信人|标\s*题|发信站)\s*[:：].*(?:\n|$)", "", body)
    # 签名和“来源/修改”尾注不属于文章内容；保留正文中的正常引用。
    body = re.split(r"(?m)^(?:--\s*$|※\s*(?:来源|修改))", body, maxsplit=1)[0].strip()
    return body


def _article_images(content: _Node, url: str) -> list[str]:
    images = []
    for node in content.walk():
        if node.tag == "img":
            image = _image_url(node.attrs.get("data-original") or node.attrs.get("src") or "", url)
            if image and image not in images:
                images.append(image)
    return images


# url 是帖子原地址，用来把正文中的相对图片链接补成完整网址。
def parse_page(document: str, url: str) -> dict:
    """作者、标题和时间单独展示，图片只取正文内的附件。"""
    page = _Page()
    page.feed(document)
    article, content = _article_nodes(page.root)
    body = content.text()
    title_match = re.search(r"(?m)^标\s*题\s*[:：]\s*(.+)$", body)
    author_match = re.search(r"(?m)^发信人\s*[:：]\s*(.+?)(?:[,，]\s*信区\s*[:：].*)?$", body)
    time_match = re.search(r"(?m)^发信站\s*[:：].*?[（(](.+?)[)）]", body)
    author_node = next((node for node in article.walk() if node.has_class("a-u-name")), None)
    heading = next((node for node in page.root.walk() if node.has_class("b-head")), None)
    title = title_match[1].strip() if title_match else ""
    if not title and heading:
        title = re.sub(r"^文章主题\s*[:：]\s*", "", heading.text()).strip()
    body = _article_text(body, time_match)
    images = _article_images(content, url)
    if not title and not body and not images:
        raise ValueError("论坛返回了空帖子")
    return {
        "title": title, "author": author_node.text() if author_node else (author_match[1] if author_match else ""),
        "time": time_match[1] if time_match else "", "body": body, "images": images,
        "source": "page",
    }


def _decode_page(content: bytes, encoding: str | None) -> str:
    """旧论坛是 GBK；也接受新版或测试服务器返回的 UTF-8。"""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode(encoding if encoding and encoding.lower() != "utf-8" else "gb18030", errors="replace")


# 以流式方式积累响应，超过页面字节上限立即拒绝；下载成功后才交编码/HTML 解析。
async def _read_response(response: httpx.Response, limit: int) -> bytes:
    content = bytearray()
    async for chunk in response.aiter_bytes():
        content.extend(chunk)
        if len(content) > limit:
            raise ValueError("论坛返回内容过大")
    return bytes(content)


def _headers() -> dict:
    headers = dict(_HEADERS)
    cookie = setting("BYR_COOKIE")
    if cookie:
        headers["Cookie"] = cookie
    return headers


async def fetch_article(share: Share) -> dict:
    """用登录 Cookie 请求文章片段；不跟随跳转，避免把凭证传给其他站点。"""
    url = article_url(share)
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers=_headers()) as response:
                if response.status_code in {301, 302, 303, 307, 308, 401}:
                    raise ValueError(_LOGIN_HINT)
                if response.status_code != 200:
                    raise ValueError(f"论坛帖子暂时无法访问（HTTP {response.status_code}）")
                document = _decode_page(await _read_response(response, 2_000_000), response.encoding)
        return parse_page(document, url)
    except (httpx.HTTPError, ValueError):
        # 页面受限时，可以展示分享卡片自带的简介，但明确标注其来源。
        if share.card_description.strip():
            return {"title": share.card_title.strip(), "body": share.card_description.strip(), "source": "card", "images": []}
        raise


async def download_images(urls: list[str], url: str) -> list[bytes]:
    """最多下载四张附件，每张最多 4 MB；图片失败仍可发送文字。"""
    images = []
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
        for candidate in urls[:4]:
            image = _image_url(candidate, url)
            if not image:
                continue
            try:
                async with client.stream("GET", image, headers=_headers()) as response:
                    if response.status_code != 200 or not response.headers.get("content-type", "").lower().startswith("image/"):
                        continue
                    content = await _read_response(response, 4_000_000)
                    if content:
                        images.append(content)
            except (httpx.HTTPError, ValueError):
                continue
    return images


def format_article(share: Share, data: dict) -> str:
    """只整理已取得的首篇标题、作者、正文与来源链接，不在格式化时发网络请求。"""
    url = article_url(share)
    board = classify(url)[1].split("/", 1)[0]
    lines = ["【北邮人论坛】", data.get("title") or "帖子预览", f"版块：{board}"]
    if data.get("author"):
        lines.append(f"作者：{data['author']}")
    if data.get("time"):
        lines.append(f"发布：{data['time']}")
    if data.get("source") == "card":
        lines.append("分享卡片提供的简介（未读取到论坛正文）：")
    body = (data.get("body") or "").strip()
    if len(body) > 500:
        body = body[:500] + "…（更多内容请打开原链接）"
    if body:
        lines.append(body)
    lines.append(url)
    return "\n".join(lines)
