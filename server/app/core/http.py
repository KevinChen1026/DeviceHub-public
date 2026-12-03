"""Pure ASGI middleware: request body limit and security headers.

Pure ASGI rather than BaseHTTPMiddleware: they wrap `receive` and `send`
without buffering anything and without moving the endpoint to another task.
"""

import logging
import math

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger(__name__)

# ---------- request body limit ----------


class BodyTooLarge(HTTPException):
    """Raised from `receive` when a body without Content-Length grows too large.

    An HTTPException, so FastAPI passes it on as it is while reading the body
    and the usual handler answers 413.
    """

    def __init__(self, limit: int) -> None:
        super().__init__(413, f"request body larger than {limit} bytes")


class BodySizeLimit:
    """Refuse request bodies over `max_bytes` before they are read into memory.

    A Content-Length over the limit is answered 413 without reading anything.
    A body without one (chunked) is counted while it streams in and cut off at
    the limit, so at most `max_bytes` plus one chunk is ever held.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length")
        if declared is not None:
            try:
                length = int(declared)
            except ValueError:
                await _plain(send, 400, "invalid Content-Length")
                return
            if length < 0:
                await _plain(send, 400, "invalid Content-Length")
                return
            if length > self.max_bytes:
                _log_refused(scope, f"Content-Length {length}")
                await _plain(send, 413, f"request body larger than {self.max_bytes} bytes")
                return

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    if not exceeded:
                        _log_refused(scope, f"more than {self.max_bytes} bytes streamed")
                    exceeded = True
                    raise BodyTooLarge(self.max_bytes)
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                if exceeded:
                    # The rest of the body was never read: the connection
                    # cannot carry another request.
                    MutableHeaders(scope=message)["Connection"] = "close"
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except BodyTooLarge:
            # Raised where nothing turned it into a response (a route that
            # reads the body itself, outside FastAPI's body handling).
            if not response_started:
                await _plain(send, 413, f"request body larger than {self.max_bytes} bytes")


def _log_refused(scope: Scope, why: str) -> None:
    client = scope.get("client")
    log.warning(
        "refused request body for %s %s from %s: %s",
        scope.get("method"),
        scope.get("path"),
        client[0] if client else "unknown",
        why,
    )


async def _plain(send: Send, status: int, detail: str) -> None:
    response = JSONResponse({"detail": detail}, status_code=status)
    response.headers["Connection"] = "close"
    await response({"type": "http"}, _no_receive, send)


async def _no_receive() -> Message:  # pragma: no cover - JSONResponse never reads
    return {"type": "http.disconnect"}


# ---------- security headers ----------

# Every page loads its scripts, styles and fonts from /static and talks only to
# this server; nothing is inline (tests/test_security_headers.py checks the
# templates and scripts). Scripts set element.style properties, which
# style-src does not restrict, and never a style attribute or element.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self'",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    # For browsers that predate frame-ancestors.
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class SecurityHeaders:
    """Add SECURITY_HEADERS to every HTTP response that does not set them itself."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---------- validation errors ----------


# How deep an error's echo of the rejected input goes. The body limit allows
# JSON nested thousands of levels deep; encoding that recursively overflows the
# stack, which turned the 422 into a 500.
_ECHO_DEPTH = 8
_TOO_DEEP = "..."


def _text(value: str) -> str:
    """`value`, with a lone surrogate (U+D800 to U+DFFF) escaped: UTF-8 cannot hold it."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    return value


def _printable(value, depth: int = 0):
    """`value` as something JSON can carry, whatever the client sent.

    Every NaN or infinity is replaced by its text, every lone surrogate is
    escaped, and containers nested deeper than _ECHO_DEPTH are cut off.
    """
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict | list | tuple):
        if depth >= _ECHO_DEPTH:
            return _TOO_DEEP
        if isinstance(value, dict):
            return {_printable_key(key): _printable(item, depth + 1) for key, item in value.items()}
        return [_printable(item, depth + 1) for item in value]
    return value


def _printable_key(key):
    return _text(key) if isinstance(key, str) else key


async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 answer, safe for any input.

    The errors echo the rejected input, and the input can be anything the JSON
    parser accepts, so the echo is made safe first:
    - NaN and infinity (Python's parser accepts them) cannot be written as JSON;
      they are sent as text.
    - A lone surrogate cannot be encoded as UTF-8; it is sent as an escape sequence.
    - JSON nested thousands of levels deep overflows the stack when encoded; it
      is cut off below _ECHO_DEPTH levels.
    Each of these turned the 422 into a 500. The shape stays {"detail": [...]}.
    """
    errors = jsonable_encoder(_printable(exc.errors()))
    return JSONResponse(status_code=422, content={"detail": _printable(errors)})
