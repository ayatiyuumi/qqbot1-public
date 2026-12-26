"""按视频身份抓取有限样本；不导入已有解析插件，因此各插件可独立关闭。

从 handlers.collect 进入：识别视频 → 还原短链 → 查完整结果缓存 →
必要时查询详情 → 并行抓评论和当前分P弹幕 → 返回 Samples。
Samples 可以带 warnings：一个阶段失败仍保留另一阶段的内容。
缓存分为短链、详情、阶段样本和完整结果；登录态只用摘要参与缓存身份。
BV/av 指整个视频，cid 指一个分P，因此评论和弹幕使用不同的缓存身份。
"""
import asyncio
from dataclasses import dataclass, field
import json
import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit
from xml.etree import ElementTree

import httpx
from src.bot_core import health
from src.bot_core.shared_cache import SharedWork, TTLCache, digest
from src.bot_core.workload import resource_phase, WorkloadDenied
from src.bot_core.share_card import dict_at
from src.bot_core.share_preview import _card, _strings, find_share, setting
from src.proxy_access import first_available_proxy
from .sampling import danmaku_sample

_BV = re.compile(r"BV[1-9A-HJ-NP-Za-km-z]{10}")
_AV = re.compile(r"\bav(\d{1,15})\b", re.I)
_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
_HOSTS = {"b23.tv", "bili2233.cn", "www.bilibili.com", "m.bilibili.com", "bilibili.com"}
# 评论属于整个视频，弹幕属于具体分P；分别缓存以便热评/分析互相复用。
_cache = TTLCache(16, 300)
_info_cache = TTLCache(32, 300)
_stage_cache = TTLCache(32, 300, max_bytes=8 * 1024 * 1024)
_short_cache = TTLCache(32, 300)
_work = SharedWork()
_FETCH_BUDGET = 44  # 给外层45秒总超时预留少量清理时间，以便返回部分结果。


class AnalysisError(ValueError):
    """可以直接发给用户的操作提示；不包含原始接口内容。"""


@dataclass(frozen=True)
class VideoRef:
    """用户输入身份：kind 是 bvid/aid/url，page 是从一开始的分P序号。"""
    kind: str
    value: str
    page: int = 1


@dataclass
class Samples:
    """查询结果容器；warnings 和 busy_stages 保留缺失原因，不代表完全没有讨论。"""
    bvid: str
    title: str
    page: int
    comments: list[str] = field(default_factory=list)
    danmakus: list[str] = field(default_factory=list)
    hot: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    danmaku_total: int = 0
    danmaku_sampling: str = ""
    busy_stages: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class VideoInfo:
    """官方确认的视频身份；cids 按分P顺序排列，page=1 对应 cids[0]。"""
    aid: int
    bvid: str
    title: str
    cids: tuple[int, ...]


def classify(url: str):
    """先验证域名再识别路径，群消息不能指定任意请求目标。"""
    try:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.port not in (None, 443):
            return None
        if parsed.username or parsed.password:
            return None
        if parsed.hostname in {"b23.tv", "bili2233.cn"}:
            return "url", url
        match = re.fullmatch(r"/video/(BV[1-9A-HJ-NP-Za-km-z]{10}|av\d{1,15})/?", parsed.path)
        if match:
            return "url", url
    except ValueError:
        return None
    return None


def direct_ref(url: str) -> VideoRef | None:
    """将完整视频地址转换为 bvid/aid 与分P；短链需交 resolve 还原。
    格式不支持返回 None，已经识别的视频链接却有非法分P时给出明确提示。
    """
    if not classify(url):
        return None
    parsed = urlsplit(url)
    if parsed.hostname in {"b23.tv", "bili2233.cn"}:
        return None
    value = parsed.path.strip("/").split("/")[-1]
    try:
        page = int((parse_qs(parsed.query).get("p") or ["1"])[0])
    except ValueError:
        raise AnalysisError("分P参数应为正整数。") from None
    if not 1 <= page <= 1000:
        raise AnalysisError("分P参数超出可用范围。")
    return VideoRef("bvid" if value.startswith("BV") else "aid", value.removeprefix("av"), page)


def find_ref(message) -> VideoRef | None:
    """优先认分享地址，再认消息或 QQ 卡片里的裸 BV/av；不联网。
    """
    share = find_share(message, classify)
    if share:
        return direct_ref(share.url) or VideoRef("url", share.url)
    # 裸 BV/av 号也可来自 QQ JSON 卡片；其它平台网址中的 BV 不作视频输入。
    for seg in message:
        values = _strings(_card(seg)) if seg.type == "json" else [seg.data.get("text", "")] if seg.type == "text" else []
        for text in values:
            if "http://" in text or "https://" in text:
                continue
            match = _BV.search(text)
            if match:
                return VideoRef("bvid", match[0])
            match = _AV.search(text)
            if match:
                return VideoRef("aid", match[1])
    return None


async def read_bytes(client, url: str, *, params=None, headers=None, limit=4 * 1024 * 1024) -> bytes:
    """流式读取先检查体积；不跟随 API 重定向，也不打印响应内容。"""
    async with client.stream("GET", url, params=params, headers=headers) as response:
        response.raise_for_status()
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > limit:
                raise AnalysisError("接口响应过大，本次抓取已停止。")
            chunks.append(chunk)
    return b"".join(chunks)


async def api(client, path, params, headers):
    """调用固定 API 域名，先检查业务 code，再返回 data 字典。
    只向用户报告安全错误，不包含 Cookie、原响应正文或任意网站地址。
    """
    body = await read_bytes(client, "https://api.bilibili.com" + path, params=params, headers=headers)
    try:
        data = json.loads(body)
        code = data.get("code")
        if code != 0:
            if code in {-101, -352, -412, -403, 61000}:
                raise AnalysisError("B站接口受限或需要有效登录态，请更新 B站登录后重试。")
            raise AnalysisError(f"B站接口未能返回数据（代码 {code if isinstance(code, int) else '未知'}）。")
        payload = data.get("data") or {}
        if not isinstance(payload, dict):
            raise AnalysisError("B站接口返回的数据格式异常。")
        return payload
    except (TypeError, AttributeError, json.JSONDecodeError):
        raise AnalysisError("B站接口返回的数据格式异常。") from None


async def resolve(client, ref: VideoRef) -> VideoRef:
    """只读取短链响应头，最多检查四步跳转，逐步重新验证允许的 B站地址。
    """
    if ref.kind != "url":
        return ref
    url = ref.value
    for _ in range(4):
        if not classify(url):
            raise AnalysisError("短链跳转到了非 B站视频地址。")
        direct = direct_ref(url)
        if direct:
            return direct
        # 短链只读响应头；不会向跳转目标转发 Cookie。
        async with client.stream("GET", url, headers=_HEADERS) as response:
            if response.status_code not in {301, 302, 303, 307, 308}:
                raise AnalysisError("未能从短链还原视频，请使用 BV号或完整视频链接。")
            url = urljoin(url, response.headers.get("location", ""))
    raise AnalysisError("短链跳转次数过多。")


def _reply_items(data: dict):
    """置顶在前，再取热评和普通评论。每条根评论后只跟它的直接回复。"""
    def roots():
        pinned = dict_at(data, "upper", "top")
        if pinned:
            yield pinned
        for key in ("hots", "replies"):
            values = data.get(key)
            if isinstance(values, list):
                yield from values

    for root in roots():
        if not isinstance(root, dict):
            continue
        yield root, True
        replies = root.get("replies")
        if isinstance(replies, list):
            for child in replies:
                if isinstance(child, dict):
                    yield child, False


def _like_count(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def add_replies(data: dict, comments: list[str], hot: list[dict], seen: set):
    """按评论编号去重。根评论和回复合计最多一百条，只有根评论参与热评排行。"""
    for item, is_root in _reply_items(data):
        if len(comments) >= 100:
            return
        text = str(dict_at(item, "content").get("message") or "").strip()[:500]
        identity = str(item.get("rpid") or text)
        if not text or identity in seen:
            continue
        seen.add(identity)
        comments.append(text)
        if is_root:
            hot.append({
                "text": text,
                "author": str(dict_at(item, "member").get("uname") or "匿名")[:40],
                "likes": _like_count(item.get("like")),
            })


async def get_comments(client, aid: int, headers, samples: Samples):
    """热门评论最多五页、一百条，包含根评论的回复；去重和上限在 add_replies。
    中途异常会留下已加入 Samples 的内容，供阶段失败处理保留部分结果。
    """
    seen = set()
    for page in range(1, 6):
        data = await api(client, "/x/v2/reply", {"type": 1, "oid": aid, "pn": page, "ps": 20, "sort": 2}, headers)
        before = len(samples.comments)
        add_replies(data, samples.comments, samples.hot, seen)
        if len(samples.comments) >= 100 or len(samples.comments) == before:
            break
        pagination = data.get("page") or {}
        if page * int(pagination.get("size") or 20) >= int(pagination.get("count") or len(samples.comments)):
            break
    samples.hot.sort(key=lambda item: item["likes"], reverse=True)
    samples.hot[:] = samples.hot[:5]


async def get_danmaku(client, cid: int, headers, samples: Samples):
    """读取当前 cid 的 XML，拒绝 HTML、JSON 和带实体声明的内容。
    有效弹幕由 sampling 选样，接口失败不能当作没有弹幕。
    """
    body = await read_bytes(client, "https://api.bilibili.com/x/v1/dm/list.so", params={"oid": cid}, headers=headers)
    # 常见登录/风控返回 HTML 或 JSON。不能把错误响应视为空弹幕。
    if not body.lstrip().startswith((b"<?xml", b"<i>" , b"<i ")) or b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise AnalysisError("弹幕接口暂不可用。")
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        raise AnalysisError("弹幕接口返回了无效数据。") from None
    if root.tag != "i":
        raise AnalysisError("弹幕接口返回了无效数据。")
    samples.danmakus, samples.danmaku_total, samples.danmaku_sampling = danmaku_sample(root)


@dataclass(frozen=True)
class _SampleQuery:
    """本次等待的截止时间只属于本次查询。不同查询可以共享一次实际抓取。"""
    info: VideoInfo
    page: int
    scope: str = field(repr=False)
    headers: dict = field(repr=False)
    proxy: str = field(repr=False)
    deadline: float

    async def stage(self, label: str) -> Samples:
        cid = self.info.cids[self.page - 1]
        identity = self.info.aid if label == "comments" else cid
        key = (self.scope, label, identity)
        cached = _stage_cache.get(key)
        health.cache_stats("comment_analysis", "samples", len(_stage_cache), hit=cached is not None)
        if cached is not None:
            _record_cached_stage(label, cached.comments if label == "comments" else cached.danmakus)
            return cached

        async def fetch() -> Samples:
            task = _fetch_stage(label, self.info, self.page, cid, self.headers, self.proxy, key)
            return await asyncio.wait_for(task, timeout=45)

        remaining = max(0.001, self.deadline - time.monotonic())
        try:
            return await asyncio.wait_for(_work.run(key, fetch), timeout=remaining)
        except TimeoutError as exc:
            health.record("comment_analysis", label, ok=False, error=exc)
            warning = label + "：抓取超时，已保留其它阶段结果。"
            return Samples(self.info.bvid, self.info.title, self.page, warnings=[warning])


def _merge_stage(target: Samples, label: str, stage: Samples) -> None:
    """合并时复制本轮会使用的列表和热评字典，避免改动阶段缓存。"""
    if label == "comments":
        target.comments = list(stage.comments)
        target.hot = [item.copy() for item in stage.hot]
    else:
        target.danmakus = list(stage.danmakus)
        target.danmaku_total = stage.danmaku_total
        target.danmaku_sampling = stage.danmaku_sampling
    target.warnings.extend(stage.warnings)
    target.busy_stages.extend(stage.busy_stages)


async def _collect(ref: VideoRef, full: bool, proxy: str) -> Samples:
    """负责一次查询的数据编排，full=False 只抓评论。
    先尝试已验证身份的完整缓存，再必要时查详情；评论与弹幕并行，
    各自缓存与报错，只有没有警告的完整结果才进入结果缓存。
    """
    # monotonic 是不受系统时钟调整影响的计时；各阶段共用同一次查询的截止时间。
    deadline = time.monotonic() + _FETCH_BUDGET
    cookie = setting("BILIBILI_COOKIE", "https://api.bilibili.com/")
    if not cookie and setting("BILI_SESSDATA"):
        cookie = "SESSDATA=" + setting("BILI_SESSDATA")
    headers = dict(_HEADERS)
    if cookie:
        headers["Cookie"] = cookie
    # 登录态改变后重新抓取，不复用旧登录态取得的内容；仅保存凭据摘要。
    scope = digest(cookie)
    if ref.kind == "url":
        ref = await _resolved_ref(ref, proxy)
    # 完整结果已经验证过视频身份和分P。最多查16项，直接识别其BV/av身份，
    # 避免较早建立的视频详情缓存过期后，又依赖一次不必要的详情请求。
    cached = _cached_result(ref, scope, full)
    health.cache_stats("comment_analysis", "result", len(_cache), hit=cached is not None)
    if cached is not None:
        return _use_cached_result(cached, full)
    info = await _video_info(ref, scope, headers, proxy)
    if not 1 <= ref.page <= len(info.cids):
        raise AnalysisError("该视频没有指定的分P。")
    key = (scope, info.aid, ref.page, full)
    cached = _cache.get(key)
    if cached is not None:
        return _use_cached_result(cached, full)
    samples = Samples(info.bvid, info.title, ref.page)

    query = _SampleQuery(info, ref.page, scope, headers, proxy, deadline)
    labels = ("comments", "danmaku") if full else ("comments",)
    # 并发抓取，按固定顺序合并，避免两个任务同时修改同一个结果。
    stages = await asyncio.gather(*(query.stage(label) for label in labels))
    for label, stage in zip(labels, stages):
        _merge_stage(samples, label, stage)
    if not samples.warnings:
        _cache.put(key, samples)
    health.cache_stats("comment_analysis", "result", len(_cache))
    health.gauge("comment_analysis", cache_entries=len(_cache), stage_cache_entries=len(_stage_cache),
                 cache_hit=False, comment_samples=len(samples.comments), danmaku_samples=len(samples.danmakus))
    return samples


# 结果匹配同时核对登录态、完整/热评模式、分P和 BV/av 身份；缓存不能绕过输入范围验证。
# 完整结果尚有效时可直接使用，不强迫重新访问已过期的详情缓存。
def _cached_result(ref, scope, full):
    """在最多十六份有效结果里按登录态、模式、分P及 BV/av 查找。
    结果自己已经包含视频身份，查找不依赖寿命可能更短的详情缓存。
    """
    for key, samples in _cache.items():
        cached_scope, aid, page, cached_full = key
        if (cached_scope == scope and page == ref.page and cached_full == full
                and ((ref.kind == "bvid" and ref.value == samples.bvid)
                     or (ref.kind == "aid" and ref.value == str(aid)))):
            return _cache.get(key)  # 命中后照常更新最近使用顺序，不延长有效期。
    return None


def _use_cached_result(samples, full):
    """复用数据，同时把本次使用涉及的阶段更新为成功或正常无样本。
    """
    _record_cached_stage("comments", samples.comments)
    if full:
        _record_cached_stage("danmaku", samples.danmakus)
    health.gauge("comment_analysis", cache_entries=len(_cache), cache_hit=True,
                 comment_samples=len(samples.comments), danmaku_samples=len(samples.danmakus))
    return samples


def _record_cached_stage(label, texts):
    """缓存中的空列表表示接口正常返回无样本，记录跳过而非故障。
    """
    if texts:
        health.record("comment_analysis", label, elapsed=0)
    else:
        health.skip("comment_analysis", label, "empty_samples")


async def _on_route(proxy, operation):
    # 每个共享工作自己持有 HTTP 客户端，某个调用者取消不会提前关闭别人的连接。
    """让一份共享工作独自拥有 HTTP 会话，避免某个等待者取消关闭他人连接。
    """
    async with httpx.AsyncClient(timeout=12, trust_env=False, follow_redirects=False, proxy=proxy or None) as client:
        return await operation(client)


# 一次共享工作持有一个 parser 阶段名额，直连/代理回退都在同一占位内。
# 每条线路使用自己的连接和阶段结果，取消一个等待者不会关闭其它人共享的请求。
async def _with_fallback(operation, proxy):
    """一份阶段工作持有一个 parser 名额，直连与备用线路都在其中执行。
    """
    async with resource_phase("parser"):
        return await _try_routes(operation, proxy)


# 先走直连，仅在连接问题或指定 HTTP 风控状态下换已选代理；业务错误和登录限制不无限重试。
# 只重试当前失败阶段，评论成功后弹幕失败不应再抓同一批评论。
async def _try_routes(operation, proxy):
    """先直连；只对连接问题或 HTTP 403/412 尝试已选代理。
    业务风控、登录失败和其他 HTTP 错误直接向上传递，不重复刷接口。
    """
    try:
        return await _on_route("", operation)
    except (httpx.TransportError, httpx.HTTPStatusError) as exc:
        retryable = isinstance(exc, httpx.TransportError) or exc.response.status_code in {403, 412}
        if not proxy or not retryable:
            raise
        return await _on_route(proxy, operation)


async def _resolved_ref(ref, proxy):
    """合并相同短链的还原，并短期缓存视频地址；短链请求不携带登录 Cookie。
    """
    cached = _short_cache.get(ref.value)
    health.cache_stats("comment_analysis", "short", len(_short_cache), hit=cached is not None)
    if cached is not None:
        return cached

    async def fetch():
        result = await _with_fallback(lambda client: resolve(client, ref), proxy)
        _short_cache.put(ref.value, result)
        health.cache_stats("comment_analysis", "short", len(_short_cache))
        return result

    return await _work.run(("short", ref.value), lambda: asyncio.wait_for(fetch(), timeout=45))


async def _video_info(ref, scope, headers, proxy):
    """得到 aid、bvid 与每个分P的 cid，并为 BV 和 av 同时存身份入口。
    首次未知两种身份可能各请求一次；之后评论可按 aid 共用，弹幕按 cid 区分。
    """
    key = (scope, ref.kind, ref.value)
    cached = _info_cache.get(key)
    health.cache_stats("comment_analysis", "detail", len(_info_cache), hit=cached is not None)
    if cached is not None:
        return cached

    async def fetch():
        data = await _with_fallback(lambda client: api(client, "/x/web-interface/view", {ref.kind: ref.value}, headers), proxy)
        try:
            aid, bvid = int(data["aid"]), str(data["bvid"])
            pages = data.get("pages") or [{"cid": data["cid"]}]
            cids = tuple(int(page["cid"]) for page in pages[:1000])
            if aid <= 0 or not cids or any(cid <= 0 for cid in cids) or not _BV.fullmatch(bvid):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise AnalysisError("视频详情缺少可用编号。") from None
        info = VideoInfo(aid, bvid, str(data.get("title") or bvid)[:160], cids)
        # 两种别名指向同一份详情；后续转换到 aid/cid 时不再各抓一份。
        _info_cache.put((scope, "bvid", bvid), info)
        _info_cache.put((scope, "aid", str(aid)), info)
        health.cache_stats("comment_analysis", "detail", len(_info_cache))
        return info

    return await _work.run(("detail", *key), lambda: asyncio.wait_for(fetch(), timeout=45))


async def _fetch_stage(label, info, page, cid, headers, proxy, key):
    """只执行评论或弹幕中的一个阶段。每条线路使用独立 Samples，
    两条线路都失败时保留已取得最多内容的一次，并附安全警告，不缓存故障。
    """
    best = Samples(info.bvid, info.title, page)

    # kind 决定评论或当前 cid 的弹幕；分别写入独立尝试对象，再由外层合并成功样本。
    async def operation(client):
        nonlocal best
        attempt = Samples(info.bvid, info.title, page)
        try:
            if label == "comments":
                await get_comments(client, info.aid, headers, attempt)
            else:
                await get_danmaku(client, cid, headers, attempt)
        except Exception:
            # 备用线路也失败时，保留先前已得到的最多样本。
            if len(attempt.comments) + len(attempt.danmakus) > len(best.comments) + len(best.danmakus):
                best = attempt
            raise
        best = attempt
        return attempt

    try:
        best = await _with_fallback(operation, proxy)
        texts = best.comments if label == "comments" else best.danmakus
        if texts:
            health.record("comment_analysis", label)
        else:
            health.skip("comment_analysis", label, "empty_samples")
        size = len(json.dumps([best.comments, best.hot, best.danmakus], ensure_ascii=False).encode())
        _stage_cache.put(key, best, size=size)
        health.cache_stats("comment_analysis", "samples", len(_stage_cache))
    except (AnalysisError, WorkloadDenied, httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc, WorkloadDenied):
            health.skip("comment_analysis", label, "workload_busy")
            health.gauge("comment_analysis", last_rejected_stage=label, last_rejected_at=time.time())
            best.busy_stages.append(label)
        else:
            health.record("comment_analysis", label, ok=False, error=exc)
        best.warnings.append(label + "：" + (str(exc) if isinstance(exc, (AnalysisError, WorkloadDenied)) else "抓取失败，请稍后重试。"))
    best.hot.sort(key=lambda item: item["likes"], reverse=True)
    best.hot[:] = best.hot[:5]
    return best


# 整次抓取有总超时，阶段也有自己的受限网络读取；超时后保留已完成且有效的阶段。
# 对外返回 Samples，警告与空列表必须一起阅读：失败没有数据与接口正常空样本不是同一状态。
async def collect(ref: VideoRef, *, full=True) -> Samples:
    """对外入口：选择代理、给整次抓取设置四十五秒上限、记录总体健康。
    返回值可能带部分阶段警告，由 handlers 原样保留已取得的内容。
    """
    proxy = await asyncio.to_thread(first_available_proxy)
    started = time.monotonic()

    try:
        # 直连/备用线路以及等待共享工作均受这次查询的总超时约束。
        samples = await asyncio.wait_for(_collect(ref, full, proxy), timeout=45)
        if samples.warnings and len(samples.busy_stages) == len(samples.warnings):
            health.skip("comment_analysis", "fetch", "workload_busy")
        else:
            health.record("comment_analysis", "fetch", ok=not samples.warnings, elapsed=time.monotonic() - started)
        return samples
    except WorkloadDenied:
        health.skip("comment_analysis", "fetch", "workload_busy")
        health.gauge("comment_analysis", last_rejected_stage="fetch", last_rejected_at=time.time())
        raise
    except Exception as exc:
        health.record("comment_analysis", "fetch", ok=False, error=exc, elapsed=time.monotonic() - started)
        raise
