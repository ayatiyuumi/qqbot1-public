"""为本地工具页创建受保护的 API。静态页面不含业务内容，所有数据路由共用访问检查。"""

import hmac
import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request


@dataclass(frozen=True, kw_only=True)
class PageAccess:
    """由各页面指定写请求头、配置项和界面提示。令牌另传，避免进入对象的显示文本。"""

    post_header: str
    token_setting: str
    origin_error: str
    cross_site_error: str
    json_error: str
    post_error: str
    token_error: str


async def private_responses(request: Request, call_next):
    """给页面和接口统一加不缓存与内容安全响应头，避免私人内容被浏览器或代理复用。"""
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


def _is_loopback(host: str) -> bool:
    if (host or "").lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.is_loopback
    except ValueError:
        return False


def _direct_local(request: Request) -> bool:
    """没有令牌时，客户端和 Host 都必须在本机。带代理转发头的请求不适用。"""
    if any(key == "forwarded" or key.startswith("x-forwarded-") for key in request.headers):
        return False
    try:
        host = urlsplit("//" + request.headers.get("host", "")).hostname or ""
    except ValueError:
        return False
    client = request.client.host if request.client else ""
    return _is_loopback(client) and _is_loopback(host)


def _check_origin(request: Request, page: PageAccess) -> None:
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.headers.get('host', '')}"
    if origin and origin.rstrip("/") != expected:
        raise HTTPException(403, page.origin_error)
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, page.cross_site_error)
    if request.method == "POST":
        mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime != "application/json":
            raise HTTPException(415, page.json_error)
        if request.headers.get(page.post_header) != "1":
            raise HTTPException(403, page.post_error)


def private_api(app: FastAPI, page: PageAccess, *, token: str) -> APIRouter:
    """注册页面响应头，返回自动检查每个端点的路由器。URL 参数不能充当凭证。"""
    app.middleware("http")(private_responses)

    async def authorize(request: Request) -> None:
        _check_origin(request, page)
        if token:
            scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(
                supplied.encode("utf-8"), token.encode("utf-8")
            ):
                raise HTTPException(401, page.token_error, headers={"WWW-Authenticate": "Bearer"})
        elif not _direct_local(request):
            raise HTTPException(401, f"远程或代理访问需要先配置 {page.token_setting} 并重启机器人。")

    return APIRouter(prefix="/api", dependencies=[Depends(authorize)])
