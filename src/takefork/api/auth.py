"""Session-token, cookie, Host and Origin enforcement for the loopback API."""

from __future__ import annotations

import hmac
from http.cookies import CookieError, SimpleCookie

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from takefork.api.errors import error_response

COOKIE_NAME = "takefork_session"
TOKEN_HEADER = "X-TakeFork-Token"
TOKEN_META_NAME = "takefork-token"
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost"})


def parse_host_header(value: str | None) -> tuple[str, int | None] | None:
    """Parse a Host header into ``(hostname, port)``; reject malformed values."""
    if not value:
        return None
    raw = value.strip()
    if not raw or any(ch in raw for ch in " \t\r\n/@\\?#"):
        return None
    if raw.startswith("["):
        return None
    if raw.count(":") > 1:
        return None
    host, sep, port_text = raw.partition(":")
    host = host.lower()
    if not host:
        return None
    if sep:
        if not port_text.isdigit() or len(port_text) > 5:
            return None
        port = int(port_text)
        if not (1 <= port <= 65535):
            return None
    else:
        port = None
    return host, port


class HostPolicy:
    """Allowed loopback hosts derived from the bound port (if known)."""

    def __init__(self, *, port: int | None = None, allow_testclient: bool = True) -> None:
        self.port = port
        # TestClient's default base URL uses ``Host: testserver``. Only permit
        # it when no port was configured (embedded/test app), never in the
        # uvicorn runner which always supplies the real bound port.
        self.allow_testclient = allow_testclient and port is None

    def host_allowed(self, value: str | None) -> bool:
        parsed = parse_host_header(value)
        if parsed is None:
            return False
        host, port = parsed
        if self.port is not None:
            if host not in LOOPBACK_HOSTNAMES:
                return False
            if port == self.port:
                return True
            # Browsers omit the default port 80 for http origins.
            return self.port == 80 and port is None
        if host in LOOPBACK_HOSTNAMES:
            return True
        if self.allow_testclient and host == "testserver":
            return True
        return False

    def origin_allowed(self, value: str | None) -> bool:
        if value is None:
            return True
        origin = value.strip()
        if not origin or origin.lower() == "null":
            return False
        if "://" not in origin:
            return False
        scheme, _, rest = origin.partition("://")
        if scheme.lower() != "http":
            return False
        if rest.endswith("/"):
            rest = rest[:-1]
        if any(ch in rest for ch in "/?#@"):
            return False
        return self.host_allowed(rest)


def _cookie_token(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except CookieError:
        return None
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel is not None else None


def constant_time_equals(provided: str | None, expected: str) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


class SecurityMiddleware:
    """Pure ASGI middleware: Host/Origin validation and token authentication.

    Kept free of response buffering so SSE streams and media ranges pass
    straight through.
    """

    def __init__(self, app: ASGIApp, *, token: str, port: int | None = None) -> None:
        self.app = app
        self.token = token
        self.policy = HostPolicy(port=port)

    async def _reject(
        self,
        send: Send,
        status: int,
        code: str,
        message: str,
        details: dict | None = None,
    ) -> None:
        response = error_response(status, code, message, details)
        await response({"type": "http"}, _empty_receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        host_values = headers.getlist("host")
        if len(host_values) != 1 or not self.policy.host_allowed(host_values[0]):
            await self._reject(
                send,
                403,
                "forbidden",
                "Requests must target the local loopback address.",
            )
            return

        origin_values = headers.getlist("origin")
        if len(origin_values) > 1:
            await self._reject(send, 403, "forbidden", "Cross-origin requests are not allowed.")
            return
        if origin_values and not self.policy.origin_allowed(origin_values[0]):
            await self._reject(send, 403, "forbidden", "Cross-origin requests are not allowed.")
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()

        # Unauthenticated minimal liveness probe.
        if path == "/v1/health":
            await self.app(scope, receive, send)
            return

        # The HTML shell is public: it injects the per-start token and sets the
        # HttpOnly session cookie. Only GET/HEAD document routes are exempt.
        if method in ("GET", "HEAD") and (
            path in ("/", "/index.html") or path == "/p" or path.startswith("/p/")
        ):
            await self.app(scope, receive, send)
            return

        header_token = headers.get(TOKEN_HEADER)
        cookie_token = _cookie_token(headers.get("cookie"))
        valid_header = constant_time_equals(header_token, self.token)
        valid_cookie = constant_time_equals(cookie_token, self.token)

        if method in ("GET", "HEAD"):
            if not (valid_header or valid_cookie):
                await self._reject(
                    send, 401, "unauthorized", "A valid local session token is required."
                )
                return
        else:
            # Mutating requests must present the header token (anti-CSRF); the
            # cookie alone is never sufficient.
            if not valid_header:
                await self._reject(
                    send,
                    401,
                    "unauthorized",
                    "A valid X-TakeFork-Token header is required for this request.",
                )
                return

        await self.app(scope, receive, send)


async def _empty_receive() -> dict:
    return {"type": "http.request", "body": b"", "more_body": False}
