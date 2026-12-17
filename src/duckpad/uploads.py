"""Request body admission, before FastAPI or an endpoint reads a body into memory."""

from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from fastapi import Request
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .util import Problem

# Every request body is bounded. Requests that need no sign-in, such as sign-in itself, carry
# a few fields; upload routes raise the limit with `limited_body`, JSON routes with `body_limit`.
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_PUBLIC_REQUEST_BYTES = 64 * 1024
# The limit a route set for the current request, read when the body is received.
LIMIT_SCOPE_KEY = "duckpad.body_limit"
BODY_LIMIT_ATTRIBUTE = "body_limit"
Endpoint = TypeVar("Endpoint", bound=Callable[..., Any])


def size(max_bytes: int) -> str:
    unit = next((u for u in ((1024**3, "GiB"), (1024**2, "MiB")) if max_bytes % u[0] == 0), (1024, "KiB"))
    return f"{max_bytes // unit[0]} {unit[1]}"


def too_large(max_bytes: int, kind: str = "request") -> Problem:
    return Problem(f"{kind.capitalize()}s are limited to {size(max_bytes)}", 413)


class BodyTooLarge(HTTPException):
    """Raised while a body is received: FastAPI passes HTTP exceptions through body parsing."""

    def __init__(self, max_bytes: int) -> None:
        super().__init__(413, str(too_large(max_bytes)))


def body_limit(max_bytes: int) -> Callable[[Endpoint], Endpoint]:
    """Give a JSON route another body limit than the default.

    FastAPI reads a JSON body before it runs the route's dependencies, so the limit is a mark on
    the endpoint, which `BodyLimit` finds through the matched route.
    """

    def mark(endpoint: Endpoint) -> Endpoint:
        setattr(endpoint, BODY_LIMIT_ATTRIBUTE, max_bytes)
        return endpoint

    return mark


class BodyLimit:
    """Refuse a request body over its limit, from its declared length or while it streams in.

    The limit is chosen when the body is read: by then the router has matched the route, and
    upload dependencies have run. Bodies nobody reads, such as those of refused requests, cost
    nothing: the server stops reading from a client whose body is not consumed.
    """

    def __init__(self, app: ASGIApp, public: Callable[[str], bool]) -> None:
        self.app, self.public = app, public

    def limit(self, scope: Scope) -> int:
        if LIMIT_SCOPE_KEY in scope:
            return scope[LIMIT_SCOPE_KEY]
        marked = getattr(getattr(scope.get("route"), "endpoint", None), BODY_LIMIT_ATTRIBUTE, None)
        if marked is not None:
            return marked
        return MAX_PUBLIC_REQUEST_BYTES if self.public(scope["path"]) else MAX_REQUEST_BYTES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        lengths = [value for name, value in scope["headers"] if name == b"content-length"]
        # Long digit strings would make int() fail; HTTP framing refuses other values.
        declared = (
            int(lengths[0][:19]) * 10 ** max(0, len(lengths[0]) - 19)
            if len(lengths) == 1 and lengths[0].isdigit()
            else None
        )
        received = 0

        async def bounded() -> Message:
            nonlocal received
            limit = self.limit(scope)
            if declared is not None and declared > limit:
                raise BodyTooLarge(limit)
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise BodyTooLarge(limit)
            return message

        await self.app(scope, bounded, send)


def limited_body(max_bytes: int, kind: str = "upload") -> Callable[[Request], Coroutine[Any, Any, None]]:
    """Require a bounded request body before any endpoint reads its multipart form.

    Endpoints must accept Request rather than File/Form parameters: FastAPI parses those
    parameters before running dependencies. HTTP framing enforces the declared length, and the
    request's body limit becomes `max_bytes`.
    """

    async def check(request: Request) -> None:
        lengths = request.headers.getlist("content-length")
        if (
            len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
            or "transfer-encoding" in request.headers
        ):
            raise Problem(f"Send the {kind} with a Content-Length header", 411)
        length = lengths[0].lstrip("0")
        # A longer digit string is larger, and int() refuses strings of thousands of digits.
        if len(length) > len(str(max_bytes)) or int(length or 0) > max_bytes:
            raise too_large(max_bytes, kind)
        request.scope[LIMIT_SCOPE_KEY] = max_bytes

    return check
