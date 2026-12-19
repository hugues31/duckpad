"""HTTP errors, cookies, upload names and security response headers."""

from __future__ import annotations

import asyncio
import functools
import gzip
import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Mapping
from pathlib import PureWindowsPath
from typing import Any, TypeVar

import anyio.to_thread
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import TypeAdapter
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import automation, oauth
from ..auth import SESSION_LIFETIME, Auth
from ..git.identity import commit_author
from ..uploads import BodyLimit
from ..util import SECURE_COOKIES, Problem, clean, environment_flag

SESSION_COOKIE = "duckpad_session"
OIDC_COOKIE = "duckpad_oidc"
# Marks a browser where an account signed in, which the account's slowdown spares (see `Auth.device`).
DEVICE_COOKIE = "duckpad_device"
DEVICE_LIFETIME = 365 * 24 * 3600
UPLOAD_CHUNK = 1024 * 1024
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
# File systems commonly limit names to 255 bytes, including the unique prefix.
MAX_UPLOAD_NAME_BYTES = 200
# How often an abandoned request interrupts its work again until the work stops.
ABANDON_RETRY = 0.25
# Smaller JSON bodies gain less than gzip's own framing and the time to compress them.
COMPRESSED_MINIMUM = 1024
COMPRESSED_IN_THREAD = 32 * 1024
# Polled bodies are mostly repeated column names: the fastest level already divides
# them by 20, and higher levels cost several times more on a page of numbers.
COMPRESSION_LEVEL = 1
logger = logging.getLogger(__name__)
T = TypeVar("T")


class Encoded(JSONResponse):
    """A record serialized by the endpoint's own thread.

    FastAPI converts a returned record value by value on the event loop: a page of a wide
    result would hold up every other request meanwhile.
    """

    def render(self, content: Any) -> bytes:
        return json.dumps(
            content, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=jsonable_encoder
        ).encode()


@functools.cache
def adapter(schema: Any) -> TypeAdapter:
    return TypeAdapter(schema)


def typed(schema: Any, value: Any) -> Encoded:
    """A view checked against its response model, then serialized, in the endpoint's own thread.

    Only the fields the model declares are sent. Fields that the view leaves out stay absent, so
    optional details of a record appear only when they apply.
    """
    shape = adapter(schema)
    return Encoded(shape.dump_python(shape.validate_python(value), mode="json", exclude_unset=True))


def unless_unchanged(request: Request, response: Response) -> Response:
    """Tag a polled response with its body's digest, or answer 304 when the client holds it.

    API responses are never stored by the browser: the client sends the tag itself. The tag
    is weak because the same body is served with and without compression.
    """
    tag = f'W/"{hashlib.blake2b(response.body, digest_size=16).hexdigest()}"'
    held = {value.strip().removeprefix("W/") for value in request.headers.get("if-none-match", "").split(",")}
    if tag.removeprefix("W/") in held:
        return Response(status_code=304, headers={"ETag": tag})
    response.headers["ETag"] = tag
    return response


def accepts_gzip(header: str) -> bool:
    """Whether an Accept-Encoding header allows gzip, which a zero quality refuses."""
    for item in header.split(","):
        name, *parameters = item.split(";")
        if name.strip().lower() == "gzip":
            for parameter in parameters:
                key, _, value = parameter.partition("=")
                if key.strip().lower() == "q":
                    try:
                        return float(value) > 0
                    except ValueError:
                        return False
            return True
    return False


class JSONCompression:
    """Compress whole JSON responses for clients that accept gzip.

    Statuses, result pages and run records repeat every column name of wide outputs, and
    the interface reads them while it polls. Streams, such as assistant answers and server
    events, and downloads, which keep their length for the browser's progress, pass through
    unchanged. Large bodies are compressed by a worker thread so the event loop stays free.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not accepts_gzip(Headers(scope=scope).get("accept-encoding", "")):
            await self.app(scope, receive, send)
            return
        held: Message | None = None

        async def compressing(message: Message) -> None:
            nonlocal held
            if message["type"] == "http.response.start":
                headers = Headers(raw=message.get("headers", []))
                media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
                if media_type == "application/json" and "content-encoding" not in headers:
                    # The headers wait for the body: only a whole body is compressed.
                    held = message
                    return
            elif message["type"] == "http.response.body" and held is not None:
                start, held = held, None
                body = message.get("body", b"")
                if not message.get("more_body") and len(body) >= COMPRESSED_MINIMUM:
                    compressed = (
                        await anyio.to_thread.run_sync(compress_body, body)
                        if len(body) >= COMPRESSED_IN_THREAD
                        else compress_body(body)
                    )
                    headers = MutableHeaders(raw=start["headers"])
                    headers["Content-Encoding"] = "gzip"
                    headers["Content-Length"] = str(len(compressed))
                    headers.add_vary_header("Accept-Encoding")
                    message = {**message, "body": compressed}
                await send(start)
            await send(message)

        await self.app(scope, receive, compressing)


def compress_body(body: bytes) -> bytes:
    return gzip.compress(body, compresslevel=COMPRESSION_LEVEL, mtime=0)


async def unless_abandoned(
    request: Request,
    work: Callable[[threading.Event], T],
    abandon: Callable[[threading.Event], None],
) -> T:
    """Run blocking work in the thread pool, and abandon it once its client disconnects.

    A synchronous endpoint runs to completion whether or not anyone awaits it: a long
    explanation would keep its SQL worker busy for nobody. `work` receives the event that
    `abandon` must set while stopping it. The request body must have been read.
    """
    canceled = threading.Event()
    task = asyncio.ensure_future(run_in_threadpool(work, canceled))
    # `Request.is_disconnected` never reports a disconnection behind BaseHTTPMiddleware:
    # wait for the server's own message instead.
    left = asyncio.ensure_future(disconnection(request))
    try:
        await asyncio.wait({task, left}, return_when=asyncio.FIRST_COMPLETED)
        while not task.done():
            # Repeated until the work ends: DuckDB forgets an interruption between two statements.
            await run_in_threadpool(abandon, canceled)
            await asyncio.wait({task}, timeout=ABANDON_RETRY)
    finally:
        left.cancel()
        if not task.done():
            # The server is stopping this request.
            abandon(canceled)
    return task.result()


async def disconnection(request: Request) -> None:
    """Return once the client of a request whose body was read disconnects."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


def problem_response(error: Problem, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        {"error": str(error), "detail": clean(error.detail)}, status_code=error.status, headers=headers
    )


def upload_name(filename: str | None) -> str:
    """The client's base file name, whatever its path separators, without control characters."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", PureWindowsPath(filename or "").name).strip()
    return name.encode()[-MAX_UPLOAD_NAME_BYTES:].decode(errors="ignore") or "data.csv"


def session_token(request: Request) -> str:
    """The session cookie set by the UI, or a bearer token for API clients."""
    return request.cookies.get(SESSION_COOKIE) or request.headers.get("authorization", "").removeprefix(
        "Bearer "
    )


def secure_cookies(request: Request) -> bool:
    return environment_flag(SECURE_COOKIES) or request.url.scheme == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        max_age=SESSION_LIFETIME,
        secure=secure_cookies(request),
    )


def set_device_cookie(response: Response, request: Request, value: str) -> None:
    response.set_cookie(
        DEVICE_COOKIE,
        value,
        path="/api",
        httponly=True,
        samesite="strict",
        max_age=DEVICE_LIFETIME,
        secure=secure_cookies(request),
    )


def request_problem(
    request: Request, error: Problem, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    if request.url.path.startswith("/api/v1/"):
        error = automation.problem(error)
    if error.status == 401 and request.url.path.startswith(oauth.AGENT_PREFIX):
        # MCP clients discover how to sign in from this header (RFC 9728, section 5.1).
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        presented = scheme.lower() == "bearer" and bool(token)
        headers = {**(headers or {}), "WWW-Authenticate": oauth.challenge(request, token=presented)}
    return problem_response(error, headers)


def same_origin_download(request: Request) -> None:
    """Allow the inspector's download frame to display attachments and JSON errors."""
    request.state.frame_options = "SAMEORIGIN"


def has_api_path(routes, path: str) -> bool:
    """Distinguish an unsupported API method from the SPA's catch-all match."""
    for route in routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            if route.path_regex.fullmatch(path):
                return True
        elif (included := getattr(route, "original_router", None)) and has_api_path(included.routes, path):
            return True
    return False


def install(app: FastAPI, auth: Auth) -> None:
    from .security import admit, authorize_unknown_route, protected, protected_path

    # Inside the authentication middleware below, which re-streams every body it forwards.
    app.add_middleware(JSONCompression)
    # Requests that need no sign-in, such as sign-in itself, get the small limit.
    app.add_middleware(BodyLimit, public=lambda path: not protected_path(path))

    @app.exception_handler(Problem)
    async def problem_handler(request: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, Problem)
        return request_problem(request, error)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: Exception) -> JSONResponse:
        assert isinstance(error, RequestValidationError)
        errors = [{"location": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in error.errors()]
        summary = "; ".join(f"{e['location']}: {e['message']}" for e in errors)
        return request_problem(request, Problem(f"Invalid request: {summary}", 422, errors))

    @app.exception_handler(HTTPException)
    async def http_problem(request: Request, error: Exception) -> JSONResponse:
        # Framework errors, such as unsupported methods or malformed forms, use the same format.
        assert isinstance(error, HTTPException)
        if error.status_code == 405:
            try:
                await run_in_threadpool(authorize_unknown_route, request)
            except Problem as denied:
                return request_problem(request, denied)
            if request.url.path.startswith("/api/") and not has_api_path(app.routes, request.url.path):
                return request_problem(request, Problem("Not found", 404))
        return request_problem(request, Problem(str(error.detail), error.status_code), error.headers)

    @app.middleware("http")
    async def authentication(request: Request, call_next: RequestResponseEndpoint) -> Response:
        try:
            identity = (
                await run_in_threadpool(admit, request, auth) if protected(request) else admit(request, auth)
            )
            with commit_author(identity):
                response = await call_next(request)
        except Problem as error:
            response = request_problem(request, error)
        except Exception:
            # The traceback stays in the server log; clients never see internal details.
            logger.exception("Unexpected error in %s %s", request.method, request.url.path)
            response = problem_response(Problem("Internal server error", 500))
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = (
            "no-referrer" if request.url.path.startswith("/api/oidc/") else "same-origin"
        )
        response.headers.setdefault("X-Frame-Options", getattr(request.state, "frame_options", "DENY"))
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response
