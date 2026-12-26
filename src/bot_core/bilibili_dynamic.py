"""B 站动态的图文提取。分享预览和订阅推送共用，不涉及网络与登录。"""


def normalize_pic(url) -> str:
    """补齐协议相对地址，跳过透明占位图。"""
    if not isinstance(url, str) or not url or "transparent.png" in url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    return url if url.startswith("http") else ""


def _pictures(values, field: str = "") -> list[str]:
    """图集提供含地址的字典，专栏封面则直接给出地址。"""
    images = []
    for value in values or []:
        if field:
            value = value.get(field) if isinstance(value, dict) else None
        url = normalize_pic(value)
        if url:
            images.append(url)
    return images


def extract_dynamic_content(item: dict) -> tuple[str, list[str], str]:
    """依次返回展示文字、配图和可用于文章摘要的正文。标题只用于展示。"""
    modules = item.get("modules") or {}
    dynamic = modules.get("module_dynamic") or {}
    desc = (dynamic.get("desc") or {}).get("text") or ""
    major = dynamic.get("major") or {}
    kind = major.get("type")

    if kind == "MAJOR_TYPE_DRAW":
        draw = major.get("draw") or {}
        return desc, _pictures(draw.get("items"), "src"), desc
    if kind == "MAJOR_TYPE_OPUS":
        opus = major.get("opus") or {}
        body = (opus.get("summary") or {}).get("text") or ""
        title = desc or body or opus.get("title") or ""
        return title, _pictures(opus.get("pics"), "url"), body or desc
    if kind == "MAJOR_TYPE_ARTICLE":
        article = major.get("article") or {}
        title = desc or article.get("desc") or article.get("title") or ""
        return title, _pictures(article.get("covers")), desc
    if kind == "MAJOR_TYPE_ARCHIVE":
        archive = major.get("archive") or {}
        title = desc or archive.get("title") or ""
        return title, _pictures([archive.get("cover")]), ""
    return desc, [], desc
