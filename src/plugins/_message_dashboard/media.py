"""按需读取 QQ 图片/合并转发；图片经鉴权代理，附件原始地址不下发浏览器。

主线：content 找原消息 → _load_content 分配预算 → _segments / _expand_forward 递归展开。
预算字典由所有子节点共同消耗，避免每一层都重新获得完整额度。
浏览器只拿短期图片编号；image 在服务端核对域名并下载图片，不直接暴露原始附件地址。
"""

import asyncio
import secrets
import time
from collections import OrderedDict
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import HTTPException

from src.bot_core.qq_ids import qq_api_id
from src.bot_core.qq_segments import forward_node

from .normalize import _segment_summary


# 这些限制覆盖一次“展开合并转发”的整个递归树，而不是每一层各算一次。
# 这样既能展示常见的多层转发，也不会让异常消息占住 Bot 的事件循环。
MAX_FORWARD_DEPTH = 4
MAX_FORWARD_CALLS = 20
MAX_FORWARD_NODES = 100
CONTENT_TIMEOUT = 30


def allowed_image_url(url: str) -> bool:
    """只下载 QQ 图片域名，拒绝本地地址、文件协议、任意网址和非标准端口。"""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        return (
            parsed.scheme in ("https", "http") and not parsed.username and not parsed.password
            and parsed.port in (None, 80, 443)
            and (
                host == "qpic.cn" or host.endswith(".qpic.cn")
                or host in ("multimedia.nt.qq.com", "multimedia.nt.qq.com.cn")
            )
        )
    except (TypeError, ValueError):
        return False


class MessageContent:
    def __init__(self, store, bots_provider, client_factory=None):
        self.store = store
        self.bots_provider = bots_provider
        # 测试时可注入 MockTransport；正式运行不访问本机代理或下载任意本地文件。
        self.client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=12, trust_env=False))
        self.images = OrderedDict()

    # 服务端保存真实 QQ 图片 URL，浏览器只取得随机短期编号；编号不是原始附件地址。
    # 有效期和容量限制会淘汰旧项；编号过期后需重新从原消息展开，不能长期复用。
    def _image_key(self, url):
        if not isinstance(url, str) or len(url) > 8192 or not allowed_image_url(url):
            return None
        now = time.monotonic()
        for key, (_, expires) in list(self.images.items()):
            if expires < now:
                del self.images[key]
        while len(self.images) >= 256:
            self.images.popitem(last=False)
        key = secrets.token_urlsafe(24)
        self.images[key] = (url, now + 600)
        return key

    @staticmethod
    def _forward_id(segment):
        """从 QQ 返回的转发段取得编号；编号只在服务端使用，不下发给浏览器。"""
        data = segment.get("data") if isinstance(segment, dict) else None
        value = data.get("id") if isinstance(data, dict) else None
        if value is None:
            return ""
        text = str(value)
        return text if text and len(text) <= 512 else ""

    # 整个展开树共享节点、图片与文字预算，不是每层递归各自重新获得完整上限。
    # 浏览器拿到结构化文字/图片编号/转发节点；实际图片下载仍由 image 接口再次检查。
    async def _segments(self, bot, segments, budget, *, depth, ancestry):
        """递归转换消息段。内层合并转发保留为结构化内容，而非文字摘要。"""
        result = []
        if not isinstance(segments, list):
            return [{"type": "text", "text": "[这条内容不是可解析的消息段]"}]
        for segment in segments[:64]:
            if not isinstance(segment, dict):
                continue
            if segment.get("type") == "image":
                data = segment.get("data") or {}
                key = self._image_key(data.get("url")) if isinstance(data, dict) and budget["images"] > 0 else None
                if key:
                    budget["images"] -= 1
                    result.append({"type": "image", "image_key": key})
                else:
                    result.append({"type": "text", "text": "[图片地址不可用，或已达到本次预览的 20 张上限]"})
            elif segment.get("type") == "forward":
                # 内层转发也由服务端继续读取，前端永远拿不到 QQ 的真实转发编号。
                nodes, truncated, notice = await self._expand_forward(
                    bot, self._forward_id(segment), budget,
                    depth=depth + 1, ancestry=ancestry,
                )
                result.append({
                    "type": "forward", "nodes": nodes,
                    "truncated": truncated, "notice": notice,
                })
            else:
                summary = _segment_summary(segment)
                if budget["text"] <= 0:
                    result.append({"type": "text", "text": "[内容过长，已截断]"})
                    break
                text = summary["text"][:budget["text"]]
                budget["text"] -= len(text)
                result.append({"type": "text", "text": text})
        return result

    async def _expand_forward(self, bot, forward_id, budget, *, depth, ancestry):
        """读取一层转发，并把其子节点继续递归解析；限制结果会变成页面提示。"""
        if not forward_id:
            return [], False, "这层合并转发没有可读取的编号。"
        if forward_id in ancestry:
            return [], False, "检测到重复或循环的合并转发，已停止继续读取。"
        if depth > MAX_FORWARD_DEPTH:
            return [], True, f"最多展开 {MAX_FORWARD_DEPTH} 层合并转发。"
        if budget["forward_calls"] <= 0:
            return [], True, "这次展开包含过多合并转发，已停止继续读取。"

        budget["forward_calls"] -= 1
        try:
            return (*await self._forward_nodes(
                bot, forward_id, budget, depth=depth, ancestry=ancestry | {forward_id},
            ), "")
        except Exception:
            # 某一层失效不应让已读取到的兄弟节点整体消失，也不记录原始异常内容。
            return [], False, "QQ 暂时无法读取这层合并转发，内容可能已失效。"

    async def _forward_nodes(self, bot, forward_id, budget, *, depth, ancestry):
        """读取一个转发编号对应的节点列表，并共享整棵树的节点/图片/文字预算。"""
        forwarded = await asyncio.wait_for(bot.call_api("get_forward_msg", id=forward_id), 10)
        source = forwarded.get("messages", forwarded.get("nodes", [])) if isinstance(forwarded, dict) else []
        if not isinstance(source, list) or not source:
            raise ValueError("empty forward")

        # budget 是同一份可变字典；子转发会消耗父转发剩余的配额。
        nodes = []
        truncated = False
        for node in source:
            if budget["nodes"] <= 0:
                truncated = True
                break
            data = forward_node(node)
            if data is None:
                continue
            budget["nodes"] -= 1
            sender = data.get("sender") or {}
            if not isinstance(sender, dict):
                sender = {}
            nodes.append({
                "user_name": str(
                    sender.get("card") or sender.get("nickname") or data.get("nickname")
                    or sender.get("user_id") or "转发成员"
                )[:200],
                "time": data.get("time") if isinstance(data.get("time"), (int, float)) else None,
                "segments": await self._segments(
                    bot, data.get("content", data.get("message", [])), budget,
                    depth=depth, ancestry=ancestry,
                ),
            })
        return nodes, truncated

    async def _load_content(self, bot, record):
        """从原消息开始读取；最外层仍沿用原来的“只显示转发节点”行为。"""
        message = await asyncio.wait_for(
            bot.call_api("get_msg", message_id=qq_api_id(record["message_id"])), 10
        )
        raw = message.get("message", [])
        if not isinstance(raw, list):
            raise ValueError("unsupported message")
        # 如接口返回群号，进一步核对它与本地记录一致。
        if message.get("group_id") is not None and str(message["group_id"]) != record["group_id"]:
            raise ValueError("group mismatch")

        budget = {
            "text": 32_000,
            "images": 20,
            "nodes": MAX_FORWARD_NODES,
            "forward_calls": MAX_FORWARD_CALLS,
        }
        forward = next((item for item in raw if isinstance(item, dict) and item.get("type") == "forward"), None)
        if forward:
            nodes, truncated, notice = await self._expand_forward(
                bot, self._forward_id(forward), budget, depth=1, ancestry=set(),
            )
            if notice:
                raise ValueError("top-level forward unavailable")
            return {"nodes": nodes, "truncated": truncated}
        return {
            "nodes": [{
                "user_name": record["user_name"], "time": record["time"],
                "segments": await self._segments(bot, raw, budget, depth=0, ancestry=set()),
            }],
            "truncated": False,
        }

    async def content(self, record_id):
        """根据本地记录找到在线Bot，再向QQ读取原消息；失效、离线与超时分别返回页面提示。"""
        record = await asyncio.to_thread(self.store.get_message, record_id)
        if record is None:
            raise HTTPException(404, "记录已过期或不存在。")
        bot = self.bots_provider().get(record["bot_id"])
        if bot is None:
            raise HTTPException(409, "该 Bot 当前离线，连接后才能读取图片与转发。")
        try:
            return await asyncio.wait_for(self._load_content(bot, record), CONTENT_TIMEOUT)
        except HTTPException:
            raise
        except asyncio.TimeoutError:
            raise HTTPException(504, "读取合并转发超时，已停止继续展开；请稍后重试。") from None
        except Exception:
            raise HTTPException(502, "QQ 暂时无法读取这条消息或合并转发，记录可能已失效；请稍后重试。") from None

    # 编号先还原为服务端登记的 QQ URL，每次跳转再校验域名、端口、协议与地址范围。
    # 流式下载约束总字节，响应类型需是支持的图片；失败返回提示，不让网页请求任意目标。
    async def image(self, key):
        """把短期编号还原为QQ图片地址，每次跳转都重新验域名，再限量下载并返回图片字节和类型。"""
        cached = self.images.get(key)
        if cached is None or cached[1] < time.monotonic():
            raise HTTPException(404, "图片预览已过期，请重新展开消息。")
        url = cached[0]
        try:
            async with self.client_factory() as client:
                for _ in range(4):
                    # 每次跳转后重新检查目标域名，不能只验证最初的 QQ 图片地址。
                    if not allowed_image_url(url):
                        raise HTTPException(403, "图片地址不在支持的 QQ 图片域名中。")
                    async with client.stream("GET", url, follow_redirects=False) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            url = urljoin(url, response.headers.get("location", ""))
                            continue
                        if response.status_code != 200:
                            raise HTTPException(502, "图片已失效或 QQ 暂时拒绝访问，请重新展开或稍后重试。")
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            content.extend(chunk)
                            if len(content) > 8 * 1024 * 1024:
                                raise HTTPException(413, "图片超过 8 MB，暂不支持网页预览。")
                        # 校验文件签名，不把伪装成图片的 HTML/SVG 返回给浏览器。
                        mime = None
                        if content.startswith(b"\x89PNG\r\n\x1a\n"):
                            mime = "image/png"
                        elif content.startswith(b"\xff\xd8\xff"):
                            mime = "image/jpeg"
                        elif content.startswith((b"GIF87a", b"GIF89a")):
                            mime = "image/gif"
                        elif content[:4] == b"RIFF" and content[8:12] == b"WEBP":
                            mime = "image/webp"
                        if not mime:
                            raise HTTPException(415, "暂不支持这类图片格式或返回内容不是图片。")
                        return bytes(content), mime
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, "图片加载失败，请重新展开或稍后重试。") from None
        raise HTTPException(502, "图片跳转次数过多。")
