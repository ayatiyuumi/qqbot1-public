"""从 X / Twitter 截图抽出帖子编号、账号和正文，再按 ID / SauceNAO / 搜索补全。

只由 /搜X 命令调用，不旁听普通群图，也不建全站帧库。
"""

from __future__ import annotations

import asyncio
import base64
import math
import os
import re
import secrets
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import httpx
from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Bot, MessageEvent, MessageSegment
from nonebot.log import logger
from PIL import Image

from src.bot_core.share_preview import Share, setting
from src.bot_core.x_login import twitter_auth_token
from src.plugins.image_store import ocr as image_ocr
from src.proxy_access import first_available_proxy

from . import parser


VISION_TIMEOUT = 45.0
SAUCENAO_TIMEOUT = 35.0
SAUCENAO_MIN_SIMILARITY = 70.0
SAUCENAO_LIMIT = 3
SEARCH_LIMIT = 3
IMAGE_MAX_BYTES = 15 * 1024 * 1024
IMAGE_MAX_EDGE = 1600

WAITING = "正在从截图里找原帖…"
NO_IMAGE_HINT = (
    "用法：把截图和 /搜X 一起发，或先引用截图再发 /搜X。"
    "不会自动搜普通群图。"
)
EMPTY_HINT = (
    "没找到对应帖子。可以把帖子界面（链接、@账号、正文）裁进图里再试。"
)
NO_CLUE_HINT = "没从截图里读到帖子编号、账号或正文。可以把状态栏和正文裁进图里再试。"
FETCH_FAIL = "这次没能从截图里找到原帖，请稍后再试。"

VISION_PROMPT = (
    "这是一张可能来自 X 或 Twitter 的帖子截图。"
    "只输出一个 JSON 对象，不要 markdown，不要解释。"
    "字段："
    '{"status_id":"10到25位纯数字或空字符串","handle":"不含@的账号名","tweet_text":"画面里能读到的帖子正文"}'
    "看不到的字段用空字符串。"
    "tweet_text 不要包含转帖、回复、点赞、书签、翻译帖子等按钮字。"
    "有 /status/数字 就原样抄数字。"
)

_STATUS_USER_RE = re.compile(
    r"(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,15})/(?:web/)?status/(\d{10,25})",
    re.I,
)
_STATUS_RE = re.compile(r"(?:/status/|status[:：\s#]+)(\d{10,25})", re.I)
_HANDLE_RE = re.compile(r"@([A-Za-z0-9_]{1,15})")
_HANDLE_LABELED_RE = re.compile(
    r"(?:账号|用户名|handle|username)[:：\s@]*([A-Za-z0-9_]{1,15})",
    re.I,
)


@dataclass
class Clues:
    status_id: str = ""
    handle: str = ""
    tweet_text: str = ""
    raw_text: str = ""


@dataclass
class ShotHit:
    post_id: str
    share: Share
    data: dict
    source: str
    extra: str = ""


@dataclass
class ShotResult:
    hits: list[ShotHit] = field(default_factory=list)
    clues: Clues = field(default_factory=Clues)
    note: str = ""


def _valid_status(value: object) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if 10 <= len(digits) <= 25:
        return digits
    return ""


def _valid_handle(value: object) -> str:
    text = str(value or "").strip().lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{1,15}", text or ""):
        return text
    return ""


def fill_ids(clues: Clues, text: str) -> None:
    blob = text or ""
    if clues.status_id and not _valid_status(clues.status_id):
        blob = f"{clues.status_id} {blob}"
        clues.status_id = ""
    if clues.handle and not _valid_handle(clues.handle):
        blob = f"@{clues.handle} {blob}"
        clues.handle = ""
    found = _STATUS_USER_RE.search(blob)
    if found:
        if not clues.status_id:
            clues.status_id = found.group(2)
        if not clues.handle and found.group(1).lower() != "i":
            clues.handle = found.group(1)
    if not clues.status_id:
        found = _STATUS_RE.search(blob)
        if found:
            clues.status_id = found.group(1)
    if not clues.handle:
        found = _HANDLE_RE.search(blob) or _HANDLE_LABELED_RE.search(blob)
        if found:
            clues.handle = found.group(1)


def parse_vision_json(raw: str) -> Clues:
    text = (raw or "").strip()
    clues = Clues(raw_text=text)
    data = image_ocr.vision_fields(text)
    if not data:
        fill_ids(clues, text)
        if data is None and not clues.tweet_text:
            clues.tweet_text = image_ocr.clue_text(text, 80)
        return clues
    clues.status_id = _valid_status(data.get("status_id"))
    clues.handle = _valid_handle(data.get("handle"))
    clues.tweet_text = image_ocr.clue_text(data.get("tweet_text"), 80)
    fill_ids(clues, " ".join((clues.status_id, clues.handle, clues.tweet_text, clues.raw_text)))
    return clues


def image_segment(event: MessageEvent) -> MessageSegment | None:
    images = [seg for seg in event.get_message() if seg.type == "image"]
    if not images:
        reply = getattr(event, "reply", None)
        if reply is not None:
            try:
                images = [seg for seg in reply.message if seg.type == "image"]
            except (AttributeError, TypeError):
                images = []
    return images[0] if images else None


async def _resolve_ref(ref: str, *, trusted_local: bool = False) -> bytes | None:
    if not isinstance(ref, str) or not ref.strip():
        return None
    ref = ref.strip()
    if ref.startswith("base64://"):
        try:
            return base64.b64decode(ref[len("base64://"):])
        except Exception:
            return None
    if ref.startswith(("http://", "https://")):
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                resp = await client.get(ref)
                if resp.status_code == 200 and len(resp.content) <= IMAGE_MAX_BYTES:
                    return resp.content
        except Exception:
            return None
        return None
    if not trusted_local:
        return None
    raw = ref[len("file://"):] if ref.startswith("file://") else ref
    path = Path(raw)
    try:
        if path.is_file() and path.stat().st_size <= IMAGE_MAX_BYTES:
            return path.read_bytes()
    except OSError:
        return None
    return None


async def get_image_bytes(bot: Bot, seg: MessageSegment) -> bytes:
    data = seg.data or {}
    tried: set[str] = set()
    for ref in (data.get("url"), data.get("file")):
        if not isinstance(ref, str) or not ref or ref in tried:
            continue
        tried.add(ref)
        blob = await _resolve_ref(ref)
        if blob is not None:
            return blob
    file_id = data.get("file")
    if isinstance(file_id, str) and file_id and not file_id.startswith("base64://"):
        try:
            resp = await asyncio.wait_for(bot.get_image(file=file_id), timeout=15.0)
        except Exception as exc:
            logger.warning(f"[x-shot] get_image 失败：{exc!r}")
        else:
            if isinstance(resp, dict):
                for field in ("file", "url"):
                    ref = resp.get(field)
                    if not isinstance(ref, str) or not ref or ref in tried:
                        continue
                    tried.add(ref)
                    blob = await _resolve_ref(ref, trusted_local=True)
                    if blob is not None:
                        return blob
    raise ValueError("无法获取图片内容，请重新发送截图后再试。")


def _prepare_jpeg(raw: bytes) -> bytes:
    if len(raw) > IMAGE_MAX_BYTES:
        raise ValueError("图片太大，请发送小于 15 MB 的单张图片。")
    try:
        with Image.open(BytesIO(raw)) as original:
            original.load()
            image = original.convert("RGB")
    except Exception as exc:
        raise ValueError("图片无法读取，请换一张 JPG、PNG 或 WebP 图片。") from exc
    image.thumbnail((IMAGE_MAX_EDGE, IMAGE_MAX_EDGE))
    output = BytesIO()
    image.save(output, format="JPEG", quality=85)
    return output.getvalue()


async def _vision_json(image_bytes: bytes) -> str:
    return await image_ocr.request_vision(
        _prepare_jpeg(image_bytes), "image/jpeg", VISION_PROMPT, timeout=VISION_TIMEOUT, accept=str.strip,
    )


async def extract_clues(image_bytes: bytes) -> Clues:
    try:
        raw = await _vision_json(image_bytes)
        clues = parse_vision_json(raw)
        if clues.status_id or clues.handle or clues.tweet_text:
            return clues
    except Exception as exc:
        logger.info(f"[x-shot] 视觉抽线索失败，改 OCR：{exc!r}")

    text, _backend = await image_ocr._ocr_image(image_bytes, "image/jpeg")
    clues = Clues(raw_text=text or "")
    fill_ids(clues, clues.raw_text)
    if not clues.tweet_text:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        clues.tweet_text = image_ocr.clue_text(max(lines, key=len) if lines else text, 80)
    return clues


def _saucenao_key() -> str:
    key = os.getenv("SAUCENAO_API_KEY", "").strip()
    if key:
        return key
    try:
        value = getattr(get_driver().config, "saucenao_api_key", "")
    except ValueError:
        value = ""
    return str(value or "").strip()


def twitter_candidates(payload: dict) -> list[tuple[str, str, float]]:
    """只信任 Twitter 索引（41）里的 tweet_id。返回 (post_id, handle, similarity)。"""
    candidates: list[tuple[str, str, float]] = []
    seen: set[str] = set()
    for result in payload.get("results") or []:
        if not isinstance(result, dict):
            continue
        header = result.get("header") or {}
        data = result.get("data") or {}
        if not isinstance(header, dict) or not isinstance(data, dict):
            continue
        try:
            index = int(header.get("index_id", -1))
            similarity = float(header.get("similarity", 0))
        except (TypeError, ValueError):
            continue
        post_id = _valid_status(data.get("tweet_id") or data.get("twitter_id"))
        if not post_id:
            for url in data.get("ext_urls") or []:
                found = _STATUS_RE.search(str(url or ""))
                if found:
                    post_id = found.group(1)
                    break
        handle = _valid_handle(data.get("twitter_user_handle") or data.get("user_name"))
        if (
            index != 41
            or not math.isfinite(similarity)
            or not SAUCENAO_MIN_SIMILARITY <= similarity <= 100
            or not post_id
            or post_id in seen
        ):
            continue
        seen.add(post_id)
        candidates.append((post_id, handle, similarity))
    candidates.sort(key=lambda item: item[2], reverse=True)
    return candidates[:SAUCENAO_LIMIT]


async def search_by_image(image_bytes: bytes) -> list[tuple[str, str, float]]:
    key = _saucenao_key()
    if not key:
        return []
    jpeg = _prepare_jpeg(image_bytes)
    proxy = first_available_proxy(setting("X_PROXY"))
    async with httpx.AsyncClient(timeout=SAUCENAO_TIMEOUT, proxy=proxy or None, trust_env=False) as client:
        response = await client.post(
            "https://saucenao.com/search.php",
            data={"api_key": key, "output_type": "2", "db": "41", "numres": "8"},
            files={"file": ("query.jpg", jpeg, "image/jpeg")},
        )
    if response.status_code != 200:
        logger.info(f"[x-shot] SauceNAO HTTP {response.status_code}")
        return []
    try:
        payload = response.json()
        status = int(payload["header"].get("status", 0))
    except (ValueError, TypeError, KeyError, AttributeError):
        return []
    if status != 0:
        return []
    return twitter_candidates(payload)


def _share_for(post_id: str, handle: str = "") -> Share:
    user = handle or "i"
    return Share(url=f"https://x.com/{user}/status/{post_id}", kind="post", value=post_id)


def _tweet_ids_from_search(data: object) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def visit(value: object) -> None:
        if isinstance(value, dict):
            tweet = parser._unwrap_tweet(value)
            if tweet is not None:
                rest_id = _valid_status(tweet.get("rest_id") or (tweet.get("legacy") or {}).get("id_str"))
                user = ((tweet.get("core") or {}).get("user_results") or {}).get("result") or {}
                core = user.get("core") if isinstance(user, dict) else {}
                legacy = user.get("legacy") if isinstance(user, dict) else {}
                handle = _valid_handle(
                    (core or {}).get("screen_name") or (legacy or {}).get("screen_name")
                )
                if rest_id and rest_id not in seen:
                    seen.add(rest_id)
                    found.append((rest_id, handle))
                    return
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(data)
    return found


async def search_timeline(handle: str, tweet_text: str) -> list[tuple[str, str]]:
    """用登录态 SearchTimeline Latest 搜 from:账号 \"正文\"。"""
    token = twitter_auth_token()
    if not token:
        return []
    query_parts: list[str] = []
    if handle:
        query_parts.append(f"from:{handle}")
    snippet = " ".join((tweet_text or "").split())[:80]
    if snippet:
        query_parts.append(f'"{snippet}"' if " " in snippet or len(snippet) > 8 else snippet)
    raw_query = " ".join(query_parts).strip()
    if len(raw_query) < 3:
        return []
    proxy = parser._outbound_proxy()
    kwargs: dict = {"timeout": 20, "trust_env": False, "follow_redirects": False}
    if proxy:
        kwargs["proxy"] = proxy
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            metadata = await parser._graphql_metadata(client)
            spec = (metadata.get("graphql") or {}).get("SearchTimeline") or {}
            query_id = spec.get("queryId", "")
            if not isinstance(query_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", query_id):
                return []
            csrf = secrets.token_hex(16)
            client.cookies.set("auth_token", token, domain=".x.com", path="/")
            client.cookies.set("ct0", csrf, domain=".x.com", path="/")
            await client.get("https://x.com", follow_redirects=True)
            csrf = next((cookie.value for cookie in client.cookies.jar if cookie.name == "ct0"), csrf)
            headers = {
                "authorization": metadata["header"]["authorization"],
                "x-csrf-token": csrf,
                "x-twitter-auth-type": "OAuth2Session",
                "x-twitter-active-user": "yes",
                "content-type": "application/json",
                "referer": "https://x.com/",
                "user-agent": "Mozilla/5.0",
            }
            url = f"https://x.com/i/api/graphql/{query_id}/SearchTimeline"
            response = await client.post(
                url,
                headers=headers,
                json={
                    "variables": {
                        "rawQuery": raw_query,
                        "count": 10,
                        "querySource": "typed_query",
                        "product": "Latest",
                    },
                    "features": spec.get("features") or {},
                    "queryId": query_id,
                },
            )
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[x-shot] SearchTimeline 失败：{exc!r}")
        return []
    if response.status_code != 200:
        logger.info(f"[x-shot] SearchTimeline HTTP {response.status_code}")
        return []
    try:
        body = response.json()
    except ValueError:
        return []
    if not isinstance(body, dict):
        return []
    return _tweet_ids_from_search(body)[:SEARCH_LIMIT]


async def _fetch_hit(post_id: str, handle: str, source: str, extra: str = "") -> ShotHit | None:
    share = _share_for(post_id, handle)
    try:
        data = await parser.fetch_post(share)
    except (httpx.HTTPError, ValueError) as exc:
        logger.info(f"[x-shot] 取帖失败 {post_id}: {exc!r}")
        return None
    return ShotHit(post_id=post_id, share=share, data=data, source=source, extra=extra)


async def find_posts(image_bytes: bytes) -> ShotResult:
    """编号直查 → SauceNAO Twitter 库 → 登录态关键词搜索。"""
    result = ShotResult()
    seen: set[str] = set()
    try:
        result.clues = await extract_clues(image_bytes)
    except Exception as exc:
        logger.info(f"[x-shot] 抽线索失败：{exc!r}")
        result.note = NO_CLUE_HINT
        return result

    async def add(post_id: str, handle: str, source: str, extra: str = "") -> None:
        if not post_id or post_id in seen or len(result.hits) >= SEARCH_LIMIT:
            return
        hit = await _fetch_hit(post_id, handle or result.clues.handle, source, extra)
        if hit is None:
            return
        seen.add(post_id)
        result.hits.append(hit)

    if result.clues.status_id:
        await add(result.clues.status_id, result.clues.handle, f"画面里的 {result.clues.status_id}")
    # 编号已经拿到原帖就停；后面两档是找不到编号时的兜底。
    if not result.hits:
        try:
            for post_id, handle, similarity in await search_by_image(image_bytes):
                await add(post_id, handle, "SauceNAO Twitter", f"相似度 {similarity:.1f}%")
        except Exception as exc:
            logger.info(f"[x-shot] SauceNAO 失败：{exc!r}")
    if not result.hits and (result.clues.handle or result.clues.tweet_text):
        try:
            for post_id, handle in await search_timeline(result.clues.handle, result.clues.tweet_text):
                await add(post_id, handle, "X 搜索")
        except Exception as exc:
            logger.info(f"[x-shot] 关键词搜索失败：{exc!r}")

    if not result.hits:
        if result.clues.status_id or result.clues.handle or result.clues.tweet_text:
            result.note = EMPTY_HINT
        else:
            result.note = NO_CLUE_HINT
    return result


def format_result(result: ShotResult) -> str:
    if not result.hits:
        return result.note or EMPTY_HINT
    lines = []
    for index, hit in enumerate(result.hits, 1):
        head = parser.format_post(hit.share, hit.data)
        extra = " · ".join(part for part in (hit.source, hit.extra) if part)
        if extra:
            head = f"{head}\n来源：{extra}"
        if index == 1:
            lines.append(head)
        else:
            lines.append(f"候选 {index}：{hit.share.url}")
    return "\n\n".join(lines)
