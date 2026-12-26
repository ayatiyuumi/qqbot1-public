"""知乎公开内容：接口、网页元数据与 QQ 分享卡片逐级读取。

主线：classify 区分问题/回答/文章 → fetch_content 逐级取内容 → format_content 输出。
接口、公开页面元信息和 QQ 分享卡片各有不同可靠性，回复会说明卡片来源。
问题本身与某一条回答是不同对象；要查看回答，链接必须带对应回答编号。
"""

import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx

from src.bot_core.share_preview import Share, fetch_html, page_metadata, plain_text, setting

from src.bot_core import content_summary

from src.bot_core.search_model import DEFAULT_MODEL_COMMAND

# AI 总结开关（无独立 config.py，常量放这里）
ENABLE_AI_SUMMARY = True
SUMMARY_MODEL_COMMAND = DEFAULT_MODEL_COMMAND


_QUESTION_RE = re.compile(r"^/question/(\d+)(?:/answer/(\d+))?(?:/|$)")
_ANSWER_RE = re.compile(r"^/answer/(\d+)(?:/|$)")
_ARTICLE_RE = re.compile(r"^/p/(\d+)(?:/|$)")
_IMAGE_HOSTS = {"picx.zhimg.com", "pica.zhimg.com"} | {f"pic{i}.zhimg.com" for i in range(1, 5)}


def classify(url: str):
    """把知乎链接分为问题、回答、文章；其他知乎页面不触发。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in {
        "www.zhihu.com", "zhihu.com", "zhuanlan.zhihu.com"
    }:
        return None
    match = _QUESTION_RE.match(parsed.path)
    if match:
        return ("answer", match.group(2)) if match.group(2) else ("question", match.group(1))
    match = _ANSWER_RE.match(parsed.path)
    if match:
        return ("answer", match.group(1))
    match = _ARTICLE_RE.match(parsed.path)
    if match:
        return ("article", match.group(1))
    return None


class _Images(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
        self.has_video = False

    # 记录图片地址和视频标志，后续分别决定下载与摘要；解析阶段不下载媒体。
    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "video" or data.get("data-video-id") or "video-box" in (data.get("class") or "").split():
            self.has_video = True
        if tag != "img":
            return
        # 正文常把高清地址放在懒加载属性里，src 可能只是占位缩略图。
        url = data.get("data-original") or data.get("data-actualsrc") or data.get("src")
        if isinstance(url, str) and url.startswith("https://") and url not in self.urls:
            self.urls.append(url)


def _time(value) -> str:
    try:
        return datetime.fromtimestamp(int(value)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _from_json(kind: str, data: dict) -> dict:
    """知乎三个详情接口的 JSON 字段整理成统一信息。"""
    author = data.get("author") or {}
    if not isinstance(author, dict):
        author = {}
    content = data.get("content") or data.get("detail") or ""
    images_parser = _Images()
    images_parser.feed(content if isinstance(content, str) else "")
    title = data.get("title") or ""
    if kind == "answer":
        title = (data.get("question") or {}).get("title") or title
    body = plain_text(content) if content else plain_text(data.get("excerpt") or "")
    attachment = data.get("attachment") or {}
    if not isinstance(attachment, dict):
        attachment = {}
    is_video = bool(images_parser.has_video or data.get("type") in ("video", "zvideo")
                    or data.get("zvideo") or data.get("video") or attachment.get("type") in ("video", "zvideo"))
    return {
        "title": title, "author": author.get("name") or "", "body": body,
        "article_body": body if content and kind in {"answer", "article"} and not is_video else "",
        "is_video": is_video,
        "time": _time(data.get("created_time") or data.get("created") or data.get("created_at")),
        "images": images_parser.urls, "source": "api",
    }


async def _from_api(share: Share) -> dict:
    """请求知乎网页使用的详情接口；部分内容需有效登录 Cookie。"""
    urls = {
        "question": f"https://www.zhihu.com/api/v4/questions/{share.value}",
        "answer": f"https://www.zhihu.com/api/v4/answers/{share.value}",
        "article": f"https://www.zhihu.com/api/v4/articles/{share.value}",
    }
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.zhihu.com/", "Accept": "application/json"}
    cookie = setting("ZHIHU_COOKIE", urls[share.kind])
    if cookie:
        headers["Cookie"] = cookie
    async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False) as client:
        resp = await client.get(urls[share.kind], headers=headers)
    if resp.status_code != 200 or "json" not in resp.headers.get("content-type", "").lower():
        raise ValueError(f"知乎详情接口返回 HTTP {resp.status_code}")
    data = resp.json()
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError("知乎详情接口未返回内容")
    result = _from_json(share.kind, data)
    if not result["title"] and not result["body"]:
        raise ValueError("知乎详情为空")
    return result


async def fetch_content(share: Share) -> dict:
    """按可用数据逐级降级；登录/风控页绝不当文章摘要。"""
    # 详情 API 的结构最可靠；失败再读公开网页，最后才信任分享卡片的摘要。
    try:
        return await _from_api(share)
    except (httpx.HTTPError, ValueError):
        pass
    try:
        document, _ = await fetch_html(
            share.url.replace("http://", "https://", 1),
            {"www.zhihu.com", "zhihu.com", "zhuanlan.zhihu.com"},
            cookie=lambda url: setting("ZHIHU_COOKIE", url),
        )
        meta = page_metadata(document)
        if meta["title"] and not re.search(r"登录|注册|安全验证", meta["title"]):
            return {
                "title": meta["title"], "author": meta["author"],
                "body": plain_text(meta["body"] or meta["description"]),
                "article_body": plain_text(meta["body"]) if share.kind in {"answer", "article"} and not meta.get("is_video") else "",
                "is_video": bool(meta.get("is_video")),
                "time": meta["published"],
                "images": [meta["image"]] if meta["image"] else [], "source": "page",
            }
    except (httpx.HTTPError, ValueError):
        pass
    title = share.card_title.strip()
    desc = share.card_description.strip()
    # “知乎/打开知乎”是分享入口的通用标题，不代表取得了目标内容。
    if title and title not in {"知乎", "打开知乎"}:
        return {"title": title, "author": "", "body": desc, "time": "", "images": [share.card_image] if share.card_image else [], "source": "card"}
    raise ValueError("暂时无法取得这条知乎内容；页面可能需要登录或已删除")


def format_content(share: Share, data: dict) -> str:
    """按问题/回答/文章选择标题标签，整理正文预览，并保留原链接和来源说明。"""
    label = {"question": "知乎问题", "answer": "知乎回答", "article": "知乎文章"}[share.kind]
    lines = [f"【{label}】"]
    if data.get("title"):
        lines.append(data["title"])
    if data.get("author"):
        lines.append(f"作者：{data['author']}")
    if data.get("time"):
        lines.append(f"发布：{data['time']}")
    if data.get("source") == "card":
        lines.append("分享卡片提供的简介：")
    body = (data.get("body") or "").strip()
    if len(body) > 500:
        body = body[:500] + "…（更多内容请打开原链接）"
    if body:
        lines.append(body)
    ai_line = content_summary.format_ai_summary_line(None if data.get("is_video") else data.get("ai_summary"))
    if ai_line:
        lines.append(ai_line)
    lines.append(share.url)
    return "\n".join(lines)
