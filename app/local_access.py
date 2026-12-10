"""Access control for CreatorHub: local-only by default, with opt-in remote mode & Basic Auth."""
from __future__ import annotations

import base64
import binascii
import hmac
import os
from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _allow_remote() -> bool:
    return _env_bool("CREATORHUB_ALLOW_REMOTE", False)


def _allowed_remote_hosts() -> set[str]:
    raw = os.environ.get("CREATORHUB_ALLOWED_HOSTS", "")
    hosts: set[str] = set()
    for item in raw.split(","):
        item = item.strip().lower()
        if not item:
            continue
        parsed = urlsplit(item if "://" in item else f"http://{item}")
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    return hosts


def _auth_credentials() -> tuple[str, str] | None:
    password = os.environ.get("CREATORHUB_AUTH_PASS", "")
    if not password:
        return None
    username = os.environ.get("CREATORHUB_AUTH_USER", "admin") or "admin"
    return username, password


def _verify_basic_auth(request: Request, expected_user: str, expected_pass: str) -> bool:
    header = request.headers.get("authorization", "")
    if not header:
        return False
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "basic" or not token.strip():
        return False
    try:
        decoded = base64.b64decode(token.strip()).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    if ":" not in decoded:
        return False
    user, password = decoded.split(":", 1)
    return (
        hmac.compare_digest(user, expected_user)
        and hmac.compare_digest(password, expected_pass)
    )


def loopback(host: str) -> bool:
    host = str(host or "").strip("[]").lower()
    if host == "localhost":
        return True
    try:
        address = ip_address(host)
        return address.is_loopback or bool(
            getattr(address, "ipv4_mapped", None) and address.ipv4_mapped.is_loopback)
    except ValueError:
        return False


def local_request(request: Request) -> bool:
    # Both the peer and Host matter: a DNS-rebinding Host or a local reverse
    # proxy does not turn an arbitrary remote page into the local workbench.
    return bool(request.client and loopback(request.client.host)
                and loopback(request.url.hostname or ""))


def _url_identity(url) -> tuple[str, str, int]:
    return (
        url.scheme.lower(),
        (url.hostname or "").lower(),
        url.port or (443 if url.scheme.lower() == "https" else 80),
    )


def _same_origin(request: Request, value: str, *, allow_remote: bool = False) -> bool:
    try:
        origin = urlsplit(value)
        target = urlsplit(str(request.url))
        if (origin.username or origin.password
                or origin.scheme.lower() not in {"http", "https"}
                or origin.path not in {"", "/"} or origin.query or origin.fragment):
            return False
        origin_id = _url_identity(origin)
        candidates = {_url_identity(target)}
        if allow_remote:
            fwd_proto = (request.headers.get("x-forwarded-proto", "")
                         .split(",", 1)[0].strip().lower())
            fwd_host = (request.headers.get("x-forwarded-host", "")
                        .split(",", 1)[0].strip())
            eff_proto = fwd_proto if fwd_proto in {"http", "https"} else target.scheme.lower()
            if fwd_host:
                fwd_url = urlsplit(f"{eff_proto}://{fwd_host}")
                candidates.add(_url_identity(fwd_url))
            elif fwd_proto in {"http", "https"}:
                port = target.port
                if port in (80, 443, None):
                    port = 443 if fwd_proto == "https" else 80
                candidates.add((fwd_proto, (target.hostname or "").lower(), port))
        return origin_id in candidates
    except ValueError:
        return False


class LocalAccessMiddleware:
    """Protect workbench data/actions: loopback-only by default, optional remote Basic Auth."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        path = scope.get("path", "")
        api = path == "/api" or path.startswith("/api/")
        allow_remote = _allow_remote()
        auth_creds = _auth_credentials()

        host_valid = False
        try:
            host_valid = len(request.headers.getlist("host")) == 1
            request.url.port
        except ValueError:
            host_valid = False

        error = None
        if not host_valid:
            error = "请求 Host 头无效"
        elif not allow_remote:
            if not local_request(request):
                error = "当前工作台仅供本机使用，请通过 127.0.0.1 或 localhost 访问"
        else:
            allowed_hosts = _allowed_remote_hosts()
            if allowed_hosts:
                req_host = (request.url.hostname or "").lower()
                fwd_host_raw = (request.headers.get("x-forwarded-host", "")
                                .split(",", 1)[0].strip())
                fwd_host = (urlsplit(f"http://{fwd_host_raw}").hostname or "").lower() if fwd_host_raw else ""
                if not (loopback(req_host) or req_host in allowed_hosts
                        or (fwd_host and (loopback(fwd_host) or fwd_host in allowed_hosts))):
                    error = "当前访问域名不在 CREATORHUB_ALLOWED_HOSTS 允许列表中"

        if error:
            await JSONResponse({"detail": error}, status_code=403,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)
            return

        if auth_creds is not None and path != "/health":
            if not _verify_basic_auth(request, *auth_creds):
                await JSONResponse(
                    {"detail": "需要身份认证，请使用配置的账号密码登录"},
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Basic realm="CreatorHub"',
                        "Cache-Control": "no-store",
                    },
                )(scope, receive, send)
                return

        if api and (
            request.headers.get("sec-fetch-site", "") in {"cross-site", "same-site"}
            or ("origin" in request.headers
                and not _same_origin(request, request.headers["origin"], allow_remote=allow_remote))
        ):
            await JSONResponse({"detail": "请从 CreatorHub 同源页面发起请求"}, status_code=403,
                               headers={"Cache-Control": "no-store"})(scope, receive, send)
            return

        async def secure_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers += [(b"x-content-type-options", b"nosniff"),
                            (b"x-frame-options", b"DENY"),
                            (b"referrer-policy", b"no-referrer")]
                if not path.startswith("/static/"):
                    headers = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)
        # Pure ASGI: do not buffer media, exports or SSE streams.
        await self.app(scope, receive, secure_send)
